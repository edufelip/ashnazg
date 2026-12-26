pub mod action_scope;
pub mod admission;
pub mod android;
pub mod apk_doctor;
pub mod apk_manifest;
mod axml_package;
pub mod build_identity;
pub mod capability_help;
pub mod explore;
mod goal;
mod guest;
mod host;
pub mod ios_app;
#[cfg(target_os = "macos")]
pub mod ios_fixture;
pub mod ios_idle;
#[cfg(target_os = "linux")]
pub mod linux_ios_mcp;
pub mod mcp;
pub mod native_bootstrap;
pub mod native_install;
pub mod native_session;
pub mod pool;
pub mod runtime_acquire;
pub mod runtime_cache;
pub mod runtime_catalog;
pub mod runtime_download;
pub mod runtime_extract;
pub mod session;
pub mod session_contract;
pub mod session_credentials;
#[cfg(unix)]
pub mod stdio_bridge;

pub use runtime_acquire::{RuntimeArtifacts, acquire_runtime};

pub use guest::{GuestClient, GuestError};
pub use host::{HostConfig, app_install, validate_loopback_addr, validate_ui_act};
