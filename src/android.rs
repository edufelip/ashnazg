//! Bounded Android dispatch and capability discovery. Host processes are never
//! selected by automatic routing. A device transport cannot execute a host APK.
use crate::{
    GuestClient, GuestError, HostConfig, host,
    session::{LeaseAuthority, LeaseFence, Operation},
};
use anyhow::{Result, bail, ensure};
use serde::Serialize;
use serde_json::{Value, json};
use std::{
    collections::BTreeSet,
    future::Future,
    path::Path,
    pin::Pin,
    time::{Duration, Instant},
};
use thiserror::Error;

pub mod backend;
pub mod google;
pub(crate) mod scoped;

pub const EXTERNAL_OPS: &[&str] = &["ui.tree", "ui.tap", "ui.text", "ui.screenshot"];

/// The capability schema is deliberately versioned separately from the
/// backend version.  A backend upgrade must not silently inherit an older
/// capability claim.
pub const CAPABILITY_SCHEMA_VERSION: u32 = 1;

const LEGACY_ADB_VERSION: &str = "adb-legacy-v1";

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ActionKind {
    Probe,
    Start,
    Install,
    Snapshot,
    Act,
    Screenshot,
    Logs,
    Stop,
}

impl ActionKind {
    pub fn capability(self) -> &'static str {
        match self {
            Self::Probe | Self::Start | Self::Stop => "lifecycle",
            Self::Install => "install",
            Self::Snapshot => "ui_snapshot",
            Self::Act => "ui_act",
            Self::Screenshot => "screenshot",
            Self::Logs => "logs",
        }
    }
}

/// Typed capabilities used by the gated router.  `EXTERNAL_OPS` remains the
/// legacy wire-facing list for old CLI receipts; this matrix is the source of
/// truth for new routes.
#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
pub struct BackendCapabilities {
    pub lifecycle: bool,
    pub install: bool,
    pub ui_snapshot: bool,
    pub ui_act: bool,
    pub screenshot: bool,
    pub logs: bool,
    pub max_apk_bytes: u64,
}

impl BackendCapabilities {
    pub const fn external_legacy() -> Self {
        Self {
            lifecycle: true,
            install: true,
            ui_snapshot: true,
            ui_act: true,
            screenshot: true,
            logs: true,
            max_apk_bytes: 128 * 1024 * 1024,
        }
    }

    pub const fn none() -> Self {
        Self {
            lifecycle: false,
            install: false,
            ui_snapshot: false,
            ui_act: false,
            screenshot: false,
            logs: false,
            max_apk_bytes: 0,
        }
    }

    pub fn supports(&self, action: ActionKind) -> bool {
        match action {
            ActionKind::Probe | ActionKind::Start | ActionKind::Stop => self.lifecycle,
            ActionKind::Install => self.install,
            ActionKind::Snapshot => self.ui_snapshot,
            ActionKind::Act => self.ui_act,
            ActionKind::Screenshot => self.screenshot,
            ActionKind::Logs => self.logs,
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum BackendTrust {
    Qualified,
    Legacy,
    Experimental,
    Unavailable,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum BackendMode {
    ExternalGuest,
    HostApp,
    Experimental,
}

#[derive(Debug, Clone, Copy, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Scope {
    Device,
    HostApp,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
pub struct BackendDescriptor {
    pub backend_id: &'static str,
    pub scope: Scope,
    pub capabilities: &'static [&'static str],
    pub backend_version: Option<String>,
    pub build_source_sha: Option<&'static str>,
    pub qualified: bool,
    pub reason: Option<&'static str>,
    /// A descriptor can only be promoted on the host it was observed on.
    /// `None` means that this legacy descriptor has not been host-qualified.
    pub host_id: Option<String>,
    pub mode: Option<String>,
    pub backend_mode: BackendMode,
    pub capability_schema_version: u32,
    pub typed_capabilities: BackendCapabilities,
    pub trust: BackendTrust,
}

pub fn descriptor(id: &str) -> Result<BackendDescriptor> {
    let (id, scope, capabilities, reason) = match id {
        "auto" | "adb" => ("adb", Scope::Device, EXTERNAL_OPS, None),
        "android-vm" => (
            "android-vm",
            Scope::Device,
            EXTERNAL_OPS,
            Some("native_backend_requires_separate_entrypoint"),
        ),
        "redroid" => (
            "redroid",
            Scope::Device,
            EXTERNAL_OPS,
            Some("requires_pool_qualification"),
        ),
        "avd" => (
            "avd",
            Scope::Device,
            EXTERNAL_OPS,
            Some("requires_emulator_qualification"),
        ),
        "google-apksim" => (
            "google-apksim",
            Scope::HostApp,
            &[][..],
            Some("host_engine_unqualified"),
        ),
        "aglose-apksim" => (
            "aglose-apksim",
            Scope::HostApp,
            &[][..],
            Some("experiment_only"),
        ),
        _ => bail!("unsupported_backend"),
    };
    let (backend_version, qualified, typed_capabilities, trust, mode, backend_mode) = match id {
        // The old ADB path keeps its old operation names and 128 MiB limit,
        // but is intentionally only a legacy descriptor until a host probe
        // supplies a concrete host/build identity.
        "adb" => (
            Some(LEGACY_ADB_VERSION.to_owned()),
            false,
            BackendCapabilities::external_legacy(),
            BackendTrust::Legacy,
            Some("external_guest".to_owned()),
            BackendMode::ExternalGuest,
        ),
        _ if scope == Scope::Device => (
            Some("unknown".to_owned()),
            false,
            BackendCapabilities::none(),
            BackendTrust::Unavailable,
            Some("external_guest".to_owned()),
            BackendMode::ExternalGuest,
        ),
        _ => (
            Some("unknown".to_owned()),
            false,
            BackendCapabilities::none(),
            BackendTrust::Experimental,
            Some("host_app".to_owned()),
            BackendMode::Experimental,
        ),
    };
    Ok(BackendDescriptor {
        backend_id: id,
        scope,
        capabilities,
        backend_version,
        build_source_sha: crate::build_identity::runtime_source_sha(),
        qualified,
        reason,
        host_id: None,
        mode,
        backend_mode,
        capability_schema_version: CAPABILITY_SCHEMA_VERSION,
        typed_capabilities,
        trust,
    })
}

impl BackendDescriptor {
    /// Build a descriptor from a local, completed qualification.  The
    /// constructor is explicit so an offline plan cannot manufacture trust.
    pub fn qualified_for_host(
        backend_id: &'static str,
        scope: Scope,
        host_id: impl Into<String>,
        build_source_sha: &'static str,
        backend_version: impl Into<String>,
        mode: impl Into<String>,
        typed_capabilities: BackendCapabilities,
    ) -> Self {
        let backend_mode = match scope {
            Scope::Device => BackendMode::ExternalGuest,
            Scope::HostApp => BackendMode::HostApp,
        };
        Self {
            backend_id,
            scope,
            capabilities: EXTERNAL_OPS,
            backend_version: Some(backend_version.into()),
            build_source_sha: Some(build_source_sha),
            qualified: true,
            reason: None,
            host_id: Some(host_id.into()),
            mode: Some(mode.into()),
            backend_mode,
            capability_schema_version: CAPABILITY_SCHEMA_VERSION,
            typed_capabilities,
            trust: BackendTrust::Qualified,
        }
    }

    pub fn backend_id(&self) -> &str {
        self.backend_id
    }

    pub fn supports(&self, action: ActionKind) -> bool {
        self.typed_capabilities.supports(action)
    }

    pub fn require_host(&self, host_id: &str) -> Result<(), RouteError> {
        if self.host_id.as_deref() == Some(host_id) {
            Ok(())
        } else {
            Err(RouteError::HostMismatch)
        }
    }

    pub fn require_build(&self, build_source_sha: &str) -> Result<(), RouteError> {
        if self.build_source_sha == Some(build_source_sha) {
            Ok(())
        } else {
            Err(RouteError::BuildMismatch)
        }
    }

    pub fn require_version(&self, backend_version: &str) -> Result<(), RouteError> {
        if self.backend_version.as_deref() == Some(backend_version) {
            Ok(())
        } else {
            Err(RouteError::VersionMismatch)
        }
    }

    pub fn require_mode(&self, mode: &str) -> Result<(), RouteError> {
        if self.mode.as_deref() == Some(mode) {
            Ok(())
        } else {
            Err(RouteError::ModeMismatch)
        }
    }

    pub fn require_capability(&self, action: ActionKind) -> Result<(), RouteError> {
        if self.supports(action) {
            Ok(())
        } else {
            Err(RouteError::CapabilityUnavailable {
                capability: action.capability(),
            })
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Attestation {
    backend_id: String,
    owner_id: String,
    session_id: String,
    host_id: Option<String>,
    local: bool,
}

impl Attestation {
    /// Construct the minimum local attestation used by offline/fake tests.
    /// Production callers should use `local_on_host`, which binds the proof to
    /// the host identity returned by the session authority.
    pub fn local(backend_id: &str, owner_id: &str, session_id: &str) -> Self {
        Self {
            backend_id: backend_id.to_owned(),
            owner_id: owner_id.to_owned(),
            session_id: session_id.to_owned(),
            host_id: None,
            local: true,
        }
    }

    pub fn local_on_host(
        backend_id: &str,
        owner_id: &str,
        session_id: &str,
        host_id: &str,
    ) -> Self {
        let mut attestation = Self::local(backend_id, owner_id, session_id);
        attestation.host_id = Some(host_id.to_owned());
        attestation
    }

    pub fn remote(backend_id: &str, owner_id: &str, session_id: &str) -> Self {
        let mut attestation = Self::local(backend_id, owner_id, session_id);
        attestation.local = false;
        attestation
    }
}

#[derive(Debug, Error, Clone, Copy, Eq, PartialEq)]
pub enum GateError {
    #[error("execution gate expired")]
    Expired,
    #[error("execution gate scope mismatch")]
    ScopeMismatch,
    #[error("execution gate is not local")]
    NotLocal,
    #[error("execution gate has no host binding")]
    HostUnbound,
}

/// A short-lived execution proof.  An offline plan digest is intentionally
/// not accepted as a replacement for this attestation.
#[derive(Clone, Debug)]
pub struct ExecutionGate {
    attestation: Attestation,
    package: String,
    backend_id: String,
    actions: BTreeSet<ActionKind>,
    expires_at: Instant,
    plan_digest: Option<String>,
}

impl ExecutionGate {
    pub fn attested(
        attestation: Attestation,
        package: &str,
        backend_id: &str,
        action: ActionKind,
    ) -> Self {
        Self::with_actions(
            attestation,
            package,
            backend_id,
            [action],
            Duration::from_secs(300),
            None,
        )
    }

    pub fn with_actions<I>(
        attestation: Attestation,
        package: &str,
        backend_id: &str,
        actions: I,
        ttl: Duration,
        plan_digest: Option<String>,
    ) -> Self
    where
        I: IntoIterator<Item = ActionKind>,
    {
        Self {
            attestation,
            package: package.to_owned(),
            backend_id: backend_id.to_owned(),
            actions: actions.into_iter().collect(),
            expires_at: Instant::now() + ttl,
            plan_digest,
        }
    }

    pub fn expired(attestation: Attestation, package: &str, backend_id: &str) -> Self {
        let mut gate = Self::attested(attestation, package, backend_id, ActionKind::Snapshot);
        gate.expires_at = Instant::now() - Duration::from_secs(1);
        gate
    }

    pub fn with_plan_digest(mut self, plan_digest: impl Into<String>) -> Self {
        self.plan_digest = Some(plan_digest.into());
        self
    }

    pub fn plan_digest(&self) -> Option<&str> {
        self.plan_digest.as_deref()
    }

    pub fn authorize(
        &self,
        action: ActionKind,
        package: &str,
        backend_id: &str,
    ) -> Result<(), GateError> {
        if self.expires_at <= Instant::now() {
            return Err(GateError::Expired);
        }
        if !self.attestation.local {
            return Err(GateError::NotLocal);
        }
        if self.package != package
            || self.backend_id != backend_id
            || self.attestation.backend_id != backend_id
            || !self.actions.contains(&action)
            || self.attestation.owner_id.is_empty()
            || self.attestation.session_id.is_empty()
        {
            return Err(GateError::ScopeMismatch);
        }
        Ok(())
    }

    pub fn authorize_host(&self, host_id: &str) -> Result<(), GateError> {
        match self.attestation.host_id.as_deref() {
            Some(bound) if bound == host_id => Ok(()),
            Some(_) => Err(GateError::ScopeMismatch),
            // `Attestation::local` is retained for compatibility with the
            // legacy fake/session tests.  The registry still requires the
            // descriptor itself to carry a concrete host identity.
            None => Ok(()),
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct RouteRequest {
    pub package: String,
    pub backend_id: String,
    pub host_id: String,
    pub build_source_sha: String,
    pub backend_version: String,
    pub mode: String,
    pub action: ActionKind,
}

impl RouteRequest {
    pub fn new(
        package: impl Into<String>,
        backend_id: impl Into<String>,
        host_id: impl Into<String>,
        build_source_sha: impl Into<String>,
        backend_version: impl Into<String>,
        mode: impl Into<String>,
        action: ActionKind,
    ) -> Self {
        Self {
            package: package.into(),
            backend_id: backend_id.into(),
            host_id: host_id.into(),
            build_source_sha: build_source_sha.into(),
            backend_version: backend_version.into(),
            mode: mode.into(),
            action,
        }
    }
}

#[derive(Debug, Error, Clone, Eq, PartialEq)]
pub enum RouteError {
    #[error("unknown backend")]
    UnknownBackend,
    #[error("execution gate: {0}")]
    Gate(#[from] GateError),
    #[error("backend is not host-qualified")]
    HostMismatch,
    #[error("backend build mismatch")]
    BuildMismatch,
    #[error("backend version mismatch")]
    VersionMismatch,
    #[error("backend mode mismatch")]
    ModeMismatch,
    #[error("backend capability unavailable: {capability}")]
    CapabilityUnavailable { capability: &'static str },
    #[error("backend is experimental and cannot be selected automatically")]
    ExperimentalBackend,
    #[error("backend is not promoted")]
    NotPromoted,
}

#[derive(Clone, Debug, Default)]
pub struct Registry {
    descriptors: Vec<BackendDescriptor>,
}

impl<const N: usize> From<[BackendDescriptor; N]> for Registry {
    fn from(descriptors: [BackendDescriptor; N]) -> Self {
        Self {
            descriptors: descriptors.into_iter().collect(),
        }
    }
}

impl Registry {
    pub fn new(descriptors: impl IntoIterator<Item = BackendDescriptor>) -> Self {
        Self {
            descriptors: descriptors.into_iter().collect(),
        }
    }

    pub fn exact(&self, backend_id: &str) -> Result<&BackendDescriptor, RouteError> {
        self.descriptors
            .iter()
            .find(|descriptor| descriptor.backend_id == backend_id)
            .ok_or(RouteError::UnknownBackend)
    }

    pub fn route<'a>(
        &'a self,
        gate: &ExecutionGate,
        requested: &RouteRequest,
    ) -> Result<&'a BackendDescriptor, RouteError> {
        gate.authorize(requested.action, &requested.package, &requested.backend_id)?;
        gate.authorize_host(&requested.host_id)?;
        let candidate = self.exact(&requested.backend_id)?;
        if candidate.trust == BackendTrust::Experimental {
            return Err(RouteError::ExperimentalBackend);
        }
        if !candidate.qualified {
            return Err(RouteError::NotPromoted);
        }
        candidate.require_host(&requested.host_id)?;
        candidate.require_build(&requested.build_source_sha)?;
        candidate.require_version(&requested.backend_version)?;
        candidate.require_mode(&requested.mode)?;
        candidate.require_capability(requested.action)?;
        Ok(candidate)
    }
}

/// Free-function form retained for callers that keep the registry behind a
/// borrowed service boundary.
pub fn route<'a>(
    registry: &'a Registry,
    gate: &ExecutionGate,
    requested: &RouteRequest,
) -> Result<&'a BackendDescriptor, RouteError> {
    registry.route(gate, requested)
}

pub type AndroidFuture<'a, T> = Pin<Box<dyn Future<Output = Result<T>> + Send + 'a>>;

pub trait AndroidLifecycle: Send + Sync {
    fn probe(&self) -> AndroidFuture<'_, Value>;
    fn start(&self) -> AndroidFuture<'_, Value>;
    fn stop(&self) -> AndroidFuture<'_, ()>;
}
pub trait AndroidInstaller: Send + Sync {
    fn capacity(&self) -> Option<u64>;
    fn install<'a>(
        &'a self,
        path: &'a Path,
        expected_package: &'a str,
        digest: &'a str,
    ) -> AndroidFuture<'a, Value>;
}
pub trait AndroidUi: Send + Sync {
    fn snapshot(&self, params: Value) -> AndroidFuture<'_, Value>;
    fn act(&self, params: Value) -> AndroidFuture<'_, Value>;
    fn screenshot(&self, params: Value) -> AndroidFuture<'_, Value>;
}
pub trait AndroidObservations: Send + Sync {
    fn descriptor(&self) -> Result<BackendDescriptor>;
    fn receipt(&self) -> Result<Value>;
    fn logs(&self, params: Value) -> AndroidFuture<'_, Value>;
}
pub trait AndroidBackend:
    AndroidLifecycle + AndroidInstaller + AndroidUi + AndroidObservations
{
}
impl<T> AndroidBackend for T where
    T: AndroidLifecycle + AndroidInstaller + AndroidUi + AndroidObservations
{
}

/// Apply the same wire contract at the transport boundary, including for
/// callers that don't use rmcp's typed parameter decoder.
fn validate_request(method: &str, params: &Value) -> Result<()> {
    match method {
        "ui_snapshot" => host::validate_ui_snapshot(params),
        "ui_act" => host::validate_ui_act(params),
        "ui_screenshot" => host::validate_ui_screenshot(params),
        "ui_wait" => host::validate_ui_wait(params),
        _ => Ok(()),
    }
}

/// Single transport entry point shared by MCP, external RPC and leased UI calls.
pub async fn dispatch(
    guest: &GuestClient,
    method: &str,
    params: Value,
) -> Result<Value, GuestError> {
    validate_request(method, &params).map_err(|_| GuestError::InvalidParams)?;
    guest.call(method, params).await
}

/// A lease-scoped view of an already installed guest. The transport is supplied
/// by the owning supervisor and is never serialized into the receipt.
pub struct AttachedGuest {
    config: HostConfig,
    authority: LeaseAuthority,
    fence: LeaseFence,
}
impl AttachedGuest {
    pub fn attach(
        config: HostConfig,
        authority: LeaseAuthority,
        fence: LeaseFence,
    ) -> Result<Self> {
        let handle = authority.assert_current(&fence, Operation::Start)?;
        ensure!(
            handle.backend == crate::session::Backend::Adb,
            "not an ADB lease"
        );
        Ok(Self {
            config,
            authority,
            fence,
        })
    }
    fn request(
        &self,
        operation: Operation,
        method: &'static str,
        params: Value,
    ) -> AndroidFuture<'_, Value> {
        Box::pin(async move {
            let guard = self.authority.begin_operation(&self.fence, operation)?;
            if let Some(scope) = guard.check()?.action_scope {
                return Ok(
                    scoped::dispatch(&self.config.guest, &guard, &scope, method, params).await?,
                );
            }
            let reply = dispatch(&self.config.guest, method, params).await?;
            guard.check()?;
            Ok(reply)
        })
    }
}
impl AndroidLifecycle for AttachedGuest {
    fn probe(&self) -> AndroidFuture<'_, Value> {
        self.request(Operation::Assert, "ping", json!({}))
    }
    fn start(&self) -> AndroidFuture<'_, Value> {
        Box::pin(async move {
            let result = self.probe().await?;
            ensure!(
                result["apiLevel"].as_u64().is_some_and(|api| api >= 34),
                "incompatible_api"
            );
            Ok(result)
        })
    }
    fn stop(&self) -> AndroidFuture<'_, ()> {
        Box::pin(async move {
            // An attachment never owns the emulator or Android process.
            self.authority.drain(&self.fence)?;
            Ok(())
        })
    }
}

impl AndroidInstaller for AttachedGuest {
    fn capacity(&self) -> Option<u64> {
        None
    }
    fn install<'a>(&'a self, _: &'a Path, _: &'a str, _: &'a str) -> AndroidFuture<'a, Value> {
        Box::pin(async { bail!("attached guests require a supervisor-owned installer") })
    }
}
impl AndroidUi for AttachedGuest {
    fn snapshot(&self, params: Value) -> AndroidFuture<'_, Value> {
        Box::pin(async move {
            host::validate_ui_snapshot(&params)?;
            self.request(Operation::Tree, "ui_snapshot", params).await
        })
    }
    fn act(&self, params: Value) -> AndroidFuture<'_, Value> {
        Box::pin(async move {
            host::validate_ui_act(&params)?;
            self.request(Operation::Input, "ui_act", params).await
        })
    }
    fn screenshot(&self, params: Value) -> AndroidFuture<'_, Value> {
        Box::pin(async move {
            host::validate_ui_screenshot(&params)?;
            self.request(Operation::Screenshot, "ui_screenshot", params)
                .await
        })
    }
}
impl AndroidObservations for AttachedGuest {
    fn descriptor(&self) -> Result<BackendDescriptor> {
        descriptor("adb")
    }
    fn receipt(&self) -> Result<Value> {
        let lease = self
            .authority
            .assert_current(&self.fence, Operation::Assert)?;
        Ok(json!({"session":lease, "adapter":self.descriptor()?}))
    }

    fn logs(&self, params: Value) -> AndroidFuture<'_, Value> {
        self.request(Operation::Tree, "app_logs", params)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rpc_and_leased_calls_are_checked_before_transport() {
        for (method, params) in [
            (
                "ui_act",
                json!({"action":"tap","target":{"testId":"a","text":"b"}}),
            ),
            ("ui_snapshot", json!({"maxBytes": -1})),
            (
                "ui_wait",
                json!({"condition":"value","target":{"testId":"x"}}),
            ),
            (
                "ui_screenshot",
                json!({"crop":{"target":{"testId":"a"},"paddingPx":513}}),
            ),
        ] {
            assert!(validate_request(method, &params).is_err(), "{method}");
        }
        assert!(
            validate_request(
                "ui_screenshot",
                &json!({"trace":true,"crop":{
            "target":{"testId":"x"},"paddingPx":4}})
            )
            .is_ok()
        );
    }
    #[test]
    fn no_host_code_is_selected_by_default_or_unverified_versions() {
        assert_eq!(descriptor("auto").unwrap().scope, Scope::Device);
        let legacy = descriptor("adb").unwrap();
        assert_eq!(legacy.backend_version.as_deref(), Some(LEGACY_ADB_VERSION));
        assert_eq!(legacy.trust, BackendTrust::Legacy);
        assert!(!legacy.qualified);
        for backend in ["google-apksim", "aglose-apksim"] {
            let row = descriptor(backend).unwrap();
            assert_eq!(row.scope, Scope::HostApp);
            assert!(row.reason.is_some() && row.capabilities.is_empty() && !row.qualified);
            assert_eq!(row.trust, BackendTrust::Experimental);
            assert_eq!(row.backend_version.as_deref(), Some("unknown"));
        }
        assert!(descriptor("unknown").is_err());
    }
    #[test]
    fn legacy_guest_supports_typed_interfaces() {
        fn requires_api<T: AndroidBackend>() {}
        requires_api::<AttachedGuest>();
    }

    #[test]
    fn routing_requires_host_build_version_mode_and_capability_match() {
        let candidate = BackendDescriptor::qualified_for_host(
            "google-apksim",
            Scope::HostApp,
            "host-1",
            "build-1",
            "google-apksim-1",
            "fresh",
            BackendCapabilities {
                lifecycle: true,
                install: false,
                ui_snapshot: true,
                ui_act: true,
                screenshot: true,
                logs: true,
                max_apk_bytes: 0,
            },
        );
        let registry = Registry::from([candidate]);
        let gate = ExecutionGate::attested(
            Attestation::local_on_host("google-apksim", "owner-1", "session-1", "host-1"),
            "dev.ashnazg.fixture",
            "google-apksim",
            ActionKind::Snapshot,
        );
        let request = RouteRequest::new(
            "dev.ashnazg.fixture",
            "google-apksim",
            "host-1",
            "build-1",
            "google-apksim-1",
            "fresh",
            ActionKind::Snapshot,
        );
        assert_eq!(
            registry.route(&gate, &request).unwrap().backend_id(),
            "google-apksim"
        );

        let mut wrong = request.clone();
        wrong.host_id = "host-2".into();
        assert_eq!(
            registry.route(&gate, &wrong),
            Err(RouteError::Gate(GateError::ScopeMismatch))
        );
        let mut wrong = request.clone();
        wrong.backend_version = "google-apksim-2".into();
        assert_eq!(
            registry.route(&gate, &wrong),
            Err(RouteError::VersionMismatch)
        );
        let mut wrong = request;
        wrong.action = ActionKind::Install;
        let install_gate = ExecutionGate::attested(
            Attestation::local_on_host("google-apksim", "owner-1", "session-1", "host-1"),
            "dev.ashnazg.fixture",
            "google-apksim",
            ActionKind::Install,
        );
        assert_eq!(
            registry.route(&install_gate, &wrong),
            Err(RouteError::CapabilityUnavailable {
                capability: "install"
            })
        );
    }

    #[test]
    fn expired_remote_and_experimental_gates_fail_before_routing() {
        let qualified = BackendDescriptor::qualified_for_host(
            "google-apksim",
            Scope::HostApp,
            "host-1",
            "build-1",
            "google-apksim-1",
            "fresh",
            BackendCapabilities {
                lifecycle: true,
                install: false,
                ui_snapshot: true,
                ui_act: true,
                screenshot: true,
                logs: true,
                max_apk_bytes: 0,
            },
        );
        let registry = Registry::from([qualified]);
        let request = RouteRequest::new(
            "dev.ashnazg.fixture",
            "google-apksim",
            "host-1",
            "build-1",
            "google-apksim-1",
            "fresh",
            ActionKind::Snapshot,
        );
        let expired = ExecutionGate::expired(
            Attestation::local("google-apksim", "owner-1", "session-1"),
            "dev.ashnazg.fixture",
            "google-apksim",
        );
        assert_eq!(
            registry.route(&expired, &request),
            Err(RouteError::Gate(GateError::Expired))
        );

        let remote = ExecutionGate::attested(
            Attestation::remote("google-apksim", "owner-1", "session-1"),
            "dev.ashnazg.fixture",
            "google-apksim",
            ActionKind::Snapshot,
        );
        assert_eq!(
            registry.route(&remote, &request),
            Err(RouteError::Gate(GateError::NotLocal))
        );

        let experimental = Registry::from([super::descriptor("google-apksim").unwrap()]);
        let local = ExecutionGate::attested(
            Attestation::local("google-apksim", "owner-1", "session-1"),
            "dev.ashnazg.fixture",
            "google-apksim",
            ActionKind::Snapshot,
        );
        assert_eq!(
            experimental.route(&local, &request),
            Err(RouteError::ExperimentalBackend)
        );
    }

    #[tokio::test]
    async fn backend_set_uses_one_typed_ui_seam_for_snapshot_and_action() {
        use std::sync::{Arc, Mutex};

        #[derive(Clone, Default)]
        struct FakeBackend {
            calls: Arc<Mutex<Vec<String>>>,
        }

        impl AndroidLifecycle for FakeBackend {
            fn probe(&self) -> AndroidFuture<'_, Value> {
                Box::pin(async { Ok(json!({"probe":true})) })
            }
            fn start(&self) -> AndroidFuture<'_, Value> {
                Box::pin(async { Ok(json!({"started":true})) })
            }
            fn stop(&self) -> AndroidFuture<'_, ()> {
                Box::pin(async { Ok(()) })
            }
        }
        impl AndroidInstaller for FakeBackend {
            fn capacity(&self) -> Option<u64> {
                Some(1)
            }
            fn install<'a>(
                &'a self,
                _: &'a Path,
                _: &'a str,
                _: &'a str,
            ) -> AndroidFuture<'a, Value> {
                Box::pin(async { Ok(json!({"installed":true})) })
            }
        }
        impl AndroidUi for FakeBackend {
            fn snapshot(&self, _: Value) -> AndroidFuture<'_, Value> {
                let calls = Arc::clone(&self.calls);
                Box::pin(async move {
                    calls.lock().unwrap().push("snapshot".into());
                    Ok(json!({"snapshotId":1}))
                })
            }
            fn act(&self, _: Value) -> AndroidFuture<'_, Value> {
                let calls = Arc::clone(&self.calls);
                Box::pin(async move {
                    calls.lock().unwrap().push("act".into());
                    Ok(json!({"changed":true}))
                })
            }
            fn screenshot(&self, _: Value) -> AndroidFuture<'_, Value> {
                Box::pin(async { Ok(json!({"mimeType":"image/png"})) })
            }
        }
        impl AndroidObservations for FakeBackend {
            fn descriptor(&self) -> Result<BackendDescriptor> {
                descriptor("adb")
            }
            fn receipt(&self) -> Result<Value> {
                Ok(json!({"ok":true}))
            }
            fn logs(&self, _: Value) -> AndroidFuture<'_, Value> {
                Box::pin(async { Ok(json!({"lines":[]})) })
            }
        }

        let fake = Arc::new(FakeBackend::default());
        let set =
            backend::AndroidBackendSet::from_backend(fake.clone(), descriptor("adb").unwrap());
        set.snapshot(backend::SnapshotRequest::default())
            .await
            .unwrap();
        set.act(backend::UiActRequest::new("back")).await.unwrap();
        assert_eq!(fake.calls.lock().unwrap().as_slice(), ["snapshot", "act"]);
    }

    #[tokio::test]
    async fn external_backend_set_rejects_typed_requests_before_transport() {
        let set = backend::AndroidBackendSet::external(HostConfig {
            guest: GuestClient::new("127.0.0.1:7777".parse().unwrap(), "token".into()),
            adb: "adb".into(),
        });

        assert!(matches!(
            set.dispatch("ui_snapshot", json!({"unexpected":true}))
                .await,
            Err(GuestError::InvalidParams)
        ));
        assert!(matches!(
            set.dispatch("ui_act", json!({"action":"unsupported"}))
                .await,
            Err(GuestError::InvalidParams)
        ));
    }
}
