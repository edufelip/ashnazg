//! Strict schema-1 session status contract shared by Rust and Python.
//!
//! Platform adapters may keep richer diagnostics privately, but anything
//! crossing the normalized status boundary goes through [`SessionStatus`].
//! `from_value` performs both serde's deny-unknown-fields check and the
//! semantic checks that serde's primitive types cannot express (positive
//! generations, bounded opaque identifiers, digest shape, and verified
//! cleanup claims).

use std::fmt;

use serde::{Deserialize, Serialize};
use serde_json::Value;

pub const SCHEMA: u32 = 1;

const MAX_IDENTIFIER_CHARS: usize = 256;

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum Backend {
    Redroid,
    #[serde(rename = "android-vm")]
    AndroidVm,
    Adb,
    Avd,
    #[serde(rename = "google-apksim")]
    GoogleApkSim,
    #[serde(rename = "aglose-apksim")]
    AgloseApkSim,
    X86sim,
    Darling,
    #[serde(rename = "apple-sim")]
    AppleSim,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum Mode {
    Fresh,
    Retained,
    Quickboot,
    Pool,
    Relaunch,
    Reuse,
    Interactive,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ReadinessState {
    Starting,
    Ready,
    Degraded,
    Stopped,
    Unknown,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum CleanupState {
    Pending,
    Clean,
    Failed,
    Unknown,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Build {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub source_sha: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub app_sha256: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub bundle_id: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Readiness {
    pub state: ReadinessState,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub observed_target: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub checked_at: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Reserve {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub required_bytes: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub available_bytes: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub load_1m: Option<serde_json::Number>,
    pub admitted: bool,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Cleanup {
    pub state: CleanupState,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub device_empty: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub helpers_empty: Option<bool>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SessionStatus {
    pub schema: u32,
    pub session_id: String,
    pub generation: u64,
    pub owner_id: String,
    pub backend: Backend,
    pub mode: Mode,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub build: Option<Build>,
    pub readiness: Readiness,
    pub reserve: Reserve,
    pub cleanup: Cleanup,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub expires_at: Option<String>,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct SessionContractError(String);

impl SessionContractError {
    fn invalid(message: impl Into<String>) -> Self {
        Self(message.into())
    }
}

impl fmt::Display for SessionContractError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.fmt(formatter)
    }
}

impl std::error::Error for SessionContractError {}

impl From<serde_json::Error> for SessionContractError {
    fn from(error: serde_json::Error) -> Self {
        Self::invalid(format!("invalid session status JSON: {error}"))
    }
}

impl SessionStatus {
    /// Parse and validate one status value, returning the canonical projection.
    pub fn from_value(value: Value) -> Result<Self, SessionContractError> {
        reject_null_optionals(&value)?;
        let mut status: Self = serde_json::from_value(value)?;
        status.canonicalize();
        status.validate()?;
        Ok(status)
    }

    /// Parse and validate UTF-8 JSON containing one status value.
    pub fn from_json(bytes: &[u8]) -> Result<Self, SessionContractError> {
        let value: Value = serde_json::from_slice(bytes)?;
        Self::from_value(value)
    }

    /// Return the same bounded projection that is sent over the wire.
    pub fn to_value(&self) -> Result<Value, SessionContractError> {
        self.validate()?;
        serde_json::to_value(self).map_err(|error| SessionContractError::invalid(error.to_string()))
    }

    /// Validate a value that has already been deserialized by serde.
    pub fn validate(&self) -> Result<(), SessionContractError> {
        if self.schema != SCHEMA {
            return Err(SessionContractError::invalid("status schema must be 1"));
        }
        validate_identifier(&self.session_id, "session_id")?;
        if self.generation == 0 {
            return Err(SessionContractError::invalid(
                "generation must be a positive integer",
            ));
        }
        validate_identifier(&self.owner_id, "owner_id")?;

        if let Some(build) = &self.build {
            if let Some(source_sha) = &build.source_sha {
                validate_digest(source_sha, "build source_sha", &[40, 64])?;
            }
            if let Some(app_sha256) = &build.app_sha256 {
                validate_digest(app_sha256, "build app_sha256", &[64])?;
            }
            if let Some(bundle_id) = &build.bundle_id {
                validate_identifier(bundle_id, "build bundle_id")?;
            }
        }

        if let Some(observed_target) = &self.readiness.observed_target {
            validate_identifier(observed_target, "readiness observed_target")?;
        }
        if let Some(checked_at) = &self.readiness.checked_at {
            validate_identifier(checked_at, "readiness checked_at")?;
        }

        if let Some(load_1m) = &self.reserve.load_1m {
            let load_1m = load_1m.as_f64().ok_or_else(|| {
                SessionContractError::invalid("reserve load_1m must be non-negative")
            })?;
            if !load_1m.is_finite() || load_1m < 0.0 {
                return Err(SessionContractError::invalid(
                    "reserve load_1m must be non-negative",
                ));
            }
        }

        if self.cleanup.state == CleanupState::Clean
            && (self.cleanup.device_empty != Some(true) || self.cleanup.helpers_empty != Some(true))
        {
            return Err(SessionContractError::invalid(
                "clean cleanup requires observed empty device and helpers",
            ));
        }

        if let Some(expires_at) = &self.expires_at {
            validate_identifier(expires_at, "expires_at")?;
        }
        Ok(())
    }

    fn canonicalize(&mut self) {
        if let Some(build) = &mut self.build {
            if let Some(source_sha) = &mut build.source_sha {
                source_sha.make_ascii_lowercase();
            }
            if let Some(app_sha256) = &mut build.app_sha256 {
                app_sha256.make_ascii_lowercase();
            }
        }
    }
}

/// Validate a generic JSON value and return the canonical serialized status.
pub fn normalize_status(value: &Value) -> Result<Value, SessionContractError> {
    SessionStatus::from_value(value.clone())?.to_value()
}

fn validate_identifier(value: &str, name: &str) -> Result<(), SessionContractError> {
    let chars = value.chars().count();
    if !(1..=MAX_IDENTIFIER_CHARS).contains(&chars)
        || value
            .chars()
            .any(|character| character <= '\u{20}' || character == '/' || character == '\\')
    {
        return Err(SessionContractError::invalid(format!(
            "{name} must be a bounded opaque identifier"
        )));
    }
    Ok(())
}

fn validate_digest(
    value: &str,
    name: &str,
    allowed_lengths: &[usize],
) -> Result<(), SessionContractError> {
    if !allowed_lengths.contains(&value.len())
        || !value.bytes().all(|byte| byte.is_ascii_hexdigit())
    {
        return Err(SessionContractError::invalid(format!("{name} is invalid")));
    }
    Ok(())
}

fn reject_null_optionals(value: &Value) -> Result<(), SessionContractError> {
    let Some(object) = value.as_object() else {
        return Ok(());
    };
    reject_null(object, "build")?;
    reject_null(object, "expires_at")?;
    for (container, fields) in [
        ("build", &["source_sha", "app_sha256", "bundle_id"][..]),
        ("readiness", &["observed_target", "checked_at"][..]),
        (
            "reserve",
            &["required_bytes", "available_bytes", "load_1m"][..],
        ),
        ("cleanup", &["device_empty", "helpers_empty"][..]),
    ] {
        if let Some(child) = object.get(container).and_then(Value::as_object) {
            for field in fields {
                reject_null(child, field)?;
            }
        }
    }
    Ok(())
}

fn reject_null(
    object: &serde_json::Map<String, Value>,
    field: &str,
) -> Result<(), SessionContractError> {
    if object.get(field).is_some_and(Value::is_null) {
        return Err(SessionContractError::invalid(format!(
            "{field} must not be null"
        )));
    }
    Ok(())
}
