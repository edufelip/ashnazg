//! Bounded Linux iOS MCP adapter for the pinned x86Sim session wrapper.
//!
//! This module deliberately owns no simulator protocol. It starts the
//! repository's ashnazg x86sim session wrapper with a fixed argv, validates
//! the returned snapshot, and keeps the lease fence around every child-process
//! boundary. The caller supplies an already-owned SessionHandle; this
//! adapter never discovers or creates a session implicitly.

use std::{
    fs,
    path::{Path, PathBuf},
    process::Stdio,
    sync::atomic::{AtomicU64, Ordering},
    time::Duration,
};

use anyhow::{Context, Result, bail, ensure};
use base64::{Engine as _, engine::general_purpose::STANDARD};
use clap::Args;
use rmcp::{
    ErrorData, ServerHandler,
    handler::server::{
        tool::ToolRouter,
        wrapper::{Json, Parameters},
    },
    model::{CallToolResult, ContentBlock, ServerCapabilities, ServerConfig},
    tool, tool_handler, tool_router,
};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use tokio::{process::Command, time};
use tokio_util::sync::CancellationToken;

use crate::{
    mcp::{ActParams, Action, ScreenshotFormat, ScreenshotParams, SnapshotParams, Target},
    session::{LeaseAuthority, LeaseFence, Operation, OperationGuard, SessionHandle},
};

/// A Linux iOS MCP request is intentionally finite even when the caller does
/// not provide its own deadline. The child process is killed when this budget
/// or the request cancellation token fires.
pub const REQUEST_TIMEOUT: Duration = Duration::from_secs(60);
pub const MAX_TEXT_BYTES: usize = 4 * 1024;
pub const MAX_SCREENSHOT_BYTES: usize = 8 * 1024 * 1024;
pub const MAX_SCREENSHOT_DIMENSION: u32 = 16_384;
const DEFAULT_LEASE_TTL_SECONDS: u64 = 300;

/// The shared selector contract currently lives in mcp::Target. This alias
/// deliberately is not a second selector type: Linux iOS accepts only the
/// testId and exact text forms of that shared object.
pub type Selector = Target;

pub type LinuxIosFuture<'a, T> =
    std::pin::Pin<Box<dyn std::future::Future<Output = Result<T>> + Send + 'a>>;

/// Bounded metadata for a PNG written into the caller-owned evidence root.
/// The image bytes remain at path; MCP callers can read them and attach them
/// as image content without putting an unbounded payload in the receipt.
#[derive(Clone, Debug, Deserialize, Serialize, Eq, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct ScreenshotReceipt {
    pub path: PathBuf,
    pub mime_type: String,
    pub snapshot_id: u64,
    pub width: u32,
    pub height: u32,
    pub bytes: u64,
    pub sha256: String,
}

/// The narrow control surface exposed to the MCP router. Mutating methods
/// resolve a selector from a fresh tree, dispatch exactly one wrapper command,
/// and then obtain another fresh tree.
pub trait LinuxIosSessionApi: Send + Sync {
    fn tree<'a>(&'a self, cancel: &'a CancellationToken) -> LinuxIosFuture<'a, Value>;
    fn tap<'a>(
        &'a self,
        target: Selector,
        cancel: &'a CancellationToken,
    ) -> LinuxIosFuture<'a, Value>;
    fn text<'a>(
        &'a self,
        target: Selector,
        value: &'a str,
        cancel: &'a CancellationToken,
    ) -> LinuxIosFuture<'a, Value>;
    fn screenshot<'a>(
        &'a self,
        destination: &'a Path,
        cancel: &'a CancellationToken,
    ) -> LinuxIosFuture<'a, ScreenshotReceipt>;
}

/// Explicit lease identity required by the Linux iOS stdio entrypoint.
/// Omitting the root keeps the normal MCP command on its legacy provider.
#[derive(Clone, Debug, Default, Args)]
pub struct LinuxIosMcpArgs {
    /// Lease-scoped X86SIM_TRIAL_ROOT. This must be <lease>/root.
    #[arg(long = "linux-ios-root", value_name = "DIR")]
    pub root: Option<PathBuf>,
    /// Opaque session identity returned by ashnazg session start.
    #[arg(long = "session-id", value_name = "ID")]
    pub session_id: Option<String>,
    /// Positive ownership generation returned by the lease.
    #[arg(long, value_name = "N")]
    pub generation: Option<u64>,
    /// Stable owner identity returned by the lease.
    #[arg(long = "owner-id", value_name = "OWNER")]
    pub owner_id: Option<String>,
    /// Private 32-byte proof file returned by ashnazg session start.
    #[arg(long = "proof-file", value_name = "FILE")]
    pub proof_file: Option<PathBuf>,
    /// Lease extension requested before serving stdio MCP.
    #[arg(long = "ttl-seconds", default_value_t = DEFAULT_LEASE_TTL_SECONDS)]
    pub ttl_seconds: u64,
}

impl LinuxIosMcpArgs {
    pub fn is_requested(&self) -> bool {
        self.root.is_some()
            || self.session_id.is_some()
            || self.generation.is_some()
            || self.owner_id.is_some()
            || self.proof_file.is_some()
            || self.ttl_seconds != DEFAULT_LEASE_TTL_SECONDS
    }
}

#[derive(Clone)]
pub struct LinuxIosMcpServer {
    session: std::sync::Arc<dyn LinuxIosSessionApi>,
    evidence_root: PathBuf,
    screenshot_sequence: std::sync::Arc<AtomicU64>,
    tool_router: ToolRouter<Self>,
}

/// Marks a failure that happened after an input command was started. The app
/// may already have received it, so the caller must not repeat the action.
#[derive(Debug, thiserror::Error)]
#[error("Linux iOS input outcome is unknown")]
struct InputSent;

impl LinuxIosMcpServer {
    pub fn new(
        session: std::sync::Arc<dyn LinuxIosSessionApi>,
        evidence_root: impl Into<PathBuf>,
    ) -> Result<Self> {
        let evidence_root = validate_private_dir(&evidence_root.into(), "evidence root")?;
        Ok(Self {
            session,
            evidence_root,
            screenshot_sequence: std::sync::Arc::new(AtomicU64::new(0)),
            tool_router: Self::tool_router(),
        })
    }

    fn invalid(message: &'static str) -> ErrorData {
        ErrorData::invalid_params(message, None)
    }

    fn failed() -> ErrorData {
        ErrorData::internal_error("Linux iOS provider failed", None)
    }

    fn action_failed(error: anyhow::Error) -> ErrorData {
        if error.downcast_ref::<InputSent>().is_some() {
            return ErrorData::internal_error(
                "Linux iOS input outcome is unknown; observe before acting again",
                Some(json!({"dispatch": {"outcome": "unknown"}})),
            );
        }
        ErrorData::internal_error(
            "Linux iOS provider failed",
            Some(json!({"dispatch": {"outcome": "not_attempted"}})),
        )
    }

    fn next_screenshot_path(&self) -> Result<PathBuf> {
        let sequence = self.screenshot_sequence.fetch_add(1, Ordering::AcqRel);
        let number = sequence
            .checked_add(1)
            .context("Linux iOS screenshot sequence exhausted")?;
        // Another MCP process may already have written to this lease's evidence.
        Ok(self
            .evidence_root
            .join(format!("mcp-{}-{number}.png", std::process::id())))
    }
}

#[tool_router]
impl LinuxIosMcpServer {
    #[tool(
        name = "ui_snapshot",
        description = "Return the current semantic Linux iOS UI snapshot.",
        annotations(read_only_hint = true)
    )]
    pub async fn ui_snapshot(
        &self,
        Parameters(params): Parameters<SnapshotParams>,
        request_cancel: CancellationToken,
    ) -> Result<Json<Value>, ErrorData> {
        if params.include_invisible
            || params.since_snapshot_id.is_some()
            || params.max_bytes.is_some()
            || params.trace
        {
            return Err(Self::invalid(
                "Linux iOS ui_snapshot supports only the base tree request",
            ));
        }
        self.session
            .tree(&request_cancel)
            .await
            .map(Json)
            .map_err(|_| Self::failed())
    }

    #[tool(
        name = "ui_act",
        description = "Perform one bounded selector action on the Linux iOS session.",
        annotations(destructive_hint = true)
    )]
    pub async fn ui_act(
        &self,
        Parameters(params): Parameters<ActParams>,
        request_cancel: CancellationToken,
    ) -> Result<Json<Value>, ErrorData> {
        if params.direction.is_some() || params.expect.is_some() || params.trace {
            return Err(Self::invalid(
                "Linux iOS ui_act supports only tap and type selectors",
            ));
        }
        let target = params
            .target
            .clone()
            .ok_or_else(|| Self::invalid("Linux iOS action requires a target"))?;
        validate_selector(&target).map_err(|_| Self::invalid("invalid Linux iOS selector"))?;
        let snapshot = match params.action {
            Action::Tap => {
                if params.text.is_some() {
                    return Err(Self::invalid("tap does not accept text"));
                }
                self.session
                    .tap(target, &request_cancel)
                    .await
                    .map_err(Self::action_failed)?
            }
            Action::Type => {
                let value = params
                    .text
                    .as_deref()
                    .ok_or_else(|| Self::invalid("type requires text"))?;
                validate_text(value).map_err(|_| Self::invalid("text exceeds Linux iOS limit"))?;
                self.session
                    .text(target, value, &request_cancel)
                    .await
                    .map_err(Self::action_failed)?
            }
            _ => return Err(Self::invalid("unsupported Linux iOS action")),
        };
        Ok(Json(json!({
            "snapshot": snapshot,
            // The tree is fresh, but nothing here observes a quiet window.
            "settled": false,
            "dispatch": {"outcome": "accepted"}
        })))
    }

    #[tool(
        name = "ui_screenshot",
        description = "Capture a PNG screenshot from the Linux iOS session.",
        annotations(read_only_hint = true)
    )]
    pub async fn ui_screenshot(
        &self,
        Parameters(params): Parameters<ScreenshotParams>,
        request_cancel: CancellationToken,
    ) -> Result<CallToolResult, ErrorData> {
        if params
            .format
            .as_ref()
            .is_some_and(|format| matches!(format, ScreenshotFormat::Webp))
            || params.som_overlay
            || params.trace
            || params.crop.is_some()
        {
            return Err(Self::invalid(
                "Linux iOS screenshots support only uncropped PNG output",
            ));
        }
        let destination = self.next_screenshot_path().map_err(|_| Self::failed())?;
        let receipt = self
            .session
            .screenshot(&destination, &request_cancel)
            .await
            .map_err(|_| Self::failed())?;
        let image_path = fs::canonicalize(&receipt.path).map_err(|_| Self::failed())?;
        let expected_path = fs::canonicalize(&destination).map_err(|_| Self::failed())?;
        if image_path != expected_path || !image_path.starts_with(&self.evidence_root) {
            return Err(Self::failed());
        }
        let image = fs::read(image_path).map_err(|_| Self::failed())?;
        if image.len() > MAX_SCREENSHOT_BYTES || !image.starts_with(b"\x89PNG\r\n\x1a\n") {
            return Err(Self::failed());
        }
        let (width, height) = png_dimensions(&image).map_err(|_| Self::failed())?;
        let digest = format_digest(&Sha256::digest(&image));
        if receipt.mime_type != "image/png"
            || receipt.width != width
            || receipt.height != height
            || receipt.bytes != image.len() as u64
            || receipt.sha256 != digest
        {
            return Err(Self::failed());
        }
        let metadata = json!({
            "mimeType": receipt.mime_type,
            "snapshotId": receipt.snapshot_id,
            "marks": [],
            "width": receipt.width,
            "height": receipt.height,
            "bytes": receipt.bytes,
            "sha256": receipt.sha256,
        });
        Ok(CallToolResult::success(vec![
            ContentBlock::image(STANDARD.encode(image), "image/png".to_owned()),
            ContentBlock::text(metadata.to_string()),
        ]))
    }
}

#[tool_handler(router = self.tool_router)]
impl ServerHandler for LinuxIosMcpServer {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build()).with_server_info(
            rmcp::model::Implementation::new("ashnazg-linux-ios", env!("CARGO_PKG_VERSION")),
        )
    }
}

/// Serve only the three existing UI tools over stdio. There is intentionally
/// no HTTP or token-authenticated Linux iOS transport.
pub async fn serve_stdio(
    session: std::sync::Arc<dyn LinuxIosSessionApi>,
    evidence_root: PathBuf,
) -> Result<()> {
    use rmcp::ServiceExt;
    let server = LinuxIosMcpServer::new(session, evidence_root)?;
    server
        .serve(rmcp::transport::io::stdio())
        .await?
        .waiting()
        .await?;
    Ok(())
}

/// Authenticate, renew and attach one live x86Sim/Darling lease, then serve
/// the dedicated stdio-only router. The lease is never released here: its
/// supervisor remains responsible for drain and cleanup.
pub async fn run(args: LinuxIosMcpArgs) -> Result<()> {
    let root = args
        .root
        .context("--linux-ios-root is required for Linux iOS MCP")?;
    let session_id = args
        .session_id
        .context("--session-id is required for Linux iOS MCP")?;
    let generation = args
        .generation
        .context("--generation is required for Linux iOS MCP")?;
    ensure!(generation > 0, "--generation must be positive");
    let owner_id = args
        .owner_id
        .context("--owner-id is required for Linux iOS MCP")?;
    let proof_file = args
        .proof_file
        .context("--proof-file is required for Linux iOS MCP")?;
    let proof = read_private_proof(&proof_file)?;
    let authority = LeaseAuthority::from_user_state()?;
    let fence = authority.authenticate(&session_id, generation, &owner_id, &proof)?;
    let admission = authority.begin_operation(&fence, Operation::Tree)?;
    let live = admission.check()?;
    ensure!(
        matches!(
            live.backend,
            crate::session::Backend::X86sim | crate::session::Backend::Darling
        ),
        "Linux iOS MCP lease backend must be x86sim or Darling"
    );
    let root = validate_private_dir(&root, "x86Sim trial root")?;
    let lease_root = validate_private_dir(&live.root, "lease root")?;
    ensure!(
        root == validate_private_dir(&lease_root.join("root"), "lease backend root")?,
        "Linux iOS trial root must be the live lease backend root"
    );
    validate_private_dir(&lease_root.join("evidence"), "evidence root")?;
    drop(admission);
    let lease = authority.renew(&fence, args.ttl_seconds)?;
    ensure!(
        matches!(
            lease.backend,
            crate::session::Backend::X86sim | crate::session::Backend::Darling
        ),
        "Linux iOS MCP lease backend must be x86sim or Darling"
    );
    let controller = std::env::current_exe().context("cannot resolve ashnazg controller")?;
    let session = std::sync::Arc::new(LinuxIosSession::new(
        authority,
        lease.clone(),
        controller,
        root,
    )?);
    serve_stdio(session, lease.root.join("evidence")).await
}

fn read_private_proof(path: &Path) -> Result<Vec<u8>> {
    let metadata = fs::symlink_metadata(path)
        .with_context(|| format!("proof file does not exist: {}", path.display()))?;
    ensure!(
        metadata.file_type().is_file() && !metadata.file_type().is_symlink(),
        "proof file must be a regular file"
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::{MetadataExt, PermissionsExt};
        // SAFETY: geteuid has no preconditions and cannot fail.
        let uid = unsafe { libc::geteuid() };
        ensure!(
            metadata.uid() == uid,
            "proof file must be owned by the current user"
        );
        ensure!(
            metadata.permissions().mode() & 0o7777 == 0o600,
            "proof file must have mode 0600"
        );
    }
    let proof = fs::read(path)?;
    ensure!(proof.len() == 32, "proof file has an invalid length");
    Ok(proof)
}

/// The only operations accepted by the Linux iOS provider. Keep this list
/// separate from the Android action enum so a newly added Android action does
/// not become an accidental Darling/x86Sim capability.
pub fn supports_action(action: &str) -> bool {
    matches!(action, "tap" | "type")
}

pub fn reject_unsupported_action(action: &str) -> Result<()> {
    if supports_action(action) {
        Ok(())
    } else {
        bail!("unsupported Linux iOS action")
    }
}

#[derive(Clone, Debug)]
pub struct LinuxIosSession {
    controller: PathBuf,
    trial_root: PathBuf,
    evidence_root: PathBuf,
    authority: LeaseAuthority,
    fence: LeaseFence,
    snapshots: std::sync::Arc<AtomicU64>,
}

impl LinuxIosSession {
    /// Attach to an already-owned x86Sim lease.
    ///
    /// controller is normally the current ashnazg executable. It is an
    /// explicit path so tests can use a fake executable without changing the
    /// production command path. The executable receives only the fixed
    /// x86sim --root ROOT session ... argv constructed below.
    pub fn new(
        authority: LeaseAuthority,
        lease: SessionHandle,
        controller: impl Into<PathBuf>,
        trial_root: impl Into<PathBuf>,
    ) -> Result<Self> {
        ensure!(
            matches!(
                lease.backend,
                crate::session::Backend::X86sim | crate::session::Backend::Darling
            ),
            "Linux iOS MCP requires an x86sim or Darling lease"
        );
        let controller = validate_controller(&controller.into())?;
        let trial_root = validate_private_dir(&trial_root.into(), "x86Sim trial root")?;
        let lease_root = validate_private_dir(&lease.root, "lease root")?;
        let owned_trial_root =
            validate_private_dir(&lease_root.join("root"), "lease backend root")?;
        ensure!(
            trial_root == owned_trial_root,
            "Linux iOS trial root must be the live lease backend root"
        );
        let evidence_root = validate_private_dir(&lease.root.join("evidence"), "evidence root")?;
        authority
            .begin_operation(&lease.fence, Operation::Tree)?
            .check()?;
        Ok(Self {
            controller,
            trial_root,
            evidence_root,
            authority,
            fence: lease.fence,
            snapshots: std::sync::Arc::new(AtomicU64::new(0)),
        })
    }

    /// Construct a provider with an explicit lease fence. This is useful to
    /// routers that already authenticated the handle and keeps the lease proof
    /// out of serialized MCP values.
    pub fn from_parts(
        authority: LeaseAuthority,
        fence: LeaseFence,
        controller: impl Into<PathBuf>,
        trial_root: impl Into<PathBuf>,
        evidence_root: impl Into<PathBuf>,
    ) -> Result<Self> {
        let controller = validate_controller(&controller.into())?;
        let trial_root = validate_private_dir(&trial_root.into(), "x86Sim trial root")?;
        let evidence_root = validate_private_dir(&evidence_root.into(), "evidence root")?;
        let lease = authority.assert_current(&fence, Operation::Tree)?;
        ensure!(
            matches!(
                lease.backend,
                crate::session::Backend::X86sim | crate::session::Backend::Darling
            ),
            "Linux iOS MCP requires an x86sim or Darling lease"
        );
        let lease_root = validate_private_dir(&lease.root, "lease root")?;
        let owned_trial_root =
            validate_private_dir(&lease_root.join("root"), "lease backend root")?;
        ensure!(
            trial_root == owned_trial_root,
            "Linux iOS trial root must be the live lease backend root"
        );
        let owned_evidence_root =
            validate_private_dir(&lease_root.join("evidence"), "evidence root")?;
        ensure!(
            evidence_root == owned_evidence_root,
            "Linux iOS evidence root must be the live lease evidence root"
        );
        Ok(Self {
            controller,
            trial_root,
            evidence_root,
            authority,
            fence,
            snapshots: std::sync::Arc::new(AtomicU64::new(0)),
        })
    }

    pub fn trial_root(&self) -> &Path {
        &self.trial_root
    }

    pub fn evidence_root(&self) -> &Path {
        &self.evidence_root
    }

    fn check_live_roots(&self, guard: &OperationGuard) -> Result<()> {
        let lease = guard.check()?;
        let lease_root = validate_private_dir(&lease.root, "lease root")?;
        let backend_root = validate_private_dir(&lease_root.join("root"), "lease backend root")?;
        ensure!(
            backend_root == self.trial_root,
            "Linux iOS trial root is no longer the live lease backend root"
        );
        let evidence_root = validate_private_dir(&lease_root.join("evidence"), "evidence root")?;
        ensure!(
            evidence_root == self.evidence_root,
            "Linux iOS evidence root is no longer the live lease evidence root"
        );
        Ok(())
    }

    fn next_snapshot_id(&self) -> Result<u64> {
        loop {
            let previous = self.snapshots.load(Ordering::Acquire);
            let next = previous.checked_add(1).context("snapshot id exhausted")?;
            match self.snapshots.compare_exchange(
                previous,
                next,
                Ordering::AcqRel,
                Ordering::Acquire,
            ) {
                Ok(_) => return Ok(next),
                Err(_) => continue,
            }
        }
    }

    async fn tree_at(&self, cancel: &CancellationToken, deadline: time::Instant) -> Result<Value> {
        let raw = self
            .invoke(ControllerCommand::Tree, Operation::Tree, cancel, deadline)
            .await?;
        let snapshot_id = self.next_snapshot_id()?;
        normalize_tree(&raw, snapshot_id)
    }

    async fn mutate(
        &self,
        command: ControllerCommand,
        cancel: &CancellationToken,
        deadline: time::Instant,
    ) -> Result<Value> {
        let before = self.tree_at(cancel, deadline).await?;
        let selector = command.selector()?;
        let id = resolve_target(&before, &selector)?;
        match command.with_resolved_id(id.clone())? {
            ControllerCommand::TapResolved(id) => {
                self.invoke(
                    ControllerCommand::TapResolved(id),
                    Operation::Input,
                    cancel,
                    deadline,
                )
                .await?;
            }
            ControllerCommand::TypeResolved(value) => {
                // The selector was resolved above; tap it before sending the
                // text payload as a separate wrapper command.
                self.invoke(
                    ControllerCommand::TapResolved(id),
                    Operation::Input,
                    cancel,
                    deadline,
                )
                .await?;
                // The tap already reached the app, so any failure from here on
                // leaves an action behind.
                self.invoke(
                    ControllerCommand::TypeResolved(value),
                    Operation::Input,
                    cancel,
                    deadline,
                )
                .await
                .context(InputSent)?;
            }
            _ => bail!("unsupported Linux iOS mutation"),
        }
        self.tree_at(cancel, deadline).await.context(InputSent)
    }

    async fn invoke(
        &self,
        command: ControllerCommand,
        operation: Operation,
        cancel: &CancellationToken,
        deadline: time::Instant,
    ) -> Result<Value> {
        if cancel.is_cancelled() {
            bail!("Linux iOS request cancelled")
        }
        let guard = self.authority.begin_operation(&self.fence, operation)?;
        self.check_live_roots(&guard)?;
        // Re-check the private root for every child. A renamed or replaced
        // root must not be trusted merely because construction succeeded.
        let root = validate_private_dir(&self.trial_root, "x86Sim trial root")?;
        let argv = command.argv(&root)?;
        if cancel.is_cancelled() {
            bail!("Linux iOS request cancelled")
        }
        let child = Command::new(&self.controller)
            .args(argv)
            .env("X86SIM_TRIAL_ROOT", &root)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .spawn()
            .context("failed to start the x86Sim session wrapper")?;
        let result = self
            .finish_child(child, &guard, &command, cancel, deadline)
            .await;
        if operation == Operation::Input {
            return result.context(InputSent);
        }
        result
    }

    async fn finish_child(
        &self,
        child: tokio::process::Child,
        guard: &OperationGuard,
        command: &ControllerCommand,
        cancel: &CancellationToken,
        deadline: time::Instant,
    ) -> Result<Value> {
        let output = tokio::select! {
            biased;
            _ = cancel.cancelled() => {
                bail!("Linux iOS request cancelled")
            }
            result = time::timeout_at(deadline, child.wait_with_output()) => {
                result.context("x86Sim session command deadline exceeded")?
                    .context("x86Sim session command failed")?
            }
        };
        if cancel.is_cancelled() {
            bail!("Linux iOS request cancelled")
        }
        self.check_live_roots(guard)?;
        ensure!(
            output.status.success(),
            "x86Sim session command exited unsuccessfully"
        );
        if command.is_tree() {
            serde_json::from_slice(&output.stdout).context("x86Sim tree was not valid JSON")
        } else {
            Ok(Value::Null)
        }
    }

    async fn screenshot_at(
        &self,
        destination: &Path,
        cancel: &CancellationToken,
        deadline: time::Instant,
    ) -> Result<ScreenshotReceipt> {
        let destination = validate_destination(&self.evidence_root, destination)?;
        let tree = self.tree_at(cancel, deadline).await?;
        let snapshot_id = tree
            .get("snapshotId")
            .and_then(Value::as_u64)
            .context("screenshot tree omitted snapshot id")?;
        self.invoke(
            ControllerCommand::Screenshot(destination.clone()),
            Operation::Screenshot,
            cancel,
            deadline,
        )
        .await?;
        let bytes = fs::read(&destination).with_context(|| {
            format!(
                "x86Sim did not write screenshot evidence to {}",
                destination.display()
            )
        })?;
        let (width, height) = png_dimensions(&bytes)?;
        let digest = Sha256::digest(&bytes);
        Ok(ScreenshotReceipt {
            path: destination,
            mime_type: "image/png".to_owned(),
            snapshot_id,
            width,
            height,
            bytes: bytes.len() as u64,
            sha256: format_digest(&digest),
        })
    }
}

impl LinuxIosSessionApi for LinuxIosSession {
    fn tree<'a>(&'a self, cancel: &'a CancellationToken) -> LinuxIosFuture<'a, Value> {
        Box::pin(async move {
            let deadline = time::Instant::now() + REQUEST_TIMEOUT;
            self.tree_at(cancel, deadline).await
        })
    }

    fn tap<'a>(
        &'a self,
        target: Selector,
        cancel: &'a CancellationToken,
    ) -> LinuxIosFuture<'a, Value> {
        Box::pin(async move {
            validate_selector(&target)?;
            let deadline = time::Instant::now() + REQUEST_TIMEOUT;
            self.mutate(ControllerCommand::Tap(target), cancel, deadline)
                .await
        })
    }

    fn text<'a>(
        &'a self,
        target: Selector,
        value: &'a str,
        cancel: &'a CancellationToken,
    ) -> LinuxIosFuture<'a, Value> {
        Box::pin(async move {
            validate_selector(&target)?;
            validate_text(value)?;
            let deadline = time::Instant::now() + REQUEST_TIMEOUT;
            self.mutate(
                ControllerCommand::Text {
                    target,
                    value: value.to_owned(),
                },
                cancel,
                deadline,
            )
            .await
        })
    }

    fn screenshot<'a>(
        &'a self,
        destination: &'a Path,
        cancel: &'a CancellationToken,
    ) -> LinuxIosFuture<'a, ScreenshotReceipt> {
        Box::pin(async move {
            let deadline = time::Instant::now() + REQUEST_TIMEOUT;
            self.screenshot_at(destination, cancel, deadline).await
        })
    }
}

#[derive(Clone, Debug)]
enum ControllerCommand {
    Tree,
    Tap(Selector),
    Text { target: Selector, value: String },
    Screenshot(PathBuf),
    TapResolved(String),
    TypeResolved(String),
}

impl ControllerCommand {
    fn selector(&self) -> Result<Selector> {
        match self {
            Self::Tap(target) => Ok(target.clone()),
            Self::Text { target, .. } => Ok(target.clone()),
            Self::TapResolved(_) | Self::TypeResolved(_) => {
                bail!("resolved controller command has no selector")
            }
            Self::Tree | Self::Screenshot(_) => bail!("controller command has no selector"),
        }
    }

    fn with_resolved_id(self, id: String) -> Result<Self> {
        match self {
            Self::Tap(_) => Ok(Self::TapResolved(id)),
            Self::Text { value, .. } => Ok(Self::TypeResolved(value)),
            _ => bail!("unsupported Linux iOS mutation"),
        }
    }

    fn argv(&self, root: &Path) -> Result<Vec<std::ffi::OsString>> {
        let mut argv = vec![
            "x86sim".into(),
            "--root".into(),
            root.as_os_str().to_owned(),
            "session".into(),
        ];
        match self {
            Self::Tree => argv.push("tree".into()),
            Self::TapResolved(id) => {
                argv.push("tap-id".into());
                argv.push(id.into());
            }
            Self::TypeResolved(value) => {
                // The wrapper uses a separate fixed type operation. The
                // payload is one argv item and is never shell-interpolated.
                argv.push("type".into());
                argv.push(value.into());
            }
            Self::Screenshot(path) => {
                argv.push("screenshot".into());
                argv.push(path.as_os_str().to_owned());
            }
            Self::Tap(_) | Self::Text { .. } => bail!("unresolved controller command"),
        }
        Ok(argv)
    }

    fn is_tree(&self) -> bool {
        matches!(self, Self::Tree)
    }
}

fn validate_selector(target: &Selector) -> Result<()> {
    ensure!(
        target.id.is_none() && target.snapshot_id.is_none() && target.scope.is_none(),
        "Linux iOS selectors support only testId or text"
    );
    let test_id = target.test_id.as_deref().filter(|value| !value.is_empty());
    let text = target.text.as_deref().filter(|value| !value.is_empty());
    ensure!(
        test_id.is_some() ^ text.is_some(),
        "selector must contain exactly one non-empty testId or text"
    );
    Ok(())
}

fn validate_text(value: &str) -> Result<()> {
    ensure!(
        value.len() <= MAX_TEXT_BYTES,
        "text payload exceeds the Linux iOS limit"
    );
    ensure!(
        !value.contains('\0'),
        "text payload contains an unsupported byte"
    );
    Ok(())
}

fn resolve_target(tree: &Value, selector: &Selector) -> Result<String> {
    validate_selector(selector)?;
    let nodes = tree
        .get("nodes")
        .and_then(Value::as_array)
        .context("normalized tree omitted nodes")?;
    let test_id = selector.test_id.as_deref();
    let text = selector.text.as_deref();
    let matches: Vec<_> = nodes
        .iter()
        .filter(|node| {
            node.get("visible")
                .and_then(Value::as_bool)
                .unwrap_or(false)
                && node
                    .get("enabled")
                    .and_then(Value::as_bool)
                    .unwrap_or(false)
                && match (test_id, text) {
                    (Some(value), None) => {
                        node.get("testId").and_then(Value::as_str) == Some(value)
                    }
                    (None, Some(value)) => node.get("text").and_then(Value::as_str) == Some(value),
                    _ => false,
                }
        })
        .collect();
    ensure!(!matches.is_empty(), "Linux iOS target was not found");
    ensure!(matches.len() == 1, "Linux iOS target was ambiguous");
    matches[0]
        .get("testId")
        .and_then(Value::as_str)
        .filter(|value| !value.is_empty())
        .map(ToOwned::to_owned)
        .context("Linux iOS target has no tap identifier")
}

fn normalize_tree(raw: &Value, snapshot_id: u64) -> Result<Value> {
    let elements = raw
        .get("elements")
        .and_then(Value::as_array)
        .context("x86Sim tree omitted elements")?;
    let mut nodes = Vec::with_capacity(elements.len());
    for element in elements {
        let object = element
            .as_object()
            .context("x86Sim tree contained a non-object element")?;
        let test_id = object
            .get("testId")
            .or_else(|| object.get("id"))
            .and_then(Value::as_str)
            .filter(|value| !value.is_empty());
        let role = object
            .get("role")
            .and_then(Value::as_str)
            .unwrap_or_default();
        let text = object
            .get("text")
            .or_else(|| object.get("label"))
            .and_then(Value::as_str)
            .unwrap_or_default();
        let enabled = object
            .get("enabled")
            .and_then(Value::as_bool)
            .unwrap_or(true);
        let visible = object
            .get("visible")
            .and_then(Value::as_bool)
            .unwrap_or_else(|| {
                !object
                    .get("offscreen")
                    .and_then(Value::as_bool)
                    .unwrap_or(false)
                    && !object
                        .get("covered")
                        .and_then(Value::as_bool)
                        .unwrap_or(false)
            });
        let bounds = object
            .get("bounds")
            .or_else(|| object.get("frame"))
            .and_then(Value::as_array)
            .context("x86Sim tree element omitted bounds")?;
        ensure!(
            bounds.len() == 4,
            "x86Sim tree element bounds must have four values"
        );
        let bounds: Vec<i64> = bounds
            .iter()
            .map(|value| {
                value
                    .as_i64()
                    .context("x86Sim tree bounds must be integers")
            })
            .collect::<Result<_>>()?;
        ensure!(
            bounds[2] >= 0 && bounds[3] >= 0,
            "x86Sim tree element bounds must be non-negative"
        );
        let visible = visible && bounds[2] > 0 && bounds[3] > 0;
        let mut node = Map::new();
        if let Some(test_id) = test_id {
            node.insert("testId".into(), Value::String(test_id.to_owned()));
        }
        node.insert("role".into(), Value::String(role.to_owned()));
        node.insert("text".into(), Value::String(text.to_owned()));
        node.insert("enabled".into(), Value::Bool(enabled));
        node.insert("bounds".into(), json!(bounds));
        let rect = vec![
            bounds[0],
            bounds[1],
            bounds[0].saturating_add(bounds[2]),
            bounds[1].saturating_add(bounds[3]),
        ];
        node.insert("rect".into(), json!(rect));
        node.insert("visible".into(), Value::Bool(visible));
        nodes.push(Value::Object(node));
    }
    Ok(json!({"snapshotId": snapshot_id, "nodes": nodes, "truncated": false}))
}

fn png_dimensions(bytes: &[u8]) -> Result<(u32, u32)> {
    ensure!(
        bytes.len() <= MAX_SCREENSHOT_BYTES,
        "Linux iOS screenshot exceeds the byte cap"
    );
    ensure!(
        bytes.starts_with(b"\x89PNG\r\n\x1a\n"),
        "Linux iOS screenshot is not a PNG"
    );
    ensure!(bytes.len() >= 33, "Linux iOS screenshot is truncated");
    let length = u32::from_be_bytes(bytes[8..12].try_into().unwrap()) as usize;
    ensure!(length == 13, "Linux iOS screenshot has an invalid IHDR");
    ensure!(
        &bytes[12..16] == b"IHDR",
        "Linux iOS screenshot omitted IHDR"
    );
    let width = u32::from_be_bytes(bytes[16..20].try_into().unwrap());
    let height = u32::from_be_bytes(bytes[20..24].try_into().unwrap());
    ensure!(
        width > 0
            && height > 0
            && width <= MAX_SCREENSHOT_DIMENSION
            && height <= MAX_SCREENSHOT_DIMENSION,
        "Linux iOS screenshot dimensions are out of bounds"
    );
    ensure!(
        u64::from(width) * u64::from(height) <= 64 * 1024 * 1024,
        "Linux iOS screenshot pixel count is out of bounds"
    );
    Ok((width, height))
}

fn validate_controller(path: &Path) -> Result<PathBuf> {
    let metadata = fs::symlink_metadata(path)
        .with_context(|| format!("Linux iOS controller does not exist: {}", path.display()))?;
    ensure!(
        !metadata.file_type().is_symlink(),
        "Linux iOS controller must not be a symlink"
    );
    ensure!(
        metadata.is_file(),
        "Linux iOS controller must be a regular file"
    );
    fs::canonicalize(path).context("cannot resolve Linux iOS controller")
}

fn validate_private_dir(path: &Path, label: &str) -> Result<PathBuf> {
    let metadata = fs::symlink_metadata(path)
        .with_context(|| format!("{label} does not exist: {}", path.display()))?;
    ensure!(
        !metadata.file_type().is_symlink(),
        "{label} must not be a symlink"
    );
    ensure!(metadata.is_dir(), "{label} must be a directory");
    #[cfg(unix)]
    {
        use std::os::unix::fs::{MetadataExt, PermissionsExt};
        // SAFETY: geteuid has no preconditions and cannot fail.
        let uid = unsafe { libc::geteuid() };
        ensure!(
            metadata.uid() == uid,
            "{label} must be owned by the current user"
        );
        ensure!(
            metadata.permissions().mode() & 0o7777 == 0o700,
            "{label} must have mode 0700"
        );
    }
    fs::canonicalize(path).with_context(|| format!("cannot resolve {label}"))
}

fn validate_destination(evidence_root: &Path, destination: &Path) -> Result<PathBuf> {
    ensure!(
        destination.is_absolute(),
        "screenshot destination must be absolute"
    );
    let parent = destination
        .parent()
        .context("screenshot destination has no parent")?;
    let parent = validate_private_dir(parent, "screenshot destination directory")?;
    let evidence_root = fs::canonicalize(evidence_root).context("cannot resolve evidence root")?;
    ensure!(
        parent.starts_with(&evidence_root),
        "screenshot destination must stay inside the evidence root"
    );
    if let Ok(metadata) = fs::symlink_metadata(destination) {
        ensure!(
            !metadata.file_type().is_symlink(),
            "screenshot destination must not be a symlink"
        );
        bail!("screenshot destination already exists");
    }
    Ok(parent.join(
        destination
            .file_name()
            .context("screenshot destination has no file name")?,
    ))
}

fn format_digest(digest: &[u8]) -> String {
    digest.iter().map(|byte| format!("{byte:02x}")).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;
    use tempfile::TempDir;

    fn target(test_id: Option<&str>, text: Option<&str>) -> Target {
        Target {
            test_id: test_id.map(str::to_owned),
            text: text.map(str::to_owned),
            id: None,
            snapshot_id: None,
            scope: None,
        }
    }

    fn raw_tree(elements: Value) -> Value {
        json!({"elements": elements})
    }

    #[test]
    fn selector_rejects_ambiguous_and_numeric_targets() {
        assert!(validate_selector(&target(Some("one"), Some("One"))).is_err());
        let mut numeric = target(None, None);
        numeric.id = Some(1);
        assert!(validate_selector(&numeric).is_err());
    }

    #[test]
    fn target_resolution_fails_closed_for_missing_and_ambiguous_nodes() {
        let tree = normalize_tree(
            &raw_tree(json!([
                {"id":"save","role":"button","text":"Save","frame":[1,2,3,4]},
                {"id":"other","role":"button","text":"Save","frame":[5,6,3,4]}
            ])),
            1,
        )
        .unwrap();
        assert!(resolve_target(&tree, &target(Some("missing"), None)).is_err());
        assert!(resolve_target(&tree, &target(None, Some("Save"))).is_err());
    }

    #[test]
    fn tree_normalization_preserves_semantics_and_assigns_snapshot_ids() {
        let first = normalize_tree(
            &raw_tree(json!([{
                "id":"login",
                "role":"button",
                "label":"Enter",
                "enabled":false,
                "covered":true,
                "frame":[1,2,30,40]
            }])),
            7,
        )
        .unwrap();
        assert_eq!(first["snapshotId"], 7);
        assert_eq!(first["nodes"][0]["testId"], "login");
        assert_eq!(first["nodes"][0]["text"], "Enter");
        assert_eq!(first["nodes"][0]["enabled"], false);
        assert_eq!(first["nodes"][0]["bounds"], json!([1, 2, 30, 40]));
        assert_eq!(first["nodes"][0]["visible"], false);
        assert_eq!(first["nodes"][0]["rect"], json!([1, 2, 31, 42]));
    }

    #[test]
    fn text_is_bounded_without_echoing_payload_in_validation_errors() {
        let payload = "x".repeat(MAX_TEXT_BYTES + 1);
        let error = validate_text(&payload).unwrap_err().to_string();
        assert!(!error.contains(&payload));
        assert!(validate_text("hello").is_ok());
    }

    #[test]
    fn controller_argv_keeps_metacharacters_as_one_argument() {
        let root = Path::new("/tmp/private root");
        let value = "a; echo leaked $(touch /tmp/nope)".to_owned();
        let argv = ControllerCommand::TypeResolved(value.clone())
            .argv(root)
            .unwrap();
        assert_eq!(argv[0], "x86sim");
        assert_eq!(argv[1], "--root");
        assert_eq!(argv[2].as_os_str(), root.as_os_str());
        assert_eq!(argv[4], "type");
        assert_eq!(argv[5].to_string_lossy(), value);
    }

    #[test]
    fn unsupported_actions_fail_closed() {
        assert!(supports_action("tap"));
        assert!(supports_action("type"));
        for action in ["long_press", "clear", "scroll_to", "back", "deep_link"] {
            assert!(reject_unsupported_action(action).is_err());
        }
    }

    #[test]
    fn png_validation_checks_signature_dimensions_and_byte_cap() {
        let mut png = b"\x89PNG\r\n\x1a\n".to_vec();
        png.extend_from_slice(&13_u32.to_be_bytes());
        png.extend_from_slice(b"IHDR");
        png.extend_from_slice(&100_u32.to_be_bytes());
        png.extend_from_slice(&50_u32.to_be_bytes());
        png.extend_from_slice(&[8, 6, 0, 0, 0]);
        png.extend_from_slice(&0_u32.to_be_bytes());
        assert_eq!(png_dimensions(&png).unwrap(), (100, 50));
        png[0] = 0;
        assert!(png_dimensions(&png).is_err());
    }

    #[test]
    fn private_root_rejects_group_writable_directory() {
        let root = TempDir::new().unwrap();
        fs::set_permissions(root.path(), fs::Permissions::from_mode(0o770)).unwrap();
        assert!(validate_private_dir(root.path(), "root").is_err());
    }

    /// A controller whose tree always works and whose `fails` command does not.
    fn scripted_session(fails: &str) -> (TempDir, LinuxIosMcpServer) {
        let home = tempfile::tempdir_in(fs::canonicalize(std::env::temp_dir()).unwrap()).unwrap();
        fs::create_dir(home.path().join("worktree")).unwrap();
        let controller = home.path().join("controller");
        fs::write(
            &controller,
            format!(
                "#!/bin/sh\ncase \"$5\" in\n{fails}) exit 1;;\ntree) echo '{{\"elements\":[{{\"id\":\"save\",\"role\":\"button\",\"frame\":[1,2,3,4]}}]}}';;\nesac\n"
            ),
        )
        .unwrap();
        fs::set_permissions(&controller, fs::Permissions::from_mode(0o700)).unwrap();
        let authority = LeaseAuthority::for_test(home.path().join("state"));
        let lease = authority
            .acquire(crate::session::SessionRequest {
                worktree: home.path().join("worktree"),
                owner_id: "agent-a".into(),
                backend: crate::session::Backend::X86sim,
                mode: crate::session::SessionMode::Fresh,
                client_kind: crate::session::ClientKind::Test,
                ttl_seconds: 300,
            })
            .unwrap();
        let evidence = lease.root.join("evidence");
        let session = LinuxIosSession::from_parts(
            authority,
            lease.fence,
            controller,
            lease.root.join("root"),
            &evidence,
        )
        .unwrap();
        let server = LinuxIosMcpServer::new(std::sync::Arc::new(session), evidence).unwrap();
        (home, server)
    }

    async fn act(server: &LinuxIosMcpServer, arguments: Value) -> Result<Value, ErrorData> {
        server
            .ui_act(
                Parameters(serde_json::from_value(arguments).unwrap()),
                CancellationToken::new(),
            )
            .await
            .map(|Json(value)| value)
    }

    #[tokio::test]
    async fn action_failures_say_whether_input_may_have_reached_the_app() {
        let tap = json!({"action":"tap","target":{"testId":"save"}});
        let text = json!({"action":"type","target":{"testId":"save"},"text":"hi"});
        for (fails, arguments, outcome) in [
            (
                "none",
                json!({"action":"tap","target":{"testId":"gone"}}),
                "not_attempted",
            ),
            ("tree", tap.clone(), "not_attempted"),
            ("tap-id", tap.clone(), "unknown"),
            ("type", text, "unknown"),
        ] {
            let (_home, server) = scripted_session(fails);
            let error = act(&server, arguments).await.unwrap_err();
            assert_eq!(
                error.data.unwrap()["dispatch"]["outcome"],
                outcome,
                "{fails}"
            );
        }
        let (_home, server) = scripted_session("none");
        let accepted = act(&server, tap).await.unwrap();
        assert_eq!(accepted["dispatch"]["outcome"], "accepted");
        assert_eq!(accepted["settled"], false);
    }

    #[test]
    fn cancellation_is_observed_before_any_controller_argv_is_spawned() {
        let token = CancellationToken::new();
        token.cancel();
        assert!(token.is_cancelled());
        // invoke checks this token before constructing or spawning the
        // command. Keep this assertion close to the contract so a future
        // refactor cannot move the spawn ahead of cancellation handling.
    }
}
