//! Shared typed Android operation seam used by the CLI and MCP adapters.
//!
//! The existing low-level traits keep the bounded wire `Value` boundary in one
//! place.  This module owns the typed request conversion and backend set so a
//! caller cannot grow a second Android operation path beside the MCP adapter.

use super::{
    AndroidBackend, AndroidFuture, AndroidInstaller, AndroidLifecycle, AndroidObservations,
    AndroidUi, BackendDescriptor, GuestError, HostConfig, dispatch,
};
use anyhow::{Result, bail};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    path::{Path, PathBuf},
    sync::Arc,
};

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct SnapshotRequest {
    #[serde(default)]
    pub include_invisible: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub since_snapshot_id: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub max_bytes: Option<u64>,
    #[serde(default)]
    pub trace: bool,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct UiActRequest {
    pub action: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub target: Option<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub text: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub direction: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub expect: Option<Value>,
    #[serde(default)]
    pub trace: bool,
}

impl UiActRequest {
    pub fn new(action: impl Into<String>) -> Self {
        Self {
            action: action.into(),
            target: None,
            text: None,
            direction: None,
            expect: None,
            trace: false,
        }
    }
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct ScreenshotRequest {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub format: Option<String>,
    #[serde(default)]
    pub som_overlay: bool,
    #[serde(default)]
    pub trace: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub crop: Option<Value>,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct LogsRequest {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tag_filter: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub since_ms: Option<u64>,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct InstallRequest {
    pub path: String,
    #[serde(default)]
    pub launch: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub package: Option<String>,
    #[serde(default)]
    pub digest: String,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct ProbeRequest {}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct StartRequest {}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct StartedAndroid {
    pub receipt: Value,
}

/// One backend set is the shared operation boundary for both external callers.
pub struct AndroidBackendSet {
    pub lifecycle: Arc<dyn AndroidLifecycle>,
    pub installer: Arc<dyn AndroidInstaller>,
    pub ui: Arc<dyn AndroidUi>,
    pub observations: Arc<dyn AndroidObservations>,
    pub descriptor: BackendDescriptor,
    external_guest: Option<crate::GuestClient>,
    external_backend: Option<Arc<ExternalGuestBackend>>,
}

impl AndroidBackendSet {
    pub fn from_backend<T>(backend: Arc<T>, descriptor: BackendDescriptor) -> Self
    where
        T: AndroidBackend + 'static,
    {
        let lifecycle: Arc<dyn AndroidLifecycle> = backend.clone();
        let installer: Arc<dyn AndroidInstaller> = backend.clone();
        let ui: Arc<dyn AndroidUi> = backend.clone();
        let observations: Arc<dyn AndroidObservations> = backend;
        Self {
            lifecycle,
            installer,
            ui,
            observations,
            descriptor,
            external_guest: None,
            external_backend: None,
        }
    }

    pub fn external(config: HostConfig) -> Self {
        let backend = Arc::new(ExternalGuestBackend::new(config));
        let guest = backend.config.guest.clone();
        let mut set = Self::from_backend(
            Arc::clone(&backend),
            super::descriptor("adb").expect("adb descriptor"),
        );
        set.external_guest = Some(guest);
        set.external_backend = Some(backend);
        set
    }

    pub fn descriptor(&self) -> &BackendDescriptor {
        &self.descriptor
    }

    pub async fn probe(&self, _: ProbeRequest) -> Result<Value> {
        self.lifecycle.probe().await
    }

    pub async fn start(&self, _: StartRequest) -> Result<Value> {
        self.lifecycle.start().await
    }

    pub async fn stop(&self) -> Result<()> {
        self.lifecycle.stop().await
    }

    pub async fn snapshot(&self, request: SnapshotRequest) -> Result<Value> {
        self.ui.snapshot(serde_json::to_value(request)?).await
    }

    pub async fn act(&self, request: UiActRequest) -> Result<Value> {
        self.ui.act(serde_json::to_value(request)?).await
    }

    pub async fn screenshot(&self, request: ScreenshotRequest) -> Result<Value> {
        self.ui.screenshot(serde_json::to_value(request)?).await
    }

    pub async fn logs(&self, request: LogsRequest) -> Result<Value> {
        self.observations.logs(serde_json::to_value(request)?).await
    }

    pub async fn install(&self, request: InstallRequest) -> Result<Value> {
        let path = PathBuf::from(&request.path);
        let package = request.package.as_deref().unwrap_or("");
        if let Some(backend) = &self.external_backend {
            return backend
                .install_legacy(path, request.launch, request.package)
                .await;
        }
        self.installer
            .install(&path, package, &request.digest)
            .await
    }

    /// Preserve the legacy JSON-RPC method names while routing them through
    /// the same backend set used by typed MCP operations.
    pub async fn dispatch(&self, method: &str, params: Value) -> Result<Value, GuestError> {
        let typed = match method {
            "ui_snapshot" => {
                self.snapshot(
                    serde_json::from_value(params).map_err(|_| GuestError::InvalidParams)?,
                )
                .await
            }
            "ui_act" => {
                self.act(serde_json::from_value(params).map_err(|_| GuestError::InvalidParams)?)
                    .await
            }
            "ui_screenshot" => {
                self.screenshot(
                    serde_json::from_value(params).map_err(|_| GuestError::InvalidParams)?,
                )
                .await
            }
            "app_logs" => {
                self.logs(serde_json::from_value(params).map_err(|_| GuestError::InvalidParams)?)
                    .await
            }
            _ => return self.raw_dispatch(method, params).await,
        };
        typed.map_err(Self::guest_error)
    }

    async fn raw_dispatch(&self, method: &str, params: Value) -> Result<Value, GuestError> {
        let guest = self
            .external_guest
            .as_ref()
            .ok_or_else(|| GuestError::Remote {
                code: -32000,
                message: "backend transport is not available".into(),
                data: None,
            })?;
        dispatch(guest, method, params).await
    }

    fn guest_error(error: anyhow::Error) -> GuestError {
        match error.downcast::<GuestError>() {
            Ok(error) => error,
            Err(_) => GuestError::Remote {
                code: -32000,
                message: "Android backend operation failed".into(),
                data: None,
            },
        }
    }

    pub async fn install_legacy(
        &self,
        path: impl AsRef<Path>,
        launch: bool,
        package: Option<&str>,
    ) -> Result<Value> {
        let Some(backend) = &self.external_backend else {
            bail!("legacy installer is not available for this backend")
        };
        backend
            .install_legacy(path.as_ref().to_owned(), launch, package.map(str::to_owned))
            .await
    }

    pub async fn install_with_adb(
        adb: String,
        path: &Path,
        launch: bool,
        package: Option<&str>,
    ) -> Result<Value> {
        let path = path.to_owned();
        let package = package.map(str::to_owned);
        tokio::task::spawn_blocking(move || {
            crate::host::app_install(&adb, &path, launch, package.as_deref())
        })
        .await?
    }
}

/// Adapter for the existing authenticated external guest.  It is the only
/// backend in this module that owns a raw guest transport; typed callers still
/// enter through `AndroidBackendSet`.
pub struct ExternalGuestBackend {
    config: HostConfig,
}

impl ExternalGuestBackend {
    pub fn new(config: HostConfig) -> Self {
        Self { config }
    }

    fn rpc(&self, method: &'static str, params: Value) -> AndroidFuture<'_, Value> {
        Box::pin(async move {
            dispatch(&self.config.guest, method, params)
                .await
                .map_err(Into::into)
        })
    }

    async fn install_legacy(
        &self,
        path: PathBuf,
        launch: bool,
        package: Option<String>,
    ) -> Result<Value> {
        AndroidBackendSet::install_with_adb(
            self.config.adb.clone(),
            &path,
            launch,
            package.as_deref(),
        )
        .await
    }
}

impl AndroidLifecycle for ExternalGuestBackend {
    fn probe(&self) -> AndroidFuture<'_, Value> {
        self.rpc("ping", json!({}))
    }

    fn start(&self) -> AndroidFuture<'_, Value> {
        self.probe()
    }

    fn stop(&self) -> AndroidFuture<'_, ()> {
        Box::pin(async { Ok(()) })
    }
}

impl AndroidInstaller for ExternalGuestBackend {
    fn capacity(&self) -> Option<u64> {
        None
    }

    fn install<'a>(
        &'a self,
        path: &'a Path,
        expected_package: &'a str,
        _: &'a str,
    ) -> AndroidFuture<'a, Value> {
        let path = path.to_owned();
        let package = (!expected_package.is_empty()).then(|| expected_package.to_owned());
        Box::pin(async move { self.install_legacy(path, true, package).await })
    }
}

impl AndroidUi for ExternalGuestBackend {
    fn snapshot(&self, params: Value) -> AndroidFuture<'_, Value> {
        self.rpc("ui_snapshot", params)
    }

    fn act(&self, params: Value) -> AndroidFuture<'_, Value> {
        self.rpc("ui_act", params)
    }

    fn screenshot(&self, params: Value) -> AndroidFuture<'_, Value> {
        self.rpc("ui_screenshot", params)
    }
}

impl AndroidObservations for ExternalGuestBackend {
    fn descriptor(&self) -> Result<BackendDescriptor> {
        super::descriptor("adb")
    }

    fn receipt(&self) -> Result<Value> {
        Ok(json!({"adapter":"adb","scope":"external_guest"}))
    }

    fn logs(&self, params: Value) -> AndroidFuture<'_, Value> {
        self.rpc("app_logs", params)
    }
}
