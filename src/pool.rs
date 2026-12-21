//! Lease-authorized, embedded ReDroid pool gateway.
//!
//! This module owns the authority boundary for the Python pool implementation.
//! The proof file is read and authenticated here, while the child receives only
//! a one-shot inherited pipe (embedded sources are sent first, then one grant).
//! Python is embedded at build time;
//! no checkout, `PYTHONPATH`, or caller-controlled script is imported.

use anyhow::{Context, Result, bail, ensure};
use clap::{Args, Subcommand, ValueEnum};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::HashSet;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use crate::session::{Backend, BoundEndpoint, LeaseAuthority, Operation};

const PROOF_BYTES: usize = 32;
const MAX_POOL_SIZE: usize = 64;
const DEFAULT_POOL_SIZE: usize = 1;
const DEFAULT_BASE_PORT: u16 = 5555;
const PRIVATE_CHANNEL_AUTHORITY: &str = "ashnazg-lease-authority-v1";
const PRIVATE_CHANNEL_SCHEMA: &str = "inherited-pipe-v1";
const GRANT_SCHEMA: u64 = 1;
const GRANT_TTL: Duration = Duration::from_secs(30);
const RELEASE_CONSENT: &str = "verified_cleanup";
const RECOVERY_CONSENT: &str = "operator_recovery";

#[derive(Clone, Copy, Debug, Eq, PartialEq, ValueEnum)]
pub enum PoolMode {
    Restart,
    Reset,
    Clean,
    Fresh,
}

impl PoolMode {
    fn as_str(self) -> &'static str {
        match self {
            Self::Restart => "restart",
            Self::Reset => "reset",
            Self::Clean => "clean",
            Self::Fresh => "fresh",
        }
    }
}

#[derive(Debug, Args)]
pub struct PoolArgs {
    /// Private 0700 directory used for pool state and slot data.
    #[arg(long, value_name = "DIRECTORY")]
    pub state_dir: PathBuf,
    /// Immutable image profile understood by the embedded ReDroid supervisor.
    #[arg(long, default_value = "android15-64only", value_parser = ["android15-64only"])]
    pub profile: String,
    /// Number of isolated slots (bounded to 64).
    #[arg(long, default_value_t = DEFAULT_POOL_SIZE)]
    pub size: usize,
    /// First loopback ADB port; one port is reserved per slot.
    #[arg(long, default_value_t = DEFAULT_BASE_PORT)]
    pub base_port: u16,
    /// Trusted executable that creates each private Binderfs guest mount.
    #[arg(long, value_name = "EXECUTABLE")]
    pub binder_bootstrap: Option<PathBuf>,
    /// Package reset by the explicit `reset` mode.
    #[arg(long)]
    pub app_package: Option<String>,
    #[command(subcommand)]
    pub command: PoolCommand,
}

#[derive(Debug, Subcommand)]
pub enum PoolCommand {
    /// Read pool state. This does not require a lease proof.
    Status,
    /// Allocate a free, reset-verified slot to an active Redroid lease.
    Acquire(PoolAcquireArgs),
    /// Stop and retire a slot, then release the lease after verified cleanup.
    Release(PoolLeaseArgs),
    /// Reconnect an already-ready slot owned by the active lease.
    Reconnect(PoolLeaseArgs),
    /// Bounded replenishment under the same active lease authority grant.
    Replenish(PoolReplenishArgs),
    /// Recover one stale slot only with an explicit operator consent value.
    Recover(PoolRecoverArgs),
    /// Publish a verified stopped-clean template under the active lease.
    Template(PoolTemplateArgs),
    /// Repair one quarantined slot after verified ownership cleanup.
    Repair(PoolRepairArgs),
    /// Shrink unleased ready slots under a verified pressure decision.
    Shrink(PoolShrinkArgs),
}

#[derive(Clone, Debug, Args)]
pub struct PoolLeaseArgs {
    #[arg(long = "session-id")]
    pub session_id: String,
    #[arg(long = "owner-id")]
    pub owner_id: String,
    #[arg(long)]
    pub generation: u64,
    /// 0600 proof file created by `ashnazg session start --proof-out`.
    #[arg(
        long = "proof-file",
        visible_alias = "lease-proof",
        value_name = "FILE"
    )]
    pub proof_file: PathBuf,
}

#[derive(Clone, Debug, Args)]
pub struct PoolAcquireArgs {
    #[command(flatten)]
    pub lease: PoolLeaseArgs,
    #[arg(long, value_enum)]
    pub mode: PoolMode,
}

#[derive(Clone, Debug, Args)]
pub struct PoolReplenishArgs {
    #[command(flatten)]
    pub lease: PoolLeaseArgs,
    #[arg(long)]
    pub target_ready: usize,
}

#[derive(Clone, Debug, Args)]
pub struct PoolRecoverArgs {
    #[command(flatten)]
    pub lease: PoolLeaseArgs,
    #[arg(long = "slot-id")]
    pub slot_id: String,
    /// Explicit operator consent required for stale-slot recovery.
    #[arg(long)]
    pub consent: String,
}

#[derive(Clone, Debug, Args)]
pub struct PoolTemplateArgs {
    #[command(flatten)]
    pub lease: PoolLeaseArgs,
    #[arg(long)]
    pub source_sha: Option<String>,
    #[arg(long)]
    pub app_sha: Option<String>,
    #[arg(long)]
    pub agent_sha: Option<String>,
    #[arg(long)]
    pub fixture_sha: Option<String>,
}

#[derive(Clone, Debug, Args)]
pub struct PoolRepairArgs {
    #[command(flatten)]
    pub lease: PoolLeaseArgs,
    #[arg(long = "slot-id")]
    pub slot_id: String,
}

#[derive(Clone, Debug, Args)]
pub struct PoolShrinkArgs {
    #[command(flatten)]
    pub lease: PoolLeaseArgs,
    #[arg(long, default_value_t = 0)]
    pub min_ready: usize,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum AuthorizedOperation {
    Acquire,
    Release,
    Reconnect,
    Replenish,
    Recover,
    Template,
    Repair,
    Shrink,
}

impl AuthorizedOperation {
    fn cli_name(self) -> &'static str {
        match self {
            Self::Acquire => "acquire",
            Self::Release => "release",
            Self::Reconnect => "reconnect",
            Self::Replenish => "replenish",
            Self::Recover => "recover",
            Self::Template => "template",
            Self::Repair => "repair",
            Self::Shrink => "shrink",
        }
    }

    fn authority_operation(self) -> Operation {
        match self {
            Self::Acquire | Self::Reconnect | Self::Replenish => Operation::Start,
            Self::Release => Operation::Stop,
            Self::Recover | Self::Repair | Self::Shrink => Operation::Cleanup,
            Self::Template => Operation::Start,
        }
    }

    fn consent(self) -> &'static str {
        match self {
            Self::Acquire => "lease_start",
            Self::Release => "release",
            Self::Reconnect => "same_owner_reconnect",
            Self::Replenish => "background_replenish",
            Self::Recover => RECOVERY_CONSENT,
            Self::Template => "template_create",
            Self::Repair => "operator_repair",
            Self::Shrink => "pressure_shrink",
        }
    }
}

pub fn run(args: PoolArgs) -> Result<()> {
    let validated = ValidatedPool::from_args(&args)?;
    match &args.command {
        PoolCommand::Status => {
            let output = run_status(&validated)?;
            write_child_output(&output);
            Ok(())
        }
        PoolCommand::Acquire(request) => {
            let operation = AuthorizedOperation::Acquire;
            let lease = validate_lease_args(&request.lease)?;
            run_lease_operation(
                &validated,
                LeaseOperationRequest {
                    operation,
                    lease: &lease,
                    mode: Some(request.mode.as_str()),
                    target_ready: None,
                    slot_id: None,
                    consent: None,
                    template: None,
                    min_ready: None,
                },
            )
        }
        PoolCommand::Release(request) => {
            let operation = AuthorizedOperation::Release;
            let lease = validate_lease_args(request)?;
            run_lease_operation(
                &validated,
                LeaseOperationRequest {
                    operation,
                    lease: &lease,
                    mode: None,
                    target_ready: None,
                    slot_id: None,
                    consent: None,
                    template: None,
                    min_ready: None,
                },
            )
        }
        PoolCommand::Reconnect(request) => {
            let operation = AuthorizedOperation::Reconnect;
            let lease = validate_lease_args(request)?;
            run_lease_operation(
                &validated,
                LeaseOperationRequest {
                    operation,
                    lease: &lease,
                    mode: None,
                    target_ready: None,
                    slot_id: None,
                    consent: None,
                    template: None,
                    min_ready: None,
                },
            )
        }
        PoolCommand::Replenish(request) => {
            let operation = AuthorizedOperation::Replenish;
            ensure!(
                request.target_ready <= MAX_POOL_SIZE,
                "target-ready must be between 0 and {MAX_POOL_SIZE}"
            );
            let lease = validate_lease_args(&request.lease)?;
            run_lease_operation(
                &validated,
                LeaseOperationRequest {
                    operation,
                    lease: &lease,
                    mode: None,
                    target_ready: Some(request.target_ready),
                    slot_id: None,
                    consent: None,
                    template: None,
                    min_ready: None,
                },
            )
        }
        PoolCommand::Recover(request) => {
            let operation = AuthorizedOperation::Recover;
            let lease = validate_lease_args(&request.lease)?;
            validate_slot_id(&request.slot_id)?;
            ensure!(
                request.consent == RECOVERY_CONSENT,
                "recover requires --consent {RECOVERY_CONSENT}"
            );
            run_lease_operation(
                &validated,
                LeaseOperationRequest {
                    operation,
                    lease: &lease,
                    mode: None,
                    target_ready: None,
                    slot_id: Some(&request.slot_id),
                    consent: Some(&request.consent),
                    template: None,
                    min_ready: None,
                },
            )
        }
        PoolCommand::Template(request) => {
            let operation = AuthorizedOperation::Template;
            let lease = validate_lease_args(&request.lease)?;
            validate_template_args(request)?;
            run_lease_operation(
                &validated,
                LeaseOperationRequest {
                    operation,
                    lease: &lease,
                    mode: None,
                    target_ready: None,
                    slot_id: None,
                    consent: None,
                    template: Some(request),
                    min_ready: None,
                },
            )
        }
        PoolCommand::Repair(request) => {
            let operation = AuthorizedOperation::Repair;
            let lease = validate_lease_args(&request.lease)?;
            validate_slot_id(&request.slot_id)?;
            run_lease_operation(
                &validated,
                LeaseOperationRequest {
                    operation,
                    lease: &lease,
                    mode: None,
                    target_ready: None,
                    slot_id: Some(&request.slot_id),
                    consent: None,
                    template: None,
                    min_ready: None,
                },
            )
        }
        PoolCommand::Shrink(request) => {
            let operation = AuthorizedOperation::Shrink;
            ensure!(
                request.min_ready <= validated.size,
                "min-ready exceeds pool size"
            );
            let lease = validate_lease_args(&request.lease)?;
            run_lease_operation(
                &validated,
                LeaseOperationRequest {
                    operation,
                    lease: &lease,
                    mode: None,
                    target_ready: None,
                    slot_id: None,
                    consent: None,
                    template: None,
                    min_ready: Some(request.min_ready),
                },
            )
        }
    }
}

#[derive(Clone, Debug)]
struct ValidatedPool {
    state_dir: PathBuf,
    profile: String,
    size: usize,
    base_port: u16,
    binder_bootstrap: Option<PathBuf>,
    app_package: Option<String>,
}

impl ValidatedPool {
    fn from_args(args: &PoolArgs) -> Result<Self> {
        ensure!(
            args.state_dir.is_absolute(),
            "pool --state-dir must be an absolute path"
        );
        ensure!(
            !args.state_dir.to_string_lossy().contains('\0'),
            "pool --state-dir contains NUL"
        );
        let read_only = matches!(&args.command, PoolCommand::Status);
        if !read_only {
            ensure!(
                args.size >= 1 && args.size <= MAX_POOL_SIZE,
                "pool size must be between 1 and {MAX_POOL_SIZE}"
            );
            ensure!(
                args.base_port >= 1024
                    && (args.base_port as usize) <= 65535usize.saturating_sub(args.size),
                "pool base port cannot provide the configured slot range"
            );
            ensure!(
                args.profile == "android15-64only",
                "ReDroid pool requires the android15-64only private-Binder profile"
            );
            let binder_bootstrap = args
                .binder_bootstrap
                .as_ref()
                .context("mutating pool operations require --binder-bootstrap")?;
            validate_private_executable(binder_bootstrap).context("invalid --binder-bootstrap")?;
        }
        if let Some(package) = &args.app_package {
            validate_package(package)?;
        }
        Ok(Self {
            state_dir: args.state_dir.clone(),
            profile: args.profile.clone(),
            size: args.size,
            base_port: args.base_port,
            binder_bootstrap: args.binder_bootstrap.clone(),
            app_package: args.app_package.clone(),
        })
    }
}

#[derive(Clone, Debug)]
struct LeaseInput {
    session_id: String,
    owner_id: String,
    generation: u64,
    proof_file: PathBuf,
}

fn validate_lease_args(args: &PoolLeaseArgs) -> Result<LeaseInput> {
    ensure!(
        args.session_id.len() == 32 && args.session_id.bytes().all(|byte| byte.is_ascii_hexdigit()),
        "session id must be 32 hexadecimal characters"
    );
    ensure!(
        !args.owner_id.is_empty()
            && args.owner_id.len() <= 128
            && !args.owner_id.contains("..")
            && args
                .owner_id
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-')),
        "owner id contains unsupported characters"
    );
    ensure!(args.generation > 0, "generation must be positive");
    ensure!(
        args.proof_file.is_absolute(),
        "proof file must be an absolute path"
    );
    Ok(LeaseInput {
        session_id: args.session_id.clone(),
        owner_id: args.owner_id.clone(),
        generation: args.generation,
        proof_file: args.proof_file.clone(),
    })
}

fn validate_slot_id(slot_id: &str) -> Result<()> {
    ensure!(
        slot_id.len() == 7
            && slot_id.starts_with("slot-")
            && slot_id[5..].bytes().all(|byte| byte.is_ascii_digit()),
        "slot id must match slot-NN"
    );
    Ok(())
}

fn validate_package(package: &str) -> Result<()> {
    ensure!(
        !package.is_empty() && package.len() <= 255,
        "invalid Android package name"
    );
    ensure!(
        package
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_')),
        "invalid Android package name"
    );
    Ok(())
}

fn validate_hex_digest(value: Option<&String>, field: &str, lengths: &[usize]) -> Result<()> {
    if let Some(value) = value {
        ensure!(
            lengths.contains(&value.len()) && value.bytes().all(|byte| byte.is_ascii_hexdigit()),
            "{field} must be hexadecimal with a supported length"
        );
    }
    Ok(())
}

fn validate_template_args(args: &PoolTemplateArgs) -> Result<()> {
    ensure!(
        args.source_sha.is_some() && args.app_sha.is_some(),
        "template requires --source-sha and --app-sha"
    );
    validate_hex_digest(args.source_sha.as_ref(), "source-sha", &[40, 64])?;
    validate_hex_digest(args.app_sha.as_ref(), "app-sha", &[64])?;
    validate_hex_digest(args.agent_sha.as_ref(), "agent-sha", &[64])?;
    validate_hex_digest(args.fixture_sha.as_ref(), "fixture-sha", &[64])?;
    Ok(())
}

fn validate_private_executable(path: &Path) -> Result<()> {
    let metadata = fs::symlink_metadata(path)
        .with_context(|| format!("Binder bootstrap does not exist: {}", path.display()))?;
    ensure!(
        metadata.file_type().is_file(),
        "Binder bootstrap is not a regular file"
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        ensure!(
            metadata.uid() == unsafe { libc::geteuid() },
            "Binder bootstrap owner mismatch"
        );
        ensure!(
            metadata.mode() & 0o111 != 0,
            "Binder bootstrap is not executable"
        );
        ensure!(
            metadata.mode() & 0o022 == 0,
            "Binder bootstrap is group/world writable"
        );
    }
    Ok(())
}

fn read_proof(path: &Path) -> Result<Vec<u8>> {
    let metadata = fs::symlink_metadata(path)
        .with_context(|| format!("cannot inspect proof file: {}", path.display()))?;
    ensure!(
        metadata.file_type().is_file(),
        "proof file is not a regular file"
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        ensure!(
            metadata.uid() == unsafe { libc::geteuid() },
            "proof file owner mismatch"
        );
        ensure!(
            metadata.mode() & 0o077 == 0,
            "proof file must not be group/world readable"
        );
    }
    let proof =
        fs::read(path).with_context(|| format!("cannot read proof file: {}", path.display()))?;
    ensure!(
        proof.len() == PROOF_BYTES,
        "proof file must contain exactly 32 bytes"
    );
    Ok(proof)
}

fn run_status(pool: &ValidatedPool) -> Result<Vec<u8>> {
    let root_metadata = fs::symlink_metadata(&pool.state_dir).with_context(|| {
        format!(
            "pool state directory does not exist: {}",
            pool.state_dir.display()
        )
    })?;
    ensure!(
        root_metadata.file_type().is_dir(),
        "pool state root is not a directory"
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        ensure!(
            root_metadata.uid() == unsafe { libc::geteuid() } && root_metadata.mode() & 0o077 == 0,
            "pool state root must be owned by the current user and private"
        );
    }
    let state_path = pool.state_dir.join("pool.json");
    let metadata = fs::symlink_metadata(&state_path)
        .with_context(|| format!("pool state does not exist: {}", state_path.display()))?;
    ensure!(
        metadata.file_type().is_file(),
        "pool state is not a regular file"
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        ensure!(
            metadata.uid() == unsafe { libc::geteuid() } && metadata.mode() & 0o077 == 0,
            "pool state file must be owned by the current user and private"
        );
    }
    let bytes = fs::read(&state_path).context("cannot read pool state")?;
    let mut value: Value = serde_json::from_slice(&bytes).context("pool state is invalid JSON")?;
    let object = value
        .as_object_mut()
        .context("pool state must be a JSON object")?;
    ensure!(
        object.get("schema") == Some(&json!(1)),
        "pool state schema is invalid"
    );
    let state_size = object
        .get("size")
        .and_then(Value::as_u64)
        .and_then(|size| usize::try_from(size).ok())
        .context("pool state size is invalid")?;
    ensure!(
        (1..=MAX_POOL_SIZE).contains(&state_size),
        "pool state size is outside the supported range"
    );
    ensure!(
        matches!(
            object.get("profile").and_then(Value::as_str),
            Some("android15-64only")
        ),
        "pool state profile is not the supported private-Binder profile"
    );
    let slots = object
        .get("slots")
        .and_then(Value::as_array)
        .context("pool state slots must be an array")?;
    ensure!(
        slots.len() == state_size,
        "pool state slot count does not match its size"
    );
    for (index, slot) in slots.iter().enumerate() {
        let expected_slot = format!("slot-{index:02}");
        ensure!(
            slot.get("slot_id").and_then(Value::as_str) == Some(expected_slot.as_str()),
            "pool state contains an invalid slot id"
        );
        ensure!(
            slot.get("adb_port")
                .and_then(Value::as_u64)
                .is_some_and(|port| (1..=u64::from(u16::MAX)).contains(&port)),
            "pool state contains an invalid ADB port"
        );
        ensure!(
            matches!(
                slot.get("state").and_then(Value::as_str),
                Some(
                    "free"
                        | "booting"
                        | "resetting"
                        | "ready"
                        | "active"
                        | "draining"
                        | "quarantined"
                )
            ),
            "pool state contains an invalid slot state"
        );
    }
    let active = slots
        .iter()
        .filter(|slot| {
            matches!(
                slot.get("state").and_then(Value::as_str),
                Some("ready" | "active" | "booting" | "resetting" | "draining")
            )
        })
        .count();
    let ready = slots
        .iter()
        .filter(|slot| slot.get("state").and_then(Value::as_str) == Some("ready"))
        .count();
    object.insert("active".to_owned(), json!(active));
    object.insert("ready".to_owned(), json!(ready));
    Ok(serde_json::to_vec_pretty(&value)?)
}

struct LeaseOperationRequest<'a> {
    operation: AuthorizedOperation,
    lease: &'a LeaseInput,
    mode: Option<&'a str>,
    target_ready: Option<usize>,
    slot_id: Option<&'a str>,
    consent: Option<&'a str>,
    template: Option<&'a PoolTemplateArgs>,
    min_ready: Option<usize>,
}

fn run_lease_operation(pool: &ValidatedPool, request: LeaseOperationRequest<'_>) -> Result<()> {
    let LeaseOperationRequest {
        operation,
        lease,
        mode,
        target_ready,
        slot_id,
        consent,
        template,
        min_ready,
    } = request;
    ensure!(
        consent.unwrap_or(operation.consent()) == operation.consent(),
        "pool operation consent does not match the requested operation"
    );
    if let Some(slot_id) = slot_id {
        validate_slot_id(slot_id)?;
    }
    let proof = read_proof(&lease.proof_file)?;
    let authority = LeaseAuthority::from_user_state()?;
    let fence =
        authority.authenticate(&lease.session_id, lease.generation, &lease.owner_id, &proof)?;
    // A slot outlives an expired or draining lease, so its authenticated
    // holder must still be able to give it back, even after a failed release
    // left it quarantined.
    let teardown = matches!(
        operation,
        AuthorizedOperation::Release | AuthorizedOperation::Repair | AuthorizedOperation::Recover
    );
    let handle = if teardown {
        authority.assert_teardown(&fence)?
    } else {
        authority.assert_current(&fence, operation.authority_operation())?
    };
    ensure!(
        handle.backend == Backend::Redroid,
        "pool lease backend must be redroid"
    );
    let existing_endpoint = handle
        .endpoints
        .first()
        .map(|endpoint| (endpoint.name.clone(), endpoint.address.clone()));
    // One lease can own several slots: a retried acquire leaves the failed one
    // quarantined under it. Free one slot's endpoint for the next lease, and
    // detach this lease only once the pool records no slot under it.
    let detach = |freed_port: Option<u16>| {
        let address = freed_port.map(|port| format!("127.0.0.1:{port}"));
        authority.mark_detached(&fence, address.as_deref(), || {
            let held = owned_slots(pool, lease)?;
            Ok(held.into_iter().map(|slot| slot.address).collect())
        })
    };
    let worker_id = worker_id(lease);
    let expires_at_unix_ms = now_unix_ms().saturating_add(GRANT_TTL.as_millis() as u64);
    let grant = build_grant(lease, operation, mode, &worker_id, expires_at_unix_ms);
    validate_worker_grant(&grant, lease, operation, mode, &worker_id, now_unix_ms())?;
    let attach = matches!(
        operation,
        AuthorizedOperation::Acquire
            | AuthorizedOperation::Reconnect
            | AuthorizedOperation::Replenish
    );
    let (status, output, after) = {
        let guard = if teardown {
            authority.begin_teardown(&fence)?
        } else {
            authority.begin_operation(&fence, operation.authority_operation())?
        };
        guard.check()?;
        // The child may create a live supervisor/container. Record that boundary
        // before spawning it so crash recovery cannot treat this generation as a
        // resource-free reservation. Recovery itself only repairs a stale slot.
        if attach {
            authority.mark_attached(&fence)?;
        }
        let nonce = grant
            .get("nonce")
            .and_then(Value::as_str)
            .context("pool grant nonce is missing")?;
        let args = pool_args(
            pool,
            PoolRunnerArgs {
                operation: operation.cli_name(),
                grant_stdin: true,
                lease: if matches!(
                    operation,
                    AuthorizedOperation::Recover
                        | AuthorizedOperation::Template
                        | AuthorizedOperation::Repair
                        | AuthorizedOperation::Shrink
                ) {
                    None
                } else {
                    Some(lease)
                },
                mode,
                target_ready,
                slot_id,
                consent: (operation == AuthorizedOperation::Recover)
                    .then_some(consent.unwrap_or(operation.consent())),
                template,
                min_ready,
            },
        );
        let (status, output) = run_python(pool, args, Some(nonce), Some(&grant))?;
        let after = guard.check()?;
        (status, output, after)
    };
    write_child_output(&output);
    if !status.success() {
        // A refused acquire may never have reserved a slot. The refusal is the
        // error to report, so a failure here only leaves the lease attached.
        if attach && let Err(error) = detach(None) {
            eprintln!("warning: the lease stays attached: {error:#}");
        }
        bail!("embedded ReDroid pool operation failed");
    }
    if operation == AuthorizedOperation::Acquire {
        let port = output_port(&output).context("pool acquire returned no ADB endpoint")?;
        require_backend_receipt(pool, &output, lease, None, None)?;
        let state = parse_child_output(&output)?;
        ensure!(
            matches!(
                state.get("state").and_then(Value::as_str),
                Some("ready" | "active")
            ),
            "pool acquire returned an unusable slot state"
        );
        let endpoint = BoundEndpoint {
            name: "adb".to_owned(),
            address: format!("127.0.0.1:{port}"),
        };
        if let Some((name, address)) = existing_endpoint {
            ensure!(
                handle.endpoints.len() == 1 && name == endpoint.name && address == endpoint.address,
                "pool acquire returned an endpoint different from the active lease"
            );
        } else {
            authority.publish_endpoints(&after.fence, vec![endpoint])?;
        }
    } else if operation == AuthorizedOperation::Reconnect {
        require_backend_receipt(pool, &output, lease, Some("active"), None)?;
    } else if operation == AuthorizedOperation::Release {
        require_backend_receipt(pool, &output, lease, Some("free"), None)?;
        require_cleanup_receipt(&output)?;
        // The operation guard is deliberately out of scope here.  drain and
        // mark_detached need the exclusive operations lock and would deadlock
        // if a shared guard remained alive.
        authority.drain(&fence)?;
        let port = output_port(&output).context("pool release returned no ADB port")?;
        ensure!(
            detach(Some(port))?,
            "the slot was released, but the lease stays draining because it still holds {}. \
             Release a ready slot, repair a quarantined one or recover an interrupted one, \
             then run session release",
            match owned_slots(pool, lease)? {
                held if held.is_empty() => "an endpoint outside this pool".to_owned(),
                held => held
                    .iter()
                    .map(|slot| slot.label.as_str())
                    .collect::<Vec<_>>()
                    .join(", "),
            }
        );
        authority.release(&fence)?;
    } else if operation == AuthorizedOperation::Recover {
        require_backend_receipt(pool, &output, lease, Some("free"), slot_id)?;
        require_recovery_receipt(&output, slot_id.context("recovery slot id is missing")?)?;
        detach(Some(
            output_port(&output).context("pool result has no ADB port")?,
        ))?;
    } else if operation == AuthorizedOperation::Replenish {
        require_replenish_receipts(pool, &output, lease)?;
        // Refilled slots were handed to the pool and carry no lease.
        detach(None)?;
    } else if operation == AuthorizedOperation::Template {
        require_template_result(
            pool,
            &output,
            template.context("template request metadata is missing")?,
        )?;
    } else if operation == AuthorizedOperation::Repair {
        require_backend_receipt(pool, &output, lease, Some("free"), slot_id)?;
        detach(Some(
            output_port(&output).context("pool result has no ADB port")?,
        ))?;
    } else if operation == AuthorizedOperation::Shrink {
        require_shrink_result(pool, &output)?;
    }
    Ok(())
}

struct OwnedSlot {
    /// Slot id and state, for messages.
    label: String,
    address: String,
}

/// Slots the pool still records under this exact lease generation.
fn owned_slots(pool: &ValidatedPool, lease: &LeaseInput) -> Result<Vec<OwnedSlot>> {
    let state: Value = serde_json::from_slice(&run_status(pool)?)?;
    let slots = state
        .get("slots")
        .and_then(Value::as_array)
        .context("pool state slots must be an array")?;
    Ok(slots
        .iter()
        .filter(|slot| {
            slot.get("session_id").and_then(Value::as_str) == Some(lease.session_id.as_str())
                && slot.get("owner_id").and_then(Value::as_str) == Some(lease.owner_id.as_str())
                && slot.get("generation").and_then(Value::as_u64) == Some(lease.generation)
        })
        .filter_map(|slot| {
            let id = slot.get("slot_id").and_then(Value::as_str)?;
            let state = slot.get("state").and_then(Value::as_str)?;
            let port = slot.get("adb_port").and_then(Value::as_u64)?;
            Some(OwnedSlot {
                label: format!("{id} ({state})"),
                address: format!("127.0.0.1:{port}"),
            })
        })
        .collect())
}

struct PoolRunnerArgs<'a> {
    operation: &'a str,
    grant_stdin: bool,
    lease: Option<&'a LeaseInput>,
    mode: Option<&'a str>,
    target_ready: Option<usize>,
    slot_id: Option<&'a str>,
    consent: Option<&'a str>,
    template: Option<&'a PoolTemplateArgs>,
    min_ready: Option<usize>,
}

fn pool_args(pool: &ValidatedPool, request: PoolRunnerArgs<'_>) -> Vec<String> {
    let mut args = vec![
        "--state-dir".to_owned(),
        pool.state_dir.display().to_string(),
        "--size".to_owned(),
        pool.size.to_string(),
        "--profile".to_owned(),
        pool.profile.clone(),
        "--base-port".to_owned(),
        pool.base_port.to_string(),
    ];
    if let Some(binder_bootstrap) = &pool.binder_bootstrap {
        args.extend([
            "--binder-bootstrap".to_owned(),
            binder_bootstrap.display().to_string(),
        ]);
    }
    if let Some(package) = &pool.app_package {
        args.extend(["--app-package".to_owned(), package.clone()]);
    }
    if request.grant_stdin {
        args.push("--grant-stdin".to_owned());
    }
    args.push(request.operation.to_owned());
    if let Some(lease) = request.lease {
        args.extend([
            "--session-id".to_owned(),
            lease.session_id.clone(),
            "--owner-id".to_owned(),
            lease.owner_id.clone(),
            "--generation".to_owned(),
            lease.generation.to_string(),
        ]);
    }
    if let Some(mode) = request.mode {
        args.extend(["--mode".to_owned(), mode.to_owned()]);
    }
    if let Some(target_ready) = request.target_ready {
        args.extend(["--target-ready".to_owned(), target_ready.to_string()]);
    }
    if let Some(slot_id) = request.slot_id {
        args.extend(["--slot-id".to_owned(), slot_id.to_owned()]);
    }
    if let Some(consent) = request.consent {
        args.extend(["--consent".to_owned(), consent.to_owned()]);
    }
    if let Some(template) = request.template {
        for (flag, value) in [
            ("--source-sha", template.source_sha.as_deref()),
            ("--app-sha", template.app_sha.as_deref()),
            ("--agent-sha", template.agent_sha.as_deref()),
            ("--fixture-sha", template.fixture_sha.as_deref()),
        ] {
            if let Some(value) = value {
                args.extend([flag.to_owned(), value.to_owned()]);
            }
        }
    }
    if let Some(min_ready) = request.min_ready {
        args.extend(["--min-ready".to_owned(), min_ready.to_string()]);
    }
    args
}

fn run_python(
    _pool: &ValidatedPool,
    args: Vec<String>,
    nonce: Option<&str>,
    grant: Option<&Value>,
) -> Result<(std::process::ExitStatus, Vec<u8>)> {
    let sources = json!({
        "__init__": include_str!("../scripts/__init__.py"),
        "redroid_pool": include_str!("../scripts/redroid_pool.py"),
        "redroid": include_str!("../scripts/redroid.py"),
        "session_data": include_str!("../scripts/session_data.py"),
        "ci_emulator": include_str!("../scripts/ci_emulator.py"),
        "build_android_image": include_str!("../scripts/build_android_image.py"),
    });
    let bootstrap = r#"
import json, pathlib, sys, tempfile
sources = json.loads(sys.stdin.readline())
with tempfile.TemporaryDirectory(prefix="ashnazg-pool-") as directory:
    root = pathlib.Path(directory)
    scripts = root / "scripts"
    scripts.mkdir(mode=0o700)
    for name, content in sources.items():
        source = scripts / (name + ".py")
        source.write_text(content, encoding="utf-8")
        source.chmod(0o600)
    sys.path.insert(0, directory)
    from scripts.redroid_pool import main
    raise SystemExit(main(sys.argv[1:]))
"#;
    let mut command = Command::new("python3");
    command
        .args(["-I", "-B", "-c", bootstrap])
        .args(args)
        .env_clear()
        .env("PATH", "/usr/bin:/bin")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit());
    if let Some(nonce) = nonce {
        command.env("ASHNAZG_POOL_CHANNEL_NONCE", nonce);
    }
    if let Some(worker_id) = grant
        .and_then(|value| value.get("worker_id"))
        .and_then(Value::as_str)
    {
        command.env("ASHNAZG_POOL_WORKER_ID", worker_id);
    }
    let mut child = command
        .spawn()
        .context("cannot start embedded pool runner")?;
    let mut input = child
        .stdin
        .take()
        .context("pool child stdin was not piped")?;
    serde_json::to_writer(&mut input, &sources)?;
    input.write_all(b"\n")?;
    if let Some(grant) = grant {
        serde_json::to_writer(&mut input, grant)?;
        input.write_all(b"\n")?;
    }
    input.flush()?;
    drop(input);
    let output = child
        .wait_with_output()
        .context("cannot wait for embedded pool runner")?;
    Ok((output.status, output.stdout))
}

fn write_child_output(output: &[u8]) {
    let _ = std::io::stdout().write_all(output);
}

fn output_port(output: &[u8]) -> Option<u16> {
    let value: Value = serde_json::from_slice(output).ok()?;
    value.get("adb_port")?.as_u64()?.try_into().ok()
}

fn parse_child_output(output: &[u8]) -> Result<Value> {
    serde_json::from_slice(output).context("pool child returned invalid JSON")
}

fn require_backend_receipt(
    pool: &ValidatedPool,
    output: &[u8],
    lease: &LeaseInput,
    expected_state: Option<&str>,
    expected_slot_id: Option<&str>,
) -> Result<()> {
    let value = parse_child_output(output)?;
    let receipt = value
        .get("backend_receipt")
        .and_then(Value::as_object)
        .context("pool child omitted backend ownership receipt")?;
    ensure!(
        receipt.get("verified") == Some(&Value::Bool(true)),
        "pool backend ownership receipt was not verified"
    );
    ensure!(
        receipt.get("session_id").and_then(Value::as_str) == Some(lease.session_id.as_str())
            && receipt.get("owner_id").and_then(Value::as_str) == Some(lease.owner_id.as_str())
            && receipt.get("generation").and_then(Value::as_u64) == Some(lease.generation),
        "pool backend receipt lease identity does not match"
    );
    let slot_id = receipt
        .get("slot_id")
        .and_then(Value::as_str)
        .context("pool backend receipt omitted slot id")?;
    validate_slot_id(slot_id)?;
    if let Some(expected_slot_id) = expected_slot_id {
        ensure!(
            slot_id == expected_slot_id,
            "pool backend receipt slot does not match the requested slot"
        );
    }
    let expected_port = slot_port(pool, slot_id)?;
    ensure!(
        receipt.get("adb_port").and_then(Value::as_u64) == Some(u64::from(expected_port)),
        "pool backend receipt returned an isolated port outside the configured slot"
    );
    if let Some(port) = value.get("adb_port").and_then(Value::as_u64) {
        ensure!(
            port == u64::from(expected_port),
            "pool child returned an ADB port outside the configured slot"
        );
    }
    ensure!(
        receipt
            .get("run_id")
            .and_then(Value::as_str)
            .is_some_and(|value| !value.is_empty()),
        "pool backend receipt omitted run id"
    );
    ensure!(
        receipt
            .get("container_name")
            .and_then(Value::as_str)
            .is_some_and(|value| !value.is_empty()),
        "pool backend receipt omitted container name"
    );
    if let Some(expected_state) = expected_state {
        ensure!(
            value.get("state").and_then(Value::as_str) == Some(expected_state),
            "pool child returned an unexpected slot state"
        );
    }
    Ok(())
}

fn require_replenish_receipts(
    pool: &ValidatedPool,
    output: &[u8],
    lease: &LeaseInput,
) -> Result<()> {
    let value = parse_child_output(output)?;
    let slots = value
        .as_array()
        .context("pool replenish returned a non-array result")?;
    let mut seen_slots = HashSet::new();
    for slot in slots {
        ensure!(
            slot.get("state").and_then(Value::as_str) == Some("ready"),
            "pool replenish returned a non-ready slot"
        );
        let receipt = slot
            .get("backend_receipt")
            .and_then(Value::as_object)
            .context("pool replenish omitted a backend ownership receipt")?;
        ensure!(
            receipt.get("verified") == Some(&Value::Bool(true)),
            "pool replenish backend ownership receipt was not verified"
        );
        ensure!(
            receipt.get("session_id").and_then(Value::as_str) == Some(lease.session_id.as_str())
                && receipt.get("owner_id").and_then(Value::as_str) == Some(lease.owner_id.as_str())
                && receipt.get("generation").and_then(Value::as_u64) == Some(lease.generation),
            "pool replenish receipt lease identity does not match"
        );
        let slot_id = receipt
            .get("slot_id")
            .and_then(Value::as_str)
            .context("pool replenish receipt omitted slot id")?;
        validate_slot_id(slot_id)?;
        ensure!(
            seen_slots.insert(slot_id.to_owned()),
            "pool replenish returned a duplicate slot receipt"
        );
        let expected_port = slot_port(pool, slot_id)?;
        ensure!(
            receipt.get("adb_port").and_then(Value::as_u64) == Some(u64::from(expected_port)),
            "pool replenish receipt returned an isolated port outside the configured slot"
        );
        ensure!(
            slot.get("adb_port").and_then(Value::as_u64) == Some(u64::from(expected_port)),
            "pool replenish returned an ADB port outside the configured slot"
        );
        ensure!(
            slot.get("slot_id").and_then(Value::as_str) == Some(slot_id),
            "pool replenish slot identity does not match its receipt"
        );
        ensure!(
            receipt
                .get("run_id")
                .and_then(Value::as_str)
                .is_some_and(|value| !value.is_empty())
                && receipt
                    .get("container_name")
                    .and_then(Value::as_str)
                    .is_some_and(|value| !value.is_empty()),
            "pool replenish receipt omitted backend identity"
        );
    }
    Ok(())
}

fn require_template_result(
    pool: &ValidatedPool,
    output: &[u8],
    request: &PoolTemplateArgs,
) -> Result<()> {
    let value = parse_child_output(output)?;
    ensure!(
        value.get("state").and_then(Value::as_str) == Some("stopped-clean"),
        "pool template did not publish stopped-clean state"
    );
    ensure!(
        value.get("profile").and_then(Value::as_str) == Some(pool.profile.as_str()),
        "pool template profile does not match the requested profile"
    );
    let expected_image = value
        .get("image_digest")
        .and_then(Value::as_str)
        .context("pool template omitted image digest")?;
    ensure!(
        expected_image
            .strip_prefix("sha256:")
            .is_some_and(|digest| {
                digest.len() == 64 && digest.bytes().all(|byte| byte.is_ascii_hexdigit())
            }),
        "pool template image digest is invalid"
    );
    let data_root = value
        .get("data_root")
        .and_then(Value::as_str)
        .context("pool template omitted data root")?;
    ensure!(
        Path::new(data_root).is_absolute(),
        "pool template data root must be absolute"
    );
    let expected_data_root = pool
        .state_dir
        .join("template/data")
        .canonicalize()
        .context("pool template data root is unavailable")?;
    let actual_data_root = Path::new(data_root)
        .canonicalize()
        .context("pool template data root is unavailable")?;
    ensure!(
        actual_data_root == expected_data_root,
        "pool template data root is outside the requested state root"
    );
    let digest = value
        .get("data_digest")
        .and_then(Value::as_str)
        .context("pool template omitted data digest")?;
    ensure!(
        digest.len() == 64 && digest.bytes().all(|byte| byte.is_ascii_hexdigit()),
        "pool template data digest is invalid"
    );
    for (field, output_field, expected) in [
        ("source-sha", "source_sha", request.source_sha.as_ref()),
        ("app-sha", "app_sha256", request.app_sha.as_ref()),
        ("agent-sha", "agent_sha256", request.agent_sha.as_ref()),
        (
            "fixture-sha",
            "fixture_sha256",
            request.fixture_sha.as_ref(),
        ),
    ] {
        if let Some(expected) = expected {
            ensure!(
                value.get(output_field).and_then(Value::as_str) == Some(expected.as_str()),
                "pool template {field} identity does not match the request"
            );
        }
    }
    ensure!(
        value.get("file_count").and_then(Value::as_u64).is_some()
            && value.get("bytes").and_then(Value::as_u64).is_some(),
        "pool template omitted measured file or byte accounting"
    );
    if let Some(cache_key) = value.get("cache_key") {
        ensure!(
            cache_key.as_str().is_some_and(|key| {
                key.len() == 64 && key.bytes().all(|byte| byte.is_ascii_hexdigit())
            }),
            "pool template cache key is invalid"
        );
    }
    Ok(())
}

fn require_shrink_result(pool: &ValidatedPool, output: &[u8]) -> Result<()> {
    let value = parse_child_output(output)?;
    ensure!(
        matches!(
            value.get("status").and_then(Value::as_str),
            Some("pressure" | "normal" | "pressure_unknown")
        ),
        "pool shrink returned an invalid pressure status"
    );
    let evicted = value
        .get("evicted")
        .and_then(Value::as_array)
        .context("pool shrink omitted evicted slots")?;
    let mut seen = HashSet::new();
    for slot in evicted {
        let slot_id = slot
            .as_str()
            .context("pool shrink returned a non-string slot id")?;
        validate_slot_id(slot_id)?;
        ensure!(
            seen.insert(slot_id.to_owned()),
            "pool shrink returned a duplicate slot id"
        );
        let _ = slot_port(pool, slot_id)?;
    }
    ensure!(
        value.get("status").and_then(Value::as_str) != Some("pressure_unknown")
            || evicted.is_empty(),
        "unknown pressure must not evict a slot"
    );
    Ok(())
}

fn slot_port(pool: &ValidatedPool, slot_id: &str) -> Result<u16> {
    validate_slot_id(slot_id)?;
    let index: usize = slot_id[5..]
        .parse()
        .context("pool slot id has an invalid numeric index")?;
    ensure!(
        index < pool.size,
        "pool receipt references a slot outside this pool"
    );
    pool.base_port
        .checked_add(index as u16)
        .context("pool slot port range overflowed")
}

fn require_cleanup_receipt(output: &[u8]) -> Result<()> {
    let value = parse_child_output(output)?;
    let cleanup = value
        .get("cleanup")
        .and_then(Value::as_object)
        .context("pool release omitted cleanup receipt")?;
    for field in ["verified", "owned", "container_removed", "data_retired"] {
        ensure!(
            cleanup.get(field) == Some(&Value::Bool(true)),
            "pool release cleanup receipt did not verify {field}"
        );
    }
    ensure!(
        cleanup.get("consent").and_then(Value::as_str) == Some(RELEASE_CONSENT),
        "pool release cleanup receipt omitted verified cleanup consent"
    );
    Ok(())
}

fn require_recovery_receipt(output: &[u8], expected_slot_id: &str) -> Result<()> {
    let value = parse_child_output(output)?;
    let recovery = value
        .get("recovery")
        .and_then(Value::as_object)
        .context("pool recovery omitted recovery receipt")?;
    ensure!(
        recovery.get("verified") == Some(&Value::Bool(true)),
        "pool recovery receipt was not verified"
    );
    ensure!(
        recovery.get("consent").and_then(Value::as_str) == Some(RECOVERY_CONSENT),
        "pool recovery receipt omitted operator consent"
    );
    ensure!(
        recovery.get("slot_id").and_then(Value::as_str) == Some(expected_slot_id),
        "pool recovery receipt slot does not match the requested slot"
    );
    Ok(())
}

fn now_unix_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis()
        .try_into()
        .unwrap_or(u64::MAX)
}

fn worker_id(lease: &LeaseInput) -> String {
    let mut digest = Sha256::new();
    digest.update(b"ashnazg-pool-worker-v1\0");
    digest.update(lease.session_id.as_bytes());
    digest.update(b"\0");
    digest.update(lease.owner_id.as_bytes());
    digest.update(b"\0");
    digest.update(lease.generation.to_le_bytes());
    digest
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

fn build_grant(
    lease: &LeaseInput,
    operation: AuthorizedOperation,
    mode: Option<&str>,
    worker_id: &str,
    expires_at_unix_ms: u64,
) -> Value {
    let nonce = channel_nonce(lease, operation, worker_id, expires_at_unix_ms);
    let mut grant = json!({
        "schema": GRANT_SCHEMA,
        "authority": PRIVATE_CHANNEL_AUTHORITY,
        "channel": PRIVATE_CHANNEL_SCHEMA,
        "nonce": nonce,
        "operation": operation.cli_name(),
        "backend": "redroid",
        "session_id": lease.session_id,
        "owner_id": lease.owner_id,
        "generation": lease.generation,
        "worker_id": worker_id,
        "consent": operation.consent(),
        "expires_at_unix_ms": expires_at_unix_ms,
        "expires_at": expires_at_unix_ms.saturating_add(999) / 1000,
    });
    if let Some(mode) = mode {
        grant["mode"] = json!(mode);
    }
    grant
}

fn validate_worker_grant(
    grant: &Value,
    lease: &LeaseInput,
    operation: AuthorizedOperation,
    mode: Option<&str>,
    expected_worker_id: &str,
    now_ms: u64,
) -> Result<()> {
    ensure!(
        grant.get("schema").and_then(Value::as_u64) == Some(GRANT_SCHEMA),
        "pool grant schema is invalid"
    );
    ensure!(
        grant.get("authority").and_then(Value::as_str) == Some(PRIVATE_CHANNEL_AUTHORITY)
            && grant.get("channel").and_then(Value::as_str) == Some(PRIVATE_CHANNEL_SCHEMA),
        "pool grant channel is invalid"
    );
    ensure!(
        grant.get("operation").and_then(Value::as_str) == Some(operation.cli_name())
            && grant.get("backend").and_then(Value::as_str) == Some("redroid"),
        "pool grant operation or backend is invalid"
    );
    ensure!(
        grant.get("session_id").and_then(Value::as_str) == Some(lease.session_id.as_str())
            && grant.get("owner_id").and_then(Value::as_str) == Some(lease.owner_id.as_str())
            && grant.get("generation").and_then(Value::as_u64) == Some(lease.generation),
        "pool grant lease binding does not match"
    );
    ensure!(
        grant.get("worker_id").and_then(Value::as_str) == Some(expected_worker_id),
        "pool grant worker binding does not match"
    );
    ensure!(
        grant.get("consent").and_then(Value::as_str) == Some(operation.consent()),
        "pool grant consent does not match"
    );
    let expires_at_unix_ms = grant
        .get("expires_at_unix_ms")
        .and_then(Value::as_u64)
        .context("pool grant expiry is missing")?;
    ensure!(expires_at_unix_ms > now_ms, "pool grant has expired");
    ensure!(
        grant
            .get("expires_at")
            .and_then(Value::as_u64)
            .is_some_and(|seconds| seconds.saturating_mul(1000) > now_ms),
        "pool grant compatibility expiry has expired"
    );
    let nonce = grant
        .get("nonce")
        .and_then(Value::as_str)
        .context("pool grant nonce is missing")?;
    ensure!(
        nonce.len() == 64 && nonce.bytes().all(|byte| byte.is_ascii_hexdigit()),
        "pool grant nonce is invalid"
    );
    if let Some(mode) = mode {
        ensure!(
            grant.get("mode").and_then(Value::as_str) == Some(mode),
            "pool grant mode does not match"
        );
    } else {
        ensure!(
            grant.get("mode").is_none(),
            "pool grant unexpectedly contains a mode"
        );
    }
    Ok(())
}

fn channel_nonce(
    lease: &LeaseInput,
    operation: AuthorizedOperation,
    worker_id: &str,
    expires_at_unix_ms: u64,
) -> String {
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let mut digest = Sha256::new();
    digest.update(b"ashnazg-pool-private-channel-v1");
    digest.update(lease.session_id.as_bytes());
    digest.update(lease.owner_id.as_bytes());
    digest.update(lease.generation.to_le_bytes());
    digest.update(operation.cli_name().as_bytes());
    digest.update(operation.consent().as_bytes());
    digest.update(worker_id.as_bytes());
    digest.update(expires_at_unix_ms.to_le_bytes());
    digest.update(std::process::id().to_le_bytes());
    digest.update(now.to_le_bytes());
    digest
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use clap::Parser;

    #[derive(Debug, Parser)]
    struct Opts {
        #[command(flatten)]
        args: PoolArgs,
    }

    #[test]
    fn parser_keeps_mutation_bootstrap_and_status_read_only() {
        assert!(Opts::try_parse_from(["pool", "--state-dir", "/tmp/pool", "status"]).is_ok());
        assert!(
            Opts::try_parse_from([
                "pool",
                "--state-dir",
                "/tmp/pool",
                "acquire",
                "--session-id",
                "0123456789abcdef0123456789abcdef",
                "--owner-id",
                "agent-a",
                "--generation",
                "1",
                "--proof-file",
                "/tmp/proof",
                "--mode",
                "fresh"
            ])
            .is_ok()
        );
        assert!(
            Opts::try_parse_from([
                "pool",
                "--state-dir",
                "/tmp/pool",
                "--binder-bootstrap",
                "/bin/true",
                "status"
            ])
            .is_ok()
        );
        assert!(
            Opts::try_parse_from([
                "pool",
                "--state-dir",
                "/tmp/pool",
                "--binder-bootstrap",
                "/bin/true",
                "acquire",
                "--session-id",
                "0123456789abcdef0123456789abcdef",
                "--owner-id",
                "agent-a",
                "--generation",
                "1",
                "--proof-file",
                "/tmp/proof",
                "--mode",
                "fresh"
            ])
            .is_ok()
        );
        assert!(
            Opts::try_parse_from([
                "pool",
                "--state-dir",
                "/tmp/pool",
                "--binder-bootstrap",
                "/bin/true",
                "recover",
                "--session-id",
                "0123456789abcdef0123456789abcdef",
                "--owner-id",
                "agent-a",
                "--generation",
                "1",
                "--lease-proof",
                "/tmp/proof",
                "--slot-id",
                "slot-00",
                "--consent",
                "operator_recovery"
            ])
            .is_ok()
        );
    }

    #[test]
    fn pool_owner_must_be_accepted_by_the_worker() {
        let mut lease = PoolLeaseArgs {
            session_id: "0123456789abcdef0123456789abcdef".to_owned(),
            owner_id: "agent..a".to_owned(),
            generation: 4,
            proof_file: PathBuf::from("/tmp/proof"),
        };
        assert!(validate_lease_args(&lease).is_err());
        lease.owner_id = "agent.a".to_owned();
        assert!(validate_lease_args(&lease).is_ok());
    }

    #[test]
    fn nonce_is_a_fixed_width_private_channel_value() {
        let lease = LeaseInput {
            session_id: "0123456789abcdef0123456789abcdef".to_owned(),
            owner_id: "agent-a".to_owned(),
            generation: 4,
            proof_file: PathBuf::from("/tmp/proof"),
        };
        let worker = worker_id(&lease);
        let value = channel_nonce(&lease, AuthorizedOperation::Acquire, &worker, 2_000_000);
        assert_eq!(value.len(), 64);
        assert!(value.bytes().all(|byte| byte.is_ascii_hexdigit()));
    }

    #[test]
    fn grant_is_expiring_and_bound_to_worker_identity() {
        let lease = LeaseInput {
            session_id: "0123456789abcdef0123456789abcdef".to_owned(),
            owner_id: "agent-a".to_owned(),
            generation: 4,
            proof_file: PathBuf::from("/tmp/proof"),
        };
        let worker = worker_id(&lease);
        let grant = build_grant(
            &lease,
            AuthorizedOperation::Acquire,
            Some("fresh"),
            &worker,
            2_000_000,
        );
        assert!(
            validate_worker_grant(
                &grant,
                &lease,
                AuthorizedOperation::Acquire,
                Some("fresh"),
                &worker,
                1_999_999,
            )
            .is_ok()
        );
        assert!(
            validate_worker_grant(
                &grant,
                &lease,
                AuthorizedOperation::Acquire,
                Some("fresh"),
                &worker,
                2_000_000,
            )
            .is_err()
        );
        assert!(
            validate_worker_grant(
                &grant,
                &lease,
                AuthorizedOperation::Acquire,
                Some("reset"),
                &worker,
                1_999_999,
            )
            .is_err()
        );
    }

    #[test]
    fn status_reads_without_mutating_pool_state() {
        let root = tempfile::tempdir().unwrap();
        let state = json!({
            "schema": 1,
            "size": 1,
            "profile": "android15-64only",
            "slots": [{"slot_id": "slot-00", "state": "ready", "adb_port": 5555}]
        });
        let path = root.path().join("pool.json");
        fs::write(&path, serde_json::to_vec(&state).unwrap()).unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(root.path(), fs::Permissions::from_mode(0o700)).unwrap();
            fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
        }
        let before = fs::read(&path).unwrap();
        let pool = ValidatedPool {
            state_dir: root.path().to_owned(),
            profile: "android15-64only".to_owned(),
            size: 1,
            base_port: DEFAULT_BASE_PORT,
            binder_bootstrap: None,
            app_package: None,
        };
        let output = run_status(&pool).unwrap();
        let after = fs::read(&path).unwrap();
        assert_eq!(before, after);
        let value: Value = serde_json::from_slice(&output).unwrap();
        assert_eq!(value["active"].as_u64(), Some(1));
        assert_eq!(value["ready"].as_u64(), Some(1));
        assert_eq!(value["slots"][0]["state"], "ready");
    }

    #[test]
    fn embedded_worker_accepts_a_bound_grant_and_roundtrips_idle_state() {
        let root = tempfile::tempdir_in(
            // The worker rejects aliases such as macOS's /var.
            fs::canonicalize(std::env::temp_dir()).unwrap(),
        )
        .unwrap();
        let pool = ValidatedPool {
            state_dir: root.path().join("pool"),
            profile: "android15-64only".to_owned(),
            size: 1,
            base_port: DEFAULT_BASE_PORT,
            binder_bootstrap: None,
            app_package: None,
        };
        let lease = LeaseInput {
            session_id: "0123456789abcdef0123456789abcdef".to_owned(),
            owner_id: "owner-a".to_owned(),
            generation: 1,
            proof_file: root.path().join("unused"),
        };
        // A target of zero exercises the actual command line, pipe and state
        // exchange without asking the supervisor to acquire a guest.
        let op = AuthorizedOperation::Replenish;
        let args = pool_args(
            &pool,
            PoolRunnerArgs {
                operation: op.cli_name(),
                grant_stdin: true,
                lease: Some(&lease),
                mode: None,
                target_ready: Some(0),
                slot_id: None,
                consent: None,
                template: None,
                min_ready: None,
            },
        );
        let grant = build_grant(
            &lease,
            op,
            None,
            &worker_id(&lease),
            now_unix_ms() + GRANT_TTL.as_millis() as u64,
        );
        let (status, output) =
            run_python(&pool, args, grant["nonce"].as_str(), Some(&grant)).unwrap();
        let state: Value = serde_json::from_slice(&run_status(&pool).unwrap()).unwrap();
        assert_eq!(state["ready"], json!(0));
        assert_eq!(state["slots"][0]["state"], "free");
        if cfg!(target_os = "linux") {
            assert!(status.success(), "{status}");
            assert_eq!(serde_json::from_slice::<Value>(&output).unwrap(), json!([]));
        } else {
            // The pool is a Linux lane. Without /proc the worker cannot prove
            // which process owns a refill, so it must refuse to start one.
            assert!(!status.success());
            assert!(output.is_empty());
            assert!(state["replenisher"].is_null(), "{state}");
        }
    }

    #[test]
    fn maintenance_commands_forward_only_python_supported_arguments() {
        let pool = ValidatedPool {
            state_dir: PathBuf::from("/tmp/pool"),
            profile: "android15-64only".to_owned(),
            size: 2,
            base_port: DEFAULT_BASE_PORT,
            binder_bootstrap: None,
            app_package: None,
        };
        let lease = PoolLeaseArgs {
            session_id: "0123456789abcdef0123456789abcdef".to_owned(),
            owner_id: "agent-a".to_owned(),
            generation: 1,
            proof_file: PathBuf::from("/tmp/proof"),
        };
        let template = PoolTemplateArgs {
            lease,
            source_sha: Some("a".repeat(40)),
            app_sha: Some("b".repeat(64)),
            agent_sha: None,
            fixture_sha: None,
        };
        let template_args = pool_args(
            &pool,
            PoolRunnerArgs {
                operation: "template",
                grant_stdin: true,
                lease: None,
                mode: None,
                target_ready: None,
                slot_id: None,
                consent: None,
                template: Some(&template),
                min_ready: None,
            },
        );
        assert!(
            template_args
                .windows(2)
                .any(|pair| pair == ["--source-sha".to_owned(), "a".repeat(40)])
        );
        assert!(
            template_args
                .windows(2)
                .any(|pair| pair == ["--app-sha".to_owned(), "b".repeat(64)])
        );
        assert!(!template_args.iter().any(|arg| arg == "--session-id"));

        let shrink_args = pool_args(
            &pool,
            PoolRunnerArgs {
                operation: "shrink",
                grant_stdin: true,
                lease: None,
                mode: None,
                target_ready: None,
                slot_id: None,
                consent: None,
                template: None,
                min_ready: Some(1),
            },
        );
        assert!(
            shrink_args
                .windows(2)
                .any(|pair| pair == ["--min-ready".to_owned(), "1".to_owned()])
        );
    }

    #[test]
    fn backend_receipt_rejects_cross_slot_port() {
        let pool = ValidatedPool {
            state_dir: PathBuf::from("/tmp/pool"),
            profile: "android15-64only".to_owned(),
            size: 2,
            base_port: DEFAULT_BASE_PORT,
            binder_bootstrap: None,
            app_package: None,
        };
        let output = serde_json::to_vec(&json!({
            "state": "ready",
            "adb_port": 5556,
            "backend_receipt": {
                "verified": true,
                "slot_id": "slot-00",
                "adb_port": 5556,
                "run_id": "run",
                "container_name": "container"
            }
        }))
        .unwrap();
        let lease = LeaseInput {
            session_id: "0123456789abcdef0123456789abcdef".to_owned(),
            owner_id: "agent-a".to_owned(),
            generation: 1,
            proof_file: PathBuf::from("/tmp/proof"),
        };
        assert!(require_backend_receipt(&pool, &output, &lease, Some("ready"), None).is_err());
    }
}
