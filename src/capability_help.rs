//! Version-aware, read-only command capability discovery and help formatting.
//!
//! Availability is never inferred from the Cargo package version alone: compiled
//! presence, release identity, host compatibility, and host-matched qualifying
//! receipts are tracked as separate fields.

use std::collections::{BTreeMap, BTreeSet};
use std::fs::{File, OpenOptions};
use std::io::Read;
use std::path::{Component, Path};

use anyhow::{Context, Result, bail, ensure};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::build_identity;

/// Schema version for `ashnazg capabilities --json`.
pub const CAPABILITY_HELP_SCHEMA_VERSION: u32 = 1;

/// Maximum size in bytes for a local qualifying-receipts or manifest JSON file.
pub const MAX_RECEIPTS_BYTES: u64 = 1024 * 1024;

const MAX_COMMAND_PATH_LEN: usize = 128;
const MAX_RELEASE_LEN: usize = 64;
const MAX_EVIDENCE_REF_LEN: usize = 256;

const CREDENTIAL_MARKERS: &[&str] = &[
    "token=",
    "token:",
    "password=",
    "passwd=",
    "secret=",
    "authorization:",
    "bearer ",
    "api_key=",
    "apikey=",
    "api-key=",
];

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct HostPlatform {
    pub os: String,
    pub arch: String,
}

impl HostPlatform {
    pub fn new(os: impl Into<String>, arch: impl Into<String>) -> Self {
        Self {
            os: os.into(),
            arch: arch.into(),
        }
    }

    pub fn current() -> Self {
        Self::new(std::env::consts::OS, std::env::consts::ARCH)
    }

    fn validate(&self) -> Result<()> {
        validate_host_token(&self.os, "host.os")?;
        validate_host_token(&self.arch, "host.arch")?;
        Ok(())
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct BinaryIdentity {
    pub package_version: String,
    pub release: Option<String>,
    pub runtime_source_sha: Option<String>,
    pub manifest_sha256: Option<String>,
}

impl BinaryIdentity {
    pub fn current() -> Self {
        Self {
            package_version: env!("CARGO_PKG_VERSION").to_string(),
            release: None,
            runtime_source_sha: build_identity::runtime_source_sha().map(str::to_owned),
            manifest_sha256: None,
        }
    }

    fn validate(&self) -> Result<()> {
        validate_release_tag(&self.package_version, "binary.package_version")?;
        if let Some(release) = &self.release {
            validate_release_tag(release, "binary.release")?;
        }
        if let Some(sha) = &self.runtime_source_sha {
            ensure!(
                is_lower_hex(sha, 40),
                "binary.runtime_source_sha must be 40 lowercase hex characters"
            );
        }
        if let Some(manifest) = &self.manifest_sha256 {
            ensure!(
                is_lower_hex(manifest, 64),
                "binary.manifest_sha256 must be 64 lowercase hex characters"
            );
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Maturity {
    Released,
    SourceOnly,
    Experimental,
}

impl Maturity {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Released => "released",
            Self::SourceOnly => "source_only",
            Self::Experimental => "experimental",
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum QualificationStatus {
    Qualified,
    Unqualified,
    Unknown,
}

impl QualificationStatus {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Qualified => "qualified",
            Self::Unqualified => "unqualified",
            Self::Unknown => "unknown",
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct QualifyingReceipt {
    pub command_path: String,
    pub source_sha: String,
    #[serde(default)]
    pub manifest_sha256: Option<String>,
    pub host: HostPlatform,
    pub passed: bool,
    pub evidence_ref: String,
}

impl QualifyingReceipt {
    fn validate(&self) -> Result<()> {
        validate_command_path(&self.command_path)?;
        ensure!(
            is_lower_hex(&self.source_sha, 40),
            "receipt.source_sha must be 40 lowercase hex characters"
        );
        if let Some(manifest) = &self.manifest_sha256 {
            ensure!(
                is_lower_hex(manifest, 64),
                "receipt.manifest_sha256 must be 64 lowercase hex characters"
            );
        }
        self.host.validate()?;
        validate_evidence_ref(&self.evidence_ref)?;
        Ok(())
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct CapabilityRequest {
    pub binary: BinaryIdentity,
    pub host: HostPlatform,
    pub commands: Vec<String>,
    #[serde(default)]
    pub receipts: Vec<QualifyingReceipt>,
    #[serde(default)]
    pub query: Option<String>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
pub struct CapabilityRow {
    pub path: String,
    pub compiled: bool,
    pub host_supported: bool,
    pub available: bool,
    pub release: Option<String>,
    pub host: HostPlatform,
    pub maturity: Maturity,
    pub qualification: QualificationStatus,
    pub evidence_ref: Option<String>,
    pub reason: Option<String>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
pub struct QueryResult {
    pub query: String,
    pub available: bool,
    pub suggested_commands: Vec<String>,
    pub row: CapabilityRow,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
pub struct CapabilityReport {
    pub schema: u32,
    pub binary: BinaryIdentity,
    pub host: HostPlatform,
    pub commands: Vec<CapabilityRow>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub query: Option<QueryResult>,
    pub backend_calls: usize,
    pub live_execution: &'static str,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ReceiptDocument {
    schema: u32,
    receipts: Vec<QualifyingReceipt>,
}

#[derive(Deserialize)]
struct ReleaseManifestDocument {
    version: Option<String>,
    source_sha: String,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct LoadedManifest {
    pub release: Option<String>,
    pub source_sha: String,
    pub manifest_sha256: String,
}

fn is_lower_hex(value: &str, expected_len: usize) -> bool {
    value.len() == expected_len
        && value
            .bytes()
            .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

fn sha256_hex(bytes: &[u8]) -> String {
    let digest = Sha256::digest(bytes);
    let mut out = String::with_capacity(64);
    for byte in digest {
        use std::fmt::Write as _;
        let _ = write!(&mut out, "{byte:02x}");
    }
    out
}

fn contains_credential_marker(value: &str) -> bool {
    let lowered = value.to_ascii_lowercase();
    CREDENTIAL_MARKERS
        .iter()
        .any(|marker| lowered.contains(marker))
}

fn validate_host_token(value: &str, field: &str) -> Result<()> {
    ensure!(
        !value.is_empty()
            && value.len() <= 32
            && value
                .bytes()
                .all(|b| matches!(b, b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_')),
        "{field} must be a non-empty lowercase ASCII identifier"
    );
    Ok(())
}

fn validate_release_tag(value: &str, field: &str) -> Result<()> {
    ensure!(
        !value.is_empty()
            && value.len() <= MAX_RELEASE_LEN
            && value
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-' | b'+')),
        "{field} contains invalid characters"
    );
    ensure!(
        !contains_credential_marker(value),
        "{field} must not contain credential literals"
    );
    Ok(())
}

fn normalize_command_path(raw: &str) -> Result<String> {
    let normalized = raw.split_whitespace().collect::<Vec<_>>().join(" ");
    validate_command_path(&normalized)?;
    Ok(normalized)
}

fn validate_command_path(path: &str) -> Result<()> {
    ensure!(
        !path.is_empty() && path.len() <= MAX_COMMAND_PATH_LEN,
        "command path must be 1..={MAX_COMMAND_PATH_LEN} characters"
    );
    ensure!(
        !contains_credential_marker(path),
        "command path must not contain credential literals"
    );
    for segment in path.split(' ') {
        ensure!(
            !segment.is_empty()
                && segment
                    .bytes()
                    .all(|b| matches!(b, b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_')),
            "command path segment contains invalid characters"
        );
    }
    Ok(())
}

fn validate_evidence_ref(value: &str) -> Result<()> {
    ensure!(
        !value.is_empty() && value.len() <= MAX_EVIDENCE_REF_LEN,
        "evidence_ref must be 1..={MAX_EVIDENCE_REF_LEN} characters"
    );
    ensure!(
        !value.contains('\\')
            && !value.starts_with('/')
            && !value.bytes().any(|b| b < 0x20 || b == 0x7f),
        "evidence_ref must be a clean relative reference"
    );
    ensure!(
        !contains_credential_marker(value),
        "evidence_ref must not contain credential literals"
    );
    let path = Path::new(value);
    for component in path.components() {
        ensure!(
            matches!(component, Component::Normal(_)),
            "evidence_ref must not contain parent or root path components"
        );
    }
    Ok(())
}

fn command_maturity(path: &str) -> Maturity {
    let root = path.split(' ').next().unwrap_or(path);
    match root {
        // Top-level commands packaged in the current release, with their subcommands.
        // Anything not listed stays source-only.
        "apk-doctor" | "capabilities" | "capacity" | "explore-step" | "install" | "mcp" | "rpc"
        | "run" | "session" | "test" | "verify" | "workflow" => Maturity::Released,
        "up" | "pool" | "linux-sim" | "x86sim" => Maturity::Experimental,
        _ => Maturity::SourceOnly,
    }
}

fn host_supports_command(path: &str, host: &HostPlatform) -> bool {
    let root = path.split(' ').next().unwrap_or(path);
    match root {
        "up" => host.os == "macos" && host.arch == "aarch64",
        "pool" => host.os == "linux",
        "linux-sim" | "x86sim" => host.os == "linux" && host.arch == "x86_64",
        _ => true,
    }
}

fn resolve_qualification(
    compiled: bool,
    host_supported: bool,
    binary: &BinaryIdentity,
    host: &HostPlatform,
    receipts: &[&QualifyingReceipt],
) -> (QualificationStatus, Option<String>, Option<String>) {
    if !compiled {
        return (
            QualificationStatus::Unknown,
            None,
            Some("not_compiled_in_binary".into()),
        );
    }
    if !host_supported {
        return (
            QualificationStatus::Unqualified,
            None,
            Some("unsupported_host_platform".into()),
        );
    }

    let Some(binary_sha) = binary.runtime_source_sha.as_deref() else {
        return (
            QualificationStatus::Unknown,
            None,
            Some("unstamped_source_build".into()),
        );
    };

    let Some(binary_manifest) = binary.manifest_sha256.as_deref() else {
        return (
            QualificationStatus::Unknown,
            None,
            Some("missing_manifest_evidence".into()),
        );
    };

    if receipts.is_empty() {
        return (
            QualificationStatus::Unknown,
            None,
            Some("no_qualifying_receipt".into()),
        );
    }

    // Fail closed: an exact-match failing receipt must never be masked by a passing one.
    let failed_exact = receipts.iter().any(|receipt| {
        !receipt.passed
            && receipt.source_sha == binary_sha
            && receipt.manifest_sha256.as_deref() == Some(binary_manifest)
            && receipt.host == *host
    });
    if failed_exact {
        return (
            QualificationStatus::Unqualified,
            None,
            Some("qualifying_run_failed".into()),
        );
    }

    let mut matching_passing: Vec<&str> = receipts
        .iter()
        .filter(|receipt| {
            receipt.passed
                && receipt.source_sha == binary_sha
                && receipt.manifest_sha256.as_deref() == Some(binary_manifest)
                && receipt.host == *host
        })
        .map(|receipt| receipt.evidence_ref.as_str())
        .collect();
    matching_passing.sort_unstable();
    if let Some(evidence_ref) = matching_passing.first() {
        return (
            QualificationStatus::Qualified,
            Some((*evidence_ref).to_string()),
            None,
        );
    }

    let host_mismatch = receipts.iter().any(|receipt| {
        receipt.source_sha == binary_sha
            && receipt.manifest_sha256.as_deref() == Some(binary_manifest)
            && receipt.host != *host
    });
    if host_mismatch {
        return (
            QualificationStatus::Unqualified,
            None,
            Some("receipt_host_mismatch".into()),
        );
    }

    let manifest_mismatch = receipts.iter().any(|receipt| {
        receipt.source_sha == binary_sha
            && receipt.manifest_sha256.as_deref() != Some(binary_manifest)
    });
    if manifest_mismatch {
        return (
            QualificationStatus::Unqualified,
            None,
            Some("receipt_manifest_mismatch".into()),
        );
    }

    (
        QualificationStatus::Unqualified,
        None,
        Some("receipt_source_sha_mismatch".into()),
    )
}

fn build_row(
    path: String,
    compiled: bool,
    binary: &BinaryIdentity,
    host: &HostPlatform,
    receipts: &[&QualifyingReceipt],
) -> CapabilityRow {
    let maturity = match command_maturity(&path) {
        // A command missing from this binary did not ship in it.
        Maturity::Released if !compiled => Maturity::SourceOnly,
        maturity => maturity,
    };
    let host_supported = host_supports_command(&path, host);
    let available = compiled && host_supported;
    let (qualification, evidence_ref, reason) =
        resolve_qualification(compiled, host_supported, binary, host, receipts);
    CapabilityRow {
        path,
        compiled,
        host_supported,
        available,
        release: binary.release.clone(),
        host: host.clone(),
        maturity,
        qualification,
        evidence_ref,
        reason,
    }
}

/// Evaluate command availability and qualification purely in memory.
pub fn evaluate(request: &CapabilityRequest) -> Result<CapabilityReport> {
    request.binary.validate()?;
    request.host.validate()?;

    let mut unique_commands = BTreeSet::new();
    for raw_path in &request.commands {
        let path = normalize_command_path(raw_path)?;
        unique_commands.insert(path);
    }

    let mut receipts_by_command: BTreeMap<String, Vec<&QualifyingReceipt>> = BTreeMap::new();
    for receipt in &request.receipts {
        receipt.validate()?;
        let normalized = normalize_command_path(&receipt.command_path)?;
        receipts_by_command
            .entry(normalized)
            .or_default()
            .push(receipt);
    }

    let mut rows = Vec::with_capacity(unique_commands.len());
    for path in &unique_commands {
        let matching = receipts_by_command
            .get(path)
            .map(Vec::as_slice)
            .unwrap_or(&[]);
        rows.push(build_row(
            path.clone(),
            true,
            &request.binary,
            &request.host,
            matching,
        ));
    }

    let query = match &request.query {
        Some(raw_query) => {
            let normalized = normalize_command_path(raw_query)?;
            let row = if let Some(existing) = rows.iter().find(|r| r.path == normalized) {
                existing.clone()
            } else {
                let matching = receipts_by_command
                    .get(&normalized)
                    .map(Vec::as_slice)
                    .unwrap_or(&[]);
                build_row(
                    normalized.clone(),
                    false,
                    &request.binary,
                    &request.host,
                    matching,
                )
            };
            let suggested_commands = if row.available {
                vec![row.path.clone()]
            } else {
                Vec::new()
            };
            Some(QueryResult {
                query: normalized,
                available: row.available,
                suggested_commands,
                row,
            })
        }
        None => None,
    };

    Ok(CapabilityReport {
        schema: CAPABILITY_HELP_SCHEMA_VERSION,
        binary: request.binary.clone(),
        host: request.host.clone(),
        commands: rows,
        query,
        backend_calls: 0,
        live_execution: "not_performed",
    })
}

/// Evaluate the current binary and host with no external receipts loaded.
pub fn evaluate_local_defaults(commands: &[String]) -> Result<CapabilityReport> {
    let request = CapabilityRequest {
        binary: BinaryIdentity::current(),
        host: HostPlatform::current(),
        commands: commands.to_vec(),
        receipts: Vec::new(),
        query: None,
    };
    evaluate(&request)
}

/// Extract sorted top-level subcommand names from a Clap `--help` transcript.
///
/// Restricts parsing to Clap's two-space command column so wrapped 80-column
/// description continuation lines (indented three or more spaces) are never
/// mistaken for compiled commands.
pub fn parse_help_commands(transcript: &str) -> Vec<String> {
    let mut in_commands = false;
    let mut commands = BTreeSet::new();
    for line in transcript.lines() {
        let trimmed = line.trim();
        if trimmed == "Commands:" {
            in_commands = true;
            continue;
        }
        if !in_commands {
            continue;
        }
        if trimmed.is_empty() || !line.starts_with(' ') {
            in_commands = false;
            continue;
        }
        if !line.starts_with("  ") || line.starts_with("   ") {
            continue;
        }
        if let Some(name) = trimmed.split_whitespace().next()
            && name != "help"
            && validate_command_path(name).is_ok()
        {
            commands.insert(name.to_string());
        }
    }
    commands.into_iter().collect()
}

/// Format a human-readable capability summary shared by `capabilities` and `--help`.
pub fn format_long_help(report: &CapabilityReport) -> String {
    let release_label = report.binary.release.as_deref().unwrap_or("source-build");
    let sha_label = report
        .binary
        .runtime_source_sha
        .as_deref()
        .map(|sha| &sha[..sha.len().min(12)])
        .unwrap_or("unstamped");

    let mut lines = vec![format!(
        "Command capability summary (version {}, {}, source {}, host {}/{}):",
        report.binary.package_version, release_label, sha_label, report.host.os, report.host.arch
    )];

    for row in report.commands.iter().filter(|row| !row.path.contains(' ')) {
        let availability = if row.available {
            "runnable"
        } else {
            "unavailable"
        };
        let evidence = row
            .evidence_ref
            .as_deref()
            .or(row.reason.as_deref())
            .unwrap_or("none");
        lines.push(format!(
            "  {:<14} {:<12} {:<11} {:<11} ({})",
            row.path,
            row.maturity.as_str(),
            availability,
            row.qualification.as_str(),
            evidence
        ));
    }

    if let Some(query) = &report.query {
        lines.push(format!(
            "Query '{}': available={}, reason={}",
            query.query,
            query.available,
            query.row.reason.as_deref().unwrap_or("none")
        ));
    }

    lines.join("\n")
}

#[cfg(unix)]
fn open_regular_nofollow(path: &Path) -> Result<File> {
    use std::os::unix::fs::OpenOptionsExt;

    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC | libc::O_NONBLOCK)
        .open(path)
        .context("failed to open regular file without following symlinks")?;
    let meta = file.metadata().context("failed to inspect opened file")?;
    ensure!(meta.is_file(), "path must be a regular file");
    ensure!(
        meta.len() <= MAX_RECEIPTS_BYTES,
        "file exceeds maximum bounded size"
    );
    Ok(file)
}

#[cfg(not(unix))]
fn open_regular_nofollow(path: &Path) -> Result<File> {
    let meta = std::fs::symlink_metadata(path).context("failed to inspect file")?;
    ensure!(
        !meta.file_type().is_symlink() && meta.file_type().is_file(),
        "path must be a regular non-symlink file"
    );
    let file = OpenOptions::new()
        .read(true)
        .open(path)
        .context("failed to open regular file")?;
    let open_meta = file.metadata().context("failed to inspect opened file")?;
    ensure!(open_meta.is_file(), "path must be a regular file");
    ensure!(
        open_meta.len() <= MAX_RECEIPTS_BYTES,
        "file exceeds maximum bounded size"
    );
    Ok(file)
}

fn read_bounded_regular(path: &Path) -> Result<Vec<u8>> {
    let file = open_regular_nofollow(path)?;
    let mut raw = Vec::new();
    file.take(MAX_RECEIPTS_BYTES + 1)
        .read_to_end(&mut raw)
        .context("failed to read bounded file")?;
    ensure!(
        raw.len() as u64 <= MAX_RECEIPTS_BYTES,
        "file exceeds maximum bounded size"
    );
    Ok(raw)
}

/// Load and validate a bounded local receipts JSON file without following a final symlink.
///
/// Receipts files supply only qualification observations; they never set the
/// binary's release tag or manifest digest.
pub fn load_receipts_file(path: &Path) -> Result<Vec<QualifyingReceipt>> {
    let raw = read_bounded_regular(path)?;
    let doc: ReceiptDocument =
        serde_json::from_slice(&raw).context("receipts file must be valid JSON")?;
    ensure!(
        doc.schema == CAPABILITY_HELP_SCHEMA_VERSION,
        "receipts file requires schema 1"
    );
    for receipt in &doc.receipts {
        receipt.validate()?;
    }
    Ok(doc.receipts)
}

/// Load a package `manifest.json` and bind it to this binary's stamped `runtime_source_sha`.
pub fn load_manifest_file(
    path: &Path,
    expected_source_sha: Option<&str>,
) -> Result<LoadedManifest> {
    let Some(binary_sha) = expected_source_sha else {
        bail!("cannot bind a release manifest to an unstamped source build");
    };
    ensure!(
        is_lower_hex(binary_sha, 40),
        "expected_source_sha must be 40 lowercase hex characters"
    );
    let raw = read_bounded_regular(path)?;
    let doc: ReleaseManifestDocument =
        serde_json::from_slice(&raw).context("manifest file must be valid JSON")?;
    ensure!(
        is_lower_hex(&doc.source_sha, 40),
        "manifest source_sha must be 40 lowercase hex characters"
    );
    ensure!(
        doc.source_sha == binary_sha,
        "manifest source_sha does not match binary runtime_source_sha"
    );
    let release = match doc.version {
        Some(tag) => {
            validate_release_tag(&tag, "manifest.version")?;
            Some(tag)
        }
        None => None,
    };
    Ok(LoadedManifest {
        release,
        source_sha: doc.source_sha,
        manifest_sha256: sha256_hex(&raw),
    })
}

/// Check a command path before invoking any backend closure.
///
/// If the command is unavailable on this binary or host, the backend closure is
/// never called (`backend_calls == 0`, `live_execution == "not_performed"`).
pub fn dispatch_checked<T, F>(
    request: &CapabilityRequest,
    backend: F,
) -> Result<(CapabilityReport, Option<T>)>
where
    F: FnOnce(&CapabilityRow) -> Result<T>,
{
    let mut report = evaluate(request)?;
    let Some(query) = &report.query else {
        bail!("dispatch_checked requires a queried command path");
    };
    if !query.available {
        return Ok((report, None));
    }
    let output = backend(&query.row)?;
    report.backend_calls = 1;
    report.live_execution = "dispatched";
    Ok((report, Some(output)))
}
