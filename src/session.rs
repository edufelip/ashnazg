//! Local session authority with private proofs, expiry and generation fences.

use std::collections::{HashMap, HashSet};
use std::ffi::{CStr, CString};
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::net::SocketAddr;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use anyhow::{Context, Result, bail, ensure};
use clap::{Args, Subcommand, ValueEnum};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use subtle::ConstantTimeEq;
use thiserror::Error;

use crate::action_scope::{Action, ActionScope, Profile};

#[cfg(unix)]
use std::os::fd::{AsRawFd, FromRawFd, RawFd};
#[cfg(unix)]
use std::os::unix::ffi::OsStrExt;
#[cfg(unix)]
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt};

const SCHEMA: u32 = 1;
// A scoped lease deliberately uses a different record schema. An older
// Ashnazg binary accepts only SCHEMA and must refuse to open a scoped lease
// instead of silently dropping its permissions.
const SCOPED_SCHEMA: u32 = 2;
const DEFAULT_TTL_SECONDS: u64 = 300;
const MAX_TTL_SECONDS: u64 = 7 * 24 * 60 * 60;
const RANDOM_BYTES: usize = 32;
const SESSION_ID_BYTES: usize = 16;
// Change the number whenever a record that was valid to skip no longer is.
const RELEASED_INDEX_HEADER: &str = "ashnazg-released-index 1";
const RELEASED_INDEX_MAX_BYTES: u64 = 64 * 1024 * 1024;
const RELEASED_INDEX_MIN_BATCH: usize = 64;

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize, ValueEnum)]
#[serde(rename_all = "kebab-case")]
pub enum Backend {
    Redroid,
    #[value(name = "android-vm")]
    #[serde(rename = "android-vm")]
    AndroidVm,
    Adb,
    Avd,
    #[value(name = "google-apksim")]
    #[serde(rename = "google-apksim")]
    GoogleApkSim,
    #[value(name = "aglose-apksim")]
    #[serde(rename = "aglose-apksim")]
    AgloseApkSim,
    X86sim,
    Darling,
    #[value(name = "apple-sim")]
    #[serde(rename = "apple-sim")]
    AppleSim,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize, ValueEnum)]
#[serde(rename_all = "kebab-case")]
pub enum SessionMode {
    Fresh,
    Retained,
    Quickboot,
    Pool,
    Relaunch,
    Reuse,
    Interactive,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize, ValueEnum)]
#[serde(rename_all = "kebab-case")]
pub enum ClientKind {
    Mcp,
    Cli,
    Test,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LeaseState {
    Active,
    Draining,
    Released,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize, ValueEnum)]
#[serde(rename_all = "kebab-case")]
pub enum Operation {
    Input,
    Install,
    Launch,
    Screenshot,
    Tree,
    Endpoint,
    Cleanup,
    Shutdown,
    Start,
    Stop,
    Assert,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize, ValueEnum)]
#[serde(rename_all = "kebab-case")]
pub enum CleanupTarget {
    Credentials,
    #[value(name = "app-data")]
    #[serde(rename = "app-data")]
    AppData,
    #[value(name = "process-group")]
    #[serde(rename = "process-group")]
    ProcessGroup,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct SessionRequest {
    pub worktree: PathBuf,
    pub owner_id: String,
    pub backend: Backend,
    pub mode: SessionMode,
    pub client_kind: ClientKind,
    pub ttl_seconds: u64,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct BoundEndpoint {
    pub name: String,
    pub address: String,
}

/// Private development roots owned by one lease.
///
/// These paths are deliberately derived from the opaque session directory;
/// callers must not derive them from a worktree, branch name, PID, or a
/// friendly device label.  The authority creates and validates the roots
/// before a backend is allowed to stage an app, start Metro, or publish a
/// mock/reverse endpoint.
#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SessionDataRoots {
    pub app: PathBuf,
    pub metro: PathBuf,
    pub mock: PathBuf,
    pub reverse: PathBuf,
    pub evidence: PathBuf,
}

impl SessionDataRoots {
    fn from_session_root(root: &Path) -> Self {
        Self {
            app: root.join("app"),
            metro: root.join("metro"),
            mock: root.join("mock"),
            reverse: root.join("reverse"),
            evidence: root.join("evidence"),
        }
    }

    fn paths(&self) -> [&Path; 5] {
        [
            &self.app,
            &self.metro,
            &self.mock,
            &self.reverse,
            &self.evidence,
        ]
    }

    fn ensure_private(&self) -> Result<()> {
        for path in self.paths() {
            ensure_private_dir(path)?;
        }
        Ok(())
    }
}

/// Safe app identity metadata.  It contains no credentials and is persisted
/// separately from the lease proof so a branch/build mismatch can fail closed
/// without exposing the proof or a mock token.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct BundleIdentity {
    pub bundle_id: String,
    pub digest: String,
}

/// Evidence supplied by an independent teardown verifier before an abandoned
/// lease or admission slot may be released. It contains only synthetic
/// identity and disposal facts; credentials, tokens and arbitrary paths are
/// deliberately not part of this record.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DisposalEvidence {
    pub schema: u32,
    pub reservation_id: String,
    pub session_id: String,
    pub generation: u64,
    pub owner_id: String,
    pub owner_pid: u32,
    pub owner_start_time: u64,
    pub verified_by: String,
    pub backend_disposed: bool,
    pub endpoints_closed: bool,
    pub credentials_reset: bool,
    pub process_group_empty: bool,
}

#[derive(Clone, Eq, PartialEq, Serialize)]
pub struct LeaseFence {
    pub session_id: String,
    pub generation: u64,
    pub owner_id: String,
    #[serde(skip)]
    proof: Vec<u8>,
}

impl std::fmt::Debug for LeaseFence {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter
            .debug_struct("LeaseFence")
            .field("session_id", &self.session_id)
            .field("generation", &self.generation)
            .field("owner_id", &self.owner_id)
            .finish()
    }
}

impl LeaseFence {
    fn with_proof(session_id: String, generation: u64, owner_id: String, proof: Vec<u8>) -> Self {
        Self {
            session_id,
            generation,
            owner_id,
            proof,
        }
    }

    pub fn public(&self) -> Self {
        Self::with_proof(
            self.session_id.clone(),
            self.generation,
            self.owner_id.clone(),
            Vec::new(),
        )
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct SessionHandle {
    #[serde(flatten)]
    pub fence: LeaseFence,
    pub backend: Backend,
    pub mode: SessionMode,
    pub client_kind: ClientKind,
    pub state: LeaseState,
    pub expires_at: String,
    pub endpoints: Vec<BoundEndpoint>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub app_identity: Option<BundleIdentity>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub action_scope: Option<ActionScope>,
    #[serde(skip_serializing)]
    pub root: PathBuf,
    #[serde(skip_serializing)]
    pub worktree: PathBuf,
}

impl SessionHandle {
    /// Persist the in-memory proof to a caller-selected new 0600 file.
    pub fn write_proof(&self, path: &Path) -> Result<()> {
        write_new_private(path, &self.fence.proof)
    }

    /// Return the paths reserved for this session's app and development
    /// services.  The paths are derived only from the opaque lease root.
    pub fn data_roots(&self) -> SessionDataRoots {
        SessionDataRoots::from_session_root(&self.root)
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct SessionSnapshot {
    pub session_id: String,
    pub generation: u64,
    pub owner_id: String,
    pub backend: Backend,
    pub mode: SessionMode,
    pub client_kind: ClientKind,
    pub state: LeaseState,
    pub expires_at: String,
    pub endpoints: Vec<BoundEndpoint>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub app_identity: Option<BundleIdentity>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub action_scope: Option<ActionScope>,
}

#[derive(Debug, Error)]
pub enum LeaseError {
    #[error("owner_already_active")]
    OwnerAlreadyActive,
    #[error("stale_generation")]
    StaleGeneration,
    #[error("owner_mismatch")]
    OwnerMismatch,
    #[error("invalid_proof")]
    InvalidProof,
    #[error("draining")]
    Draining,
    #[error("expired")]
    Expired,
    #[error("released")]
    Released,
    #[error("owner_still_alive")]
    OwnerStillAlive,
    #[error("lease_not_expired")]
    LeaseNotExpired,
    #[error("backend_not_drained")]
    BackendNotDrained,
    #[error("operation_in_progress")]
    OperationInProgress,
    #[error("unknown session: {0}")]
    UnknownSession(String),
}

fn lease_error(error: LeaseError) -> anyhow::Error {
    anyhow::Error::new(error)
}

#[derive(Clone, Debug, Serialize, Deserialize)]
struct OwnerBinding {
    pid: u32,
    start_time: u64,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
struct LeaseRecord {
    schema: u32,
    session_id: String,
    generation: u64,
    worktree: PathBuf,
    owner_id: String,
    backend: Backend,
    mode: SessionMode,
    client_kind: ClientKind,
    state: LeaseState,
    expires_at_ms: u64,
    endpoints: Vec<BoundEndpoint>,
    owner_binding: OwnerBinding,
    proof_sha256: String,
    drained: bool,
    #[serde(default)]
    app_identity: Option<BundleIdentity>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    action_scope: Option<ActionScope>,
    #[serde(default)]
    runtime_identity: Option<String>,
    #[serde(default)]
    revoke_operations: bool,
}

impl LeaseRecord {
    fn root(&self, authority: &LeaseAuthority) -> PathBuf {
        authority.sessions_root().join(&self.session_id)
    }
}

#[derive(Clone, Debug)]
pub struct LeaseAuthority {
    state_root: PathBuf,
}

impl LeaseAuthority {
    pub fn for_test(state_root: impl Into<PathBuf>) -> Self {
        Self {
            state_root: state_root.into(),
        }
    }

    pub fn from_user_state() -> Result<Self> {
        let root = if let Some(path) = std::env::var_os("ASHNAZG_STATE_ROOT") {
            ensure!(!path.is_empty(), "ASHNAZG_STATE_ROOT must not be empty");
            PathBuf::from(path)
        } else if let Some(path) = std::env::var_os("XDG_STATE_HOME") {
            ensure!(!path.is_empty(), "XDG_STATE_HOME must not be empty");
            PathBuf::from(path).join("ashnazg")
        } else {
            let home = std::env::var_os("HOME").context("HOME is required for session state")?;
            ensure!(!home.is_empty(), "HOME must not be empty");
            PathBuf::from(home).join(".local/state/ashnazg")
        };
        Ok(Self::for_test(root))
    }

    pub fn state_root(&self) -> &Path {
        &self.state_root
    }

    fn sessions_root(&self) -> PathBuf {
        self.state_root.join("sessions")
    }

    fn lock_exclusive(&self) -> Result<AuthorityLock> {
        ensure_private_dir(&self.state_root)?;
        let sessions = self.sessions_root();
        ensure_private_dir(&sessions)?;
        let path = self.state_root.join("sessions.lock");
        let file = open_private_file(&path, true, false)
            .with_context(|| format!("cannot open session registry lock {}", path.display()))?;
        AuthorityLock::new(file)
    }

    pub fn acquire(&self, request: SessionRequest) -> Result<SessionHandle> {
        self.acquire_with_binding(request, current_process_binding(), None)
    }

    /// Reserve a lease whose action permissions are persisted with the
    /// owner-bound record. Scoped leases are only supported by the ADB
    /// backend, where the acting side can verify the foreground package.
    pub fn acquire_scoped(
        &self,
        request: SessionRequest,
        action_scope: ActionScope,
    ) -> Result<SessionHandle> {
        self.acquire_with_binding(request, current_process_binding(), Some(action_scope))
    }

    /// Reserve a lease for a still-running supervisor process.  The PID is
    /// resolved to a PID plus process-start identity before it is persisted;
    /// a later PID reuse therefore cannot satisfy recovery.
    pub fn acquire_for_pid(
        &self,
        request: SessionRequest,
        owner_pid: u32,
    ) -> Result<SessionHandle> {
        let binding = process_binding_for_pid(owner_pid)?;
        self.acquire_with_binding(request, binding, None)
    }

    /// Reserve a scoped lease for a still-running supervisor process.
    pub fn acquire_scoped_for_pid(
        &self,
        request: SessionRequest,
        action_scope: ActionScope,
        owner_pid: u32,
    ) -> Result<SessionHandle> {
        let binding = process_binding_for_pid(owner_pid)?;
        self.acquire_with_binding(request, binding, Some(action_scope))
    }

    fn acquire_with_binding(
        &self,
        request: SessionRequest,
        owner_binding: OwnerBinding,
        action_scope: Option<ActionScope>,
    ) -> Result<SessionHandle> {
        let worktree = canonical_private_worktree(&request.worktree)?;
        validate_owner_id(&request.owner_id)?;
        validate_ttl(request.ttl_seconds)?;
        if let Some(scope) = &action_scope {
            validate_action_scope(request.backend, request.mode, scope)?;
            if scope.profile() == Profile::Attended {
                ensure!(
                    attended_owner_alive(&owner_binding),
                    "attended action scope owner is not alive"
                );
            }
        }
        let _lock = self.lock_exclusive()?;
        for record in self.read_unreleased_records_locked()? {
            if record.state != LeaseState::Released
                && record.worktree == worktree
                && record.owner_id == request.owner_id
            {
                return Err(lease_error(LeaseError::OwnerAlreadyActive));
            }
        }
        let (session_id, _session_root) = self.create_session_root()?;
        let proof = random_bytes(RANDOM_BYTES)?;
        let record = LeaseRecord {
            schema: if action_scope.is_some() {
                SCOPED_SCHEMA
            } else {
                SCHEMA
            },
            session_id,
            generation: 1,
            worktree,
            owner_id: request.owner_id,
            backend: request.backend,
            mode: request.mode,
            client_kind: request.client_kind,
            state: LeaseState::Active,
            expires_at_ms: now_ms().saturating_add(request.ttl_seconds.saturating_mul(1000)),
            endpoints: Vec::new(),
            owner_binding,
            proof_sha256: digest_hex(&proof),
            drained: true,
            app_identity: None,
            action_scope,
            runtime_identity: None,
            revoke_operations: false,
        };
        self.write_record_locked(&record)?;
        self.handle_from_record(&record, &proof)
    }

    fn create_session_root(&self) -> Result<(String, PathBuf)> {
        for _ in 0..16 {
            let session_id = random_hex(SESSION_ID_BYTES)?;
            validate_session_id(&session_id)?;
            let root = self.sessions_root().join(&session_id);
            match create_private_dir(&root) {
                Ok(()) => {
                    for name in [
                        "root",
                        "credentials",
                        "metro",
                        "mock",
                        "reverse",
                        "evidence",
                        "app",
                    ] {
                        let child = root.join(name);
                        create_private_dir(&child).with_context(|| {
                            format!("cannot create session directory {}", child.display())
                        })?;
                    }
                    let _ = open_private_file(&root.join("lease.lock"), true, false)?;
                    let _ = open_private_file(&root.join("operations.lock"), true, false)?;
                    return Ok((session_id, root));
                }
                Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => continue,
                Err(error) => {
                    return Err(error)
                        .with_context(|| format!("cannot create session root {}", root.display()));
                }
            }
        }
        bail!("could not allocate an opaque session identity")
    }

    fn read_records_locked(&self) -> Result<Vec<LeaseRecord>> {
        self.scan_records_locked(|_| false)
    }

    /// Records that can still conflict with another lease.
    ///
    /// Released sessions are kept for their owner, so their number only grows.
    /// The released index remembers which record files held a released lease
    /// and the stamp each file had. A record is skipped only while its file
    /// still has that stamp. Any later write, whoever made it, changes the
    /// stamp and the record is read again. The index is therefore only a cache:
    /// losing or damaging it costs time and never hides a lease.
    fn read_unreleased_records_locked(&self) -> Result<Vec<LeaseRecord>> {
        let index = self.read_released_index().unwrap_or_default();
        let known: HashMap<&str, &str> = index
            .lines()
            .skip(1)
            .filter_map(|line| line.split_once(' '))
            .collect();
        let sessions = if known.is_empty() {
            None
        } else {
            Some(File::open(self.sessions_root())?)
        };
        let mut skipped = Vec::new();
        let mut stamps = HashMap::new();
        let mut records = self.scan_records_locked(|entry| {
            let name = entry.file_name();
            let Some(session_id) = name.to_str() else {
                return false;
            };
            if let Some(sessions) = &sessions
                && let Some((id, stamp)) = known.get_key_value(session_id)
                && RecordStamp::parse(stamp)
                    .is_some_and(|stamp| stamp.is_current(sessions, session_id))
            {
                skipped.push((*id, *stamp));
                return true;
            }
            // Taken before the record is read, so that it is never too new.
            if let Some(stamp) = RecordStamp::settled(&entry.path().join("lease.json")) {
                stamps.insert(session_id.to_owned(), stamp.to_string());
            }
            false
        })?;
        records.retain(|record| {
            if record.state != LeaseState::Released {
                stamps.remove(&record.session_id);
                return true;
            }
            false
        });
        // Rewriting costs time in proportion to the index, so wait for a batch.
        if stamps.len() >= RELEASED_INDEX_MIN_BATCH.max(skipped.len() / 64) {
            let mut text = format!("{RELEASED_INDEX_HEADER}\n");
            let fresh = stamps.iter().map(|(id, stamp)| (&**id, &**stamp));
            for (session_id, stamp) in skipped.into_iter().chain(fresh) {
                text.extend([session_id, " ", stamp, "\n"]);
            }
            let _ = self.write_released_index(&text);
        }
        Ok(records)
    }

    fn read_released_index(&self) -> Result<String> {
        let mut options = OpenOptions::new();
        options.read(true);
        #[cfg(unix)]
        options.custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC | libc::O_NONBLOCK);
        let file = options.open(self.state_root.join("released.index"))?;
        let metadata = file.metadata()?;
        ensure_private_metadata(&metadata, false)?;
        ensure!(
            metadata.len() <= RELEASED_INDEX_MAX_BYTES,
            "released index is too large"
        );
        let mut text = String::new();
        file.take(RELEASED_INDEX_MAX_BYTES)
            .read_to_string(&mut text)?;
        ensure!(
            text.lines().next() == Some(RELEASED_INDEX_HEADER),
            "unsupported released index"
        );
        Ok(text)
    }

    /// Replace the index as a whole. It is not synced: after a power loss a
    /// damaged index matches no record file and is built again.
    fn write_released_index(&self, text: &str) -> Result<()> {
        ensure!(
            text.len() as u64 <= RELEASED_INDEX_MAX_BYTES,
            "released index is too large"
        );
        let temporary = self.state_root.join("released.index.tmp");
        let _ = fs::remove_file(&temporary);
        let written = create_private(&temporary).and_then(|mut file| {
            file.write_all(text.as_bytes())?;
            fs::rename(&temporary, self.state_root.join("released.index"))?;
            Ok(())
        });
        if written.is_err() {
            let _ = fs::remove_file(&temporary);
        }
        written
    }

    /// Read the record of every session that `skip` does not accept.
    fn scan_records_locked(
        &self,
        mut skip: impl FnMut(&fs::DirEntry) -> bool,
    ) -> Result<Vec<LeaseRecord>> {
        let mut records = Vec::new();
        for entry in fs::read_dir(self.sessions_root())? {
            let entry = entry?;
            if skip(&entry) {
                continue;
            }
            let path = entry.path();
            let metadata = fs::symlink_metadata(&path)?;
            ensure!(
                metadata.file_type().is_dir(),
                "session registry contains a non-directory entry"
            );
            ensure_private_metadata(&metadata, true)?;
            validate_session_id(
                path.file_name()
                    .and_then(|name| name.to_str())
                    .context("session directory has a non-UTF-8 name")?,
            )?;
            // An acquire interrupted before it wrote its record owns nothing.
            // One such directory must not block every other session.
            match fs::symlink_metadata(path.join("lease.json")) {
                Err(error) if error.kind() == io::ErrorKind::NotFound => continue,
                _ => records.push(self.read_record_path(&path)?),
            }
        }
        Ok(records)
    }

    fn read_record(&self, session_id: &str) -> Result<LeaseRecord> {
        validate_session_id(session_id)?;
        let root = self.sessions_root().join(session_id);
        let metadata = fs::symlink_metadata(&root).map_err(|error| match error.kind() {
            std::io::ErrorKind::NotFound => {
                lease_error(LeaseError::UnknownSession(session_id.to_owned()))
            }
            _ => error.into(),
        })?;
        ensure!(
            metadata.file_type().is_dir(),
            "session root is not a directory"
        );
        ensure_private_metadata(&metadata, true)?;
        self.read_record_path(&root)
    }

    fn read_record_path(&self, root: &Path) -> Result<LeaseRecord> {
        #[cfg(test)]
        tests::RECORD_READS.with(|reads| reads.set(reads.get() + 1));
        let path = root.join("lease.json");
        let metadata = fs::symlink_metadata(&path)?;
        ensure!(
            metadata.file_type().is_file(),
            "lease record is not a regular file"
        );
        ensure_private_metadata(&metadata, false)?;
        let record: LeaseRecord = serde_json::from_slice(&fs::read(&path)?)?;
        match record.schema {
            SCHEMA => ensure!(
                record.action_scope.is_none(),
                "legacy lease record cannot contain an action scope"
            ),
            SCOPED_SCHEMA => {
                let scope = record
                    .action_scope
                    .as_ref()
                    .context("scoped lease record is missing its action scope")?;
                validate_action_scope(record.backend, record.mode, scope)?;
            }
            _ => bail!("unsupported lease record schema"),
        }
        ensure!(record.generation > 0, "lease generation must be positive");
        ensure!(
            record.session_id
                == root
                    .file_name()
                    .and_then(|name| name.to_str())
                    .unwrap_or_default(),
            "lease identity mismatch"
        );
        Ok(record)
    }

    fn handle_from_record(&self, record: &LeaseRecord, proof: &[u8]) -> Result<SessionHandle> {
        ensure!(
            proof.len() == RANDOM_BYTES,
            "session proof has an invalid length"
        );
        ensure!(
            digest_hex(proof) == record.proof_sha256,
            "session proof digest mismatch"
        );
        Ok(SessionHandle {
            fence: LeaseFence::with_proof(
                record.session_id.clone(),
                record.generation,
                record.owner_id.clone(),
                proof.to_vec(),
            ),
            backend: record.backend,
            mode: record.mode,
            client_kind: record.client_kind,
            state: record.state,
            expires_at: utc_from_ms(record.expires_at_ms),
            endpoints: record.endpoints.clone(),
            app_identity: record.app_identity.clone(),
            action_scope: record.action_scope.clone(),
            root: record.root(self),
            worktree: record.worktree.clone(),
        })
    }

    fn snapshot_from_record(&self, record: &LeaseRecord) -> SessionSnapshot {
        SessionSnapshot {
            session_id: record.session_id.clone(),
            generation: record.generation,
            owner_id: record.owner_id.clone(),
            backend: record.backend,
            mode: record.mode,
            client_kind: record.client_kind,
            state: record.state,
            expires_at: utc_from_ms(record.expires_at_ms),
            endpoints: record.endpoints.clone(),
            app_identity: record.app_identity.clone(),
            action_scope: record.action_scope.clone(),
        }
    }

    fn write_record_locked(&self, record: &LeaseRecord) -> Result<()> {
        let bytes = serde_json::to_vec_pretty(record)?;
        atomic_private_write(&record.root(self).join("lease.json"), &bytes)
    }

    fn check_record(
        &self,
        record: &LeaseRecord,
        fence: &LeaseFence,
        allow_draining: bool,
    ) -> Result<()> {
        self.check_fence_identity(record, fence, allow_draining)?;
        if record.expires_at_ms <= now_ms() {
            return Err(lease_error(LeaseError::Expired));
        }
        Ok(())
    }

    fn check_fence_identity(
        &self,
        record: &LeaseRecord,
        fence: &LeaseFence,
        allow_draining: bool,
    ) -> Result<()> {
        if record.session_id != fence.session_id {
            return Err(lease_error(LeaseError::UnknownSession(
                fence.session_id.clone(),
            )));
        }
        if record.generation != fence.generation {
            return Err(lease_error(LeaseError::StaleGeneration));
        }
        if record.owner_id != fence.owner_id {
            return Err(lease_error(LeaseError::OwnerMismatch));
        }
        match record.state {
            LeaseState::Released => return Err(lease_error(LeaseError::Released)),
            LeaseState::Draining if !allow_draining => {
                return Err(lease_error(LeaseError::Draining));
            }
            LeaseState::Active | LeaseState::Draining => {}
        }
        let digest = digest_hex(&fence.proof);
        if fence.proof.len() != RANDOM_BYTES
            || digest
                .as_bytes()
                .ct_eq(record.proof_sha256.as_bytes())
                .unwrap_u8()
                != 1
        {
            return Err(lease_error(LeaseError::InvalidProof));
        }
        Ok(())
    }

    fn check_locked(&self, fence: &LeaseFence, allow_draining: bool) -> Result<LeaseRecord> {
        let record = self.read_record(&fence.session_id)?;
        self.check_record(&record, fence, allow_draining)?;
        Ok(record)
    }

    /// Teardown stays available to the holder of the current generation after
    /// the lease expires. Expiry only stops new work: refusing cleanup as well
    /// would strand the backend and its published endpoints. A recovered lease
    /// has a new generation, so its previous holder still fails here.
    fn check_teardown_locked(&self, fence: &LeaseFence) -> Result<LeaseRecord> {
        let record = self.read_record(&fence.session_id)?;
        self.check_fence_identity(&record, fence, true)?;
        Ok(record)
    }

    /// Return the lease to its authenticated holder for teardown only.
    pub fn assert_teardown(&self, fence: &LeaseFence) -> Result<SessionHandle> {
        let _lock = self.lock_exclusive()?;
        let record = self.check_teardown_locked(fence)?;
        self.handle_from_record(&record, &fence.proof)
    }

    pub fn assert_current(
        &self,
        fence: &LeaseFence,
        operation: Operation,
    ) -> Result<SessionHandle> {
        let _lock = self.lock_exclusive()?;
        let record = self.check_locked(fence, false)?;
        assert_operation_not_scope_bypass(record.action_scope.as_ref(), operation)?;
        self.handle_from_record(&record, &fence.proof)
    }

    pub fn authenticate(
        &self,
        session_id: &str,
        generation: u64,
        owner_id: &str,
        proof: &[u8],
    ) -> Result<LeaseFence> {
        validate_session_id(session_id)?;
        validate_owner_id(owner_id)?;
        ensure!(
            proof.len() == RANDOM_BYTES,
            "session proof has an invalid length"
        );
        let _lock = self.lock_exclusive()?;
        let record = self.read_record(session_id)?;
        if record.generation != generation {
            return Err(lease_error(LeaseError::StaleGeneration));
        }
        if record.owner_id != owner_id {
            return Err(lease_error(LeaseError::OwnerMismatch));
        }
        let digest = digest_hex(proof);
        if digest
            .as_bytes()
            .ct_eq(record.proof_sha256.as_bytes())
            .unwrap_u8()
            != 1
        {
            return Err(lease_error(LeaseError::InvalidProof));
        }
        Ok(LeaseFence::with_proof(
            session_id.to_owned(),
            generation,
            owner_id.to_owned(),
            proof.to_vec(),
        ))
    }

    pub fn begin_operation(
        &self,
        fence: &LeaseFence,
        operation: Operation,
    ) -> Result<OperationGuard> {
        self.begin_guard(fence, operation, false)
    }

    /// Pin a teardown operation. Unlike `begin_operation`, this also accepts
    /// an expired or draining lease from its authenticated holder.
    pub fn begin_teardown(&self, fence: &LeaseFence) -> Result<OperationGuard> {
        self.begin_guard(fence, Operation::Cleanup, true)
    }

    fn begin_guard(
        &self,
        fence: &LeaseFence,
        operation: Operation,
        teardown: bool,
    ) -> Result<OperationGuard> {
        let permit = {
            let _lock = self.lock_exclusive()?;
            let record = if teardown {
                self.check_teardown_locked(fence)?
            } else {
                self.check_locked(fence, false)?
            };
            // The registry lock serializes the state check and admission of
            // this shared permit. Never wait for a permit while holding it:
            // the permit's owner may need the registry to finish.
            KernelPermit::try_acquire(&record.root(self), false)?
                .ok_or_else(|| lease_error(LeaseError::OperationInProgress))?
        };
        Ok(OperationGuard {
            authority: self.clone(),
            fence: fence.clone(),
            operation,
            teardown,
            _permit: permit,
        })
    }

    pub fn status(&self, session_id: &str) -> Result<SessionSnapshot> {
        let _lock = self.lock_exclusive()?;
        let record = self.read_record(session_id)?;
        Ok(self.snapshot_from_record(&record))
    }

    pub fn list(&self) -> Result<Vec<SessionSnapshot>> {
        let _lock = self.lock_exclusive()?;
        let mut records = self.read_records_locked()?;
        records.sort_by(|left, right| left.session_id.cmp(&right.session_id));
        Ok(records
            .iter()
            .map(|record| self.snapshot_from_record(record))
            .collect())
    }

    pub fn renew(&self, fence: &LeaseFence, ttl_seconds: u64) -> Result<SessionHandle> {
        validate_ttl(ttl_seconds)?;
        let _lock = self.lock_exclusive()?;
        let mut record = self.check_locked(fence, false)?;
        record.expires_at_ms = now_ms().saturating_add(ttl_seconds.saturating_mul(1000));
        self.write_record_locked(&record)?;
        self.handle_from_record(&record, &fence.proof)
    }

    /// Register the possibility of live resources before the first side effect.
    /// A crashed owner can no longer recover this generation as a clean lease.
    pub fn mark_attached(&self, fence: &LeaseFence) -> Result<SessionHandle> {
        let _lock = self.lock_exclusive()?;
        let mut record = self.check_locked(fence, false)?;
        if record.drained {
            record.drained = false;
            self.write_record_locked(&record)?;
        }
        self.handle_from_record(&record, &fence.proof)
    }

    /// Undo `mark_attached` once the backend is verifiably gone while its lease
    /// lives on. The holder may attach again, or drain and release.
    ///
    /// `still_held` lists the addresses this lease keeps in its backend. It runs
    /// while no operation is admitted, so an attach in flight has either
    /// recorded its resources or not started. The endpoint at `freed` is dropped
    /// unless it is listed, because another lease may already use it. The lease
    /// is detached, and this returns `true`, only when nothing remains.
    pub fn mark_detached(
        &self,
        fence: &LeaseFence,
        freed: Option<&str>,
        still_held: impl FnOnce() -> Result<Vec<String>>,
    ) -> Result<bool> {
        let root = {
            let _lock = self.lock_exclusive()?;
            self.check_teardown_locked(fence)?.root(self)
        };
        let _permit = KernelPermit::acquire(&root, true)?;
        let held = still_held()?;
        let _lock = self.lock_exclusive()?;
        let mut record = self.check_teardown_locked(fence)?;
        record.endpoints.retain(|endpoint| {
            Some(endpoint.address.as_str()) != freed || held.contains(&endpoint.address)
        });
        let detached = held.is_empty() && record.endpoints.is_empty();
        if detached {
            record.drained = true;
        }
        self.write_record_locked(&record)?;
        Ok(detached)
    }

    /// Return and validate all development roots for the current generation.
    /// This is the narrow boundary used by Metro, mock, reverse, and app
    /// staging adapters; none of them should derive a sibling path directly.
    pub fn session_data_roots(&self, fence: &LeaseFence) -> Result<SessionDataRoots> {
        let guard = self.begin_operation(fence, Operation::Start)?;
        let roots = guard.check()?.data_roots();
        roots.ensure_private()?;
        guard.check()?;
        Ok(roots)
    }

    /// Return the pinned app identity for this active lease, if one exists.
    /// The on-disk marker is checked every time so a replacement marker cannot
    /// be adopted merely because the lease record still contains the original
    /// value.
    pub fn bundle_identity(&self, fence: &LeaseFence) -> Result<Option<BundleIdentity>> {
        let _lock = self.lock_exclusive()?;
        let record = self.check_locked(fence, false)?;
        let Some(identity) = &record.app_identity else {
            return Ok(None);
        };
        let marker = read_bundle_identity_marker(&record.root(self).join("app/identity.json"))?;
        ensure!(
            &marker == identity,
            "bundle identity marker differs from the lease plan"
        );
        Ok(Some(identity.clone()))
    }

    /// Return the recorded PID plus process-start identity without exposing
    /// either value through the serialized handle.
    pub fn owner_binding(&self, fence: &LeaseFence) -> Result<(u32, u64)> {
        let _lock = self.lock_exclusive()?;
        let record = self.check_locked(fence, false)?;
        Ok((record.owner_binding.pid, record.owner_binding.start_time))
    }

    /// Bind the selected app/bundle identity to this session epoch.  Reusing
    /// one lease for a different branch or bundle is refused without changing
    /// the original identity record.
    pub fn bind_bundle_identity(
        &self,
        fence: &LeaseFence,
        bundle_id: &str,
        digest: &str,
    ) -> Result<SessionHandle> {
        validate_bundle_id(bundle_id)?;
        validate_digest(digest)?;
        let guard = self.begin_operation(fence, Operation::Install)?;
        let handle = guard.check()?;
        if let Some(scope) = &handle.action_scope {
            ensure!(
                scope.permits_package(bundle_id),
                "bundle identity is outside the action scope"
            );
        }
        let roots = handle.data_roots();
        roots.ensure_private()?;
        let identity = BundleIdentity {
            bundle_id: bundle_id.to_owned(),
            digest: digest.to_owned(),
        };
        let marker = roots.app.join("identity.json");
        let _lock = self.lock_exclusive()?;
        let mut record = self.check_locked(fence, false)?;
        if let Some(existing) = &record.app_identity {
            let on_disk = read_bundle_identity_marker(&marker)?;
            ensure!(
                existing == &identity && &on_disk == existing,
                "bundle identity differs from the session plan"
            );
        } else {
            ensure!(
                matches!(
                    fs::symlink_metadata(&marker),
                    Err(error) if error.kind() == std::io::ErrorKind::NotFound
                ),
                "bundle identity marker already exists"
            );
            record.app_identity = Some(identity.clone());
            atomic_private_write(&marker, &serde_json::to_vec_pretty(&identity)?)?;
            self.write_record_locked(&record)?;
        }
        drop(_lock);
        guard.check()
    }

    /// Verify the observed bundle label against both the declared session
    /// identity and the caller's expected identity before a launch.
    pub fn assert_bundle_identity(
        &self,
        fence: &LeaseFence,
        expected_bundle_id: &str,
        observed_bundle_id: &str,
    ) -> Result<SessionHandle> {
        validate_bundle_id(expected_bundle_id)?;
        validate_bundle_id(observed_bundle_id)?;
        let guard = self.begin_operation(fence, Operation::Launch)?;
        let _lock = self.lock_exclusive()?;
        let record = self.check_locked(fence, false)?;
        let identity = record
            .app_identity
            .as_ref()
            .context("bundle identity has not been bound")?;
        let on_disk = read_bundle_identity_marker(&record.root(self).join("app/identity.json"))?;
        ensure!(
            identity == &on_disk
                && identity.bundle_id == expected_bundle_id
                && observed_bundle_id == expected_bundle_id,
            "bundle identity differs from the session plan"
        );
        drop(_lock);
        guard.check()
    }

    /// Remove only the current lease's helper credential while retaining an
    /// active session.  This is the reset primitive used before publishing a
    /// replacement credential; it never follows a symlink or removes a
    /// replacement inode.
    pub fn reset_credentials(&self, fence: &LeaseFence) -> Result<SessionHandle> {
        let guard = self.begin_operation(fence, Operation::Cleanup)?;
        let handle = guard.check()?;
        remove_owned_file_pinned(&handle.root.join("credentials/agent.json"))?;
        guard.check()
    }

    /// Reconcile one abandoned lease after an independent verifier has proved
    /// complete disposal. This is intentionally targeted: it never scans or
    /// mutates sibling leases, refuses a live or PID-reused owner, and leaves
    /// the record unchanged on any evidence mismatch.
    pub fn reconcile_abandoned(&self, evidence: &DisposalEvidence) -> Result<SessionSnapshot> {
        validate_disposal_evidence(evidence)?;
        let root = {
            let _lock = self.lock_exclusive()?;
            let record = self.read_record(&evidence.session_id)?;
            validate_disposal_record(&record, evidence)?;
            ensure!(
                matches!(
                    owner_process_status(&record.owner_binding),
                    OwnerProcessStatus::Dead
                ),
                "owner process is live, reused, or unavailable"
            );
            if record.state == LeaseState::Released {
                return Ok(self.snapshot_from_record(&record));
            }
            record.root(self)
        };
        let _permit = KernelPermit::acquire(&root, true)?;
        let _lock = self.lock_exclusive()?;
        let mut record = self.read_record(&evidence.session_id)?;
        validate_disposal_record(&record, evidence)?;
        ensure!(
            matches!(
                owner_process_status(&record.owner_binding),
                OwnerProcessStatus::Dead
            ),
            "owner process is live, reused, or unavailable"
        );
        if record.state == LeaseState::Released {
            return Ok(self.snapshot_from_record(&record));
        }
        record.endpoints.clear();
        record.drained = true;
        record.state = LeaseState::Released;
        record.revoke_operations = false;
        self.write_record_locked(&record)?;
        Ok(self.snapshot_from_record(&record))
    }

    /// Keep each binding open for the whole handoff. Callers supply the
    /// listener to the service instead of selecting a port and rebinding it.
    pub fn reserve_endpoints(
        &self,
        fence: &LeaseFence,
        names: &[&str],
    ) -> Result<std::collections::BTreeMap<String, std::net::TcpListener>> {
        ensure!((1..=16).contains(&names.len()), "expected 1 to 16 services");
        let guard = self.begin_operation(fence, Operation::Endpoint)?;
        let mut listeners = std::collections::BTreeMap::new();
        let mut bindings = Vec::new();
        for &name in names {
            ensure!(!listeners.contains_key(name), "duplicate service");
            let listener = std::net::TcpListener::bind((std::net::Ipv4Addr::LOCALHOST, 0))?;
            bindings.push(BoundEndpoint {
                name: name.to_owned(),
                address: listener.local_addr()?.to_string(),
            });
            listeners.insert(name.to_owned(), listener);
        }
        guard.check()?;
        self.publish_endpoints(fence, bindings)?;
        guard.check()?;
        Ok(listeners)
    }

    pub fn drain(&self, fence: &LeaseFence) -> Result<SessionHandle> {
        let root = {
            let _lock = self.lock_exclusive()?;
            let mut record = self.check_teardown_locked(fence)?;
            record.state = LeaseState::Draining;
            let root = record.root(self);
            self.write_record_locked(&record)?;
            root
        };
        // Do not hold sessions.lock while waiting for admitted operations.
        let _permit = KernelPermit::acquire(&root, true)?;
        let _lock = self.lock_exclusive()?;
        let record = self.check_teardown_locked(fence)?;
        self.handle_from_record(&record, &fence.proof)
    }

    /// Record verified backend disposal after the adapter has joined its
    /// owned process group.  Draining itself never asserts disposal.
    pub fn confirm_drained(&self, fence: &LeaseFence) -> Result<SessionHandle> {
        let root = {
            let _lock = self.lock_exclusive()?;
            let record = self.check_teardown_locked(fence)?;
            ensure!(record.state == LeaseState::Draining, "drain required");
            record.root(self)
        };
        let _permit = KernelPermit::acquire(&root, true)?;
        let _lock = self.lock_exclusive()?;
        let mut record = self.check_teardown_locked(fence)?;
        ensure!(record.state == LeaseState::Draining, "drain required");
        record.endpoints.clear();
        record.drained = true;
        self.write_record_locked(&record)?;
        self.handle_from_record(&record, &fence.proof)
    }

    pub fn release(&self, fence: &LeaseFence) -> Result<SessionHandle> {
        let root = {
            let _lock = self.lock_exclusive()?;
            let record = self.check_teardown_locked(fence)?;
            if record.state != LeaseState::Draining || !record.drained {
                return Err(lease_error(LeaseError::BackendNotDrained));
            }
            record.root(self)
        };
        let _permit = KernelPermit::acquire(&root, true)?;
        let _lock = self.lock_exclusive()?;
        let mut record = self.check_teardown_locked(fence)?;
        if record.state != LeaseState::Draining || !record.drained {
            return Err(lease_error(LeaseError::BackendNotDrained));
        }
        record.endpoints.clear();
        record.state = LeaseState::Released;
        self.write_record_locked(&record)?;
        self.handle_from_record(&record, &fence.proof)
    }

    pub fn publish_endpoints(
        &self,
        fence: &LeaseFence,
        endpoints: Vec<BoundEndpoint>,
    ) -> Result<SessionHandle> {
        validate_endpoints(&endpoints)?;
        let _lock = self.lock_exclusive()?;
        let mut record = self.check_locked(fence, false)?;
        ensure!(
            !endpoints.is_empty() && endpoints.len() <= 16,
            "invalid endpoint count"
        );
        ensure!(record.endpoints.is_empty(), "endpoints already published");
        let requested: HashSet<_> = endpoints
            .iter()
            .map(|v| v.address.parse::<SocketAddr>())
            .collect::<Result<_, _>>()?;
        ensure!(
            requested.len() == endpoints.len(),
            "duplicate endpoint address"
        );
        for live in self.read_unreleased_records_locked()? {
            if live.state != LeaseState::Released && live.session_id != record.session_id {
                for endpoint in live.endpoints {
                    ensure!(
                        !requested.contains(&endpoint.address.parse::<SocketAddr>()?),
                        "endpoint in use"
                    );
                }
            }
        }
        record.drained = false;
        record.endpoints = endpoints;
        self.write_record_locked(&record)?;
        self.handle_from_record(&record, &fence.proof)
    }

    pub fn cleanup_target(
        &self,
        fence: &LeaseFence,
        target: CleanupTarget,
    ) -> Result<SessionHandle> {
        let (session_id, root) = {
            let _lock = self.lock_exclusive()?;
            let mut record = self.check_teardown_locked(fence)?;
            if record.state == LeaseState::Active {
                record.state = LeaseState::Draining;
                self.write_record_locked(&record)?;
            }
            (record.session_id.clone(), record.root(self))
        };
        // Cleanup is backend I/O. Do not hold the registry lock while waiting
        // for admitted operations or while traversing the private directory.
        let _permit = KernelPermit::acquire(&root, true)?;
        // Recovery may have handed the lease on during that wait. It needs this
        // same permit, so the generation cannot change again until we are done.
        {
            let _lock = self.lock_exclusive()?;
            self.check_teardown_locked(fence)?;
        }
        match target {
            CleanupTarget::Credentials => {
                remove_owned_file_pinned(&root.join("credentials/agent.json"))?
            }
            CleanupTarget::AppData => remove_owned_directory_pinned(&root.join("root/app-data"))?,
            CleanupTarget::ProcessGroup => {
                let _lock = self.lock_exclusive()?;
                let record = self.check_teardown_locked(fence)?;
                if !record.drained {
                    return Err(lease_error(LeaseError::BackendNotDrained));
                }
            }
        }
        let _lock = self.lock_exclusive()?;
        let current = self.read_record(&session_id)?;
        self.check_fence_identity(&current, fence, true)?;
        self.handle_from_record(&current, &fence.proof)
    }

    pub fn recover_abandoned(&self, session_id: &str, new_owner_id: &str) -> Result<SessionHandle> {
        self.recover_abandoned_with_binding(session_id, new_owner_id, current_process_binding())
    }

    pub fn recover_abandoned_for_pid(
        &self,
        session_id: &str,
        new_owner_id: &str,
        owner_pid: u32,
    ) -> Result<SessionHandle> {
        let binding = process_binding_for_pid(owner_pid)?;
        self.recover_abandoned_with_binding(session_id, new_owner_id, binding)
    }

    fn recover_abandoned_with_binding(
        &self,
        session_id: &str,
        new_owner_id: &str,
        owner_binding: OwnerBinding,
    ) -> Result<SessionHandle> {
        validate_session_id(session_id)?;
        validate_owner_id(new_owner_id)?;
        let _permit = {
            let _lock = self.lock_exclusive()?;
            let record = self.read_record(session_id)?;
            self.validate_recovery_candidate(&record)?;
            if record.revoke_operations {
                // This bit is set only by the explicit synthetic test clock;
                // it models a supervisor revoking a delayed guard after the
                // backend has already been verified drained.
                None
            } else {
                // An admitted operation needs the registry to finish, so
                // waiting for it here would block every session on the host.
                Some(
                    KernelPermit::try_acquire(&record.root(self), true)?
                        .ok_or_else(|| lease_error(LeaseError::OperationInProgress))?,
                )
            }
        };
        let _lock = self.lock_exclusive()?;
        let mut record = self.read_record(session_id)?;
        self.validate_recovery_candidate(&record)?;
        record.generation = record
            .generation
            .checked_add(1)
            .context("session generation overflow")?;
        ensure!(
            record.generation > 0,
            "session generation must remain positive"
        );
        for live in self.read_unreleased_records_locked()? {
            ensure!(
                live.session_id == record.session_id
                    || live.state == LeaseState::Released
                    || live.worktree != record.worktree
                    || live.owner_id != new_owner_id,
                "owner already active"
            );
        }
        record.endpoints.clear();
        record.owner_id = new_owner_id.to_owned();
        record.owner_binding = owner_binding;
        record.expires_at_ms = now_ms().saturating_add(DEFAULT_TTL_SECONDS * 1000);
        record.state = LeaseState::Active;
        record.revoke_operations = false;
        let proof = random_bytes(RANDOM_BYTES)?;
        record.proof_sha256 = digest_hex(&proof);
        self.write_record_locked(&record)?;
        self.handle_from_record(&record, &proof)
    }

    fn validate_recovery_candidate(&self, record: &LeaseRecord) -> Result<()> {
        if record.state == LeaseState::Released {
            return Err(lease_error(LeaseError::Released));
        }
        if owner_process_alive(&record.owner_binding) {
            return Err(lease_error(LeaseError::OwnerStillAlive));
        }
        if record.expires_at_ms > now_ms() {
            return Err(lease_error(LeaseError::LeaseNotExpired));
        }
        if !record.drained {
            return Err(lease_error(LeaseError::BackendNotDrained));
        }
        Ok(())
    }

    /// Test-only clock/owner controls.  They are intentionally explicit and
    /// do not accept a PID or path from a caller, so integration tests can
    /// exercise recovery with synthetic markers without touching a real
    /// backend or another user's process.
    #[doc(hidden)]
    pub fn expire_for_test(&self, fence: &LeaseFence) -> Result<()> {
        let _lock = self.lock_exclusive()?;
        let mut record = self.read_record(&fence.session_id)?;
        self.check_fence_identity(&record, fence, true)?;
        record.expires_at_ms = 0;
        record.revoke_operations = true;
        self.write_record_locked(&record)
    }

    #[doc(hidden)]
    pub fn mark_owner_dead_for_test(&self, fence: &LeaseFence) -> Result<()> {
        let _lock = self.lock_exclusive()?;
        let mut record = self.read_record(&fence.session_id)?;
        self.check_fence_identity(&record, fence, true)?;
        record.owner_binding = OwnerBinding {
            pid: 0,
            start_time: 0,
        };
        self.write_record_locked(&record)
    }
}

#[derive(Debug)]
pub struct OperationGuard {
    authority: LeaseAuthority,
    fence: LeaseFence,
    operation: Operation,
    teardown: bool,
    _permit: KernelPermit,
}

impl OperationGuard {
    pub fn fence(&self) -> &LeaseFence {
        &self.fence
    }

    pub fn operation(&self) -> Operation {
        self.operation
    }

    pub fn check(&self) -> Result<SessionHandle> {
        let _lock = self.authority.lock_exclusive()?;
        let record = self.authority.read_record(&self.fence.session_id)?;
        if self.teardown {
            self.authority
                .check_fence_identity(&record, &self.fence, true)?;
        } else {
            self.authority.check_record(&record, &self.fence, true)?;
        }
        self.authority
            .handle_from_record(&record, &self.fence.proof)
    }

    /// Check an acting-side dispatch. This keeps scoped work active and
    /// rejects an attended policy after its owner process has disappeared.
    /// The ordinary `check` remains available to teardown paths that may run
    /// while a lease is draining.
    pub(crate) fn check_dispatch(&self) -> Result<SessionHandle> {
        let _lock = self.authority.lock_exclusive()?;
        let record = self.authority.read_record(&self.fence.session_id)?;
        self.authority.check_record(&record, &self.fence, false)?;
        if record
            .action_scope
            .as_ref()
            .is_some_and(|scope| scope.profile() == Profile::Attended)
        {
            ensure!(
                attended_owner_alive(&record.owner_binding),
                "attended action scope owner is not alive"
            );
        }
        self.authority
            .handle_from_record(&record, &self.fence.proof)
    }
}

#[derive(Debug, Args)]
pub struct SessionArgs {
    #[command(subcommand)]
    pub command: SessionCommand,
}

#[derive(Debug, Subcommand)]
pub enum SessionCommand {
    Start(SessionStartArgs),
    Status(SessionStatusArgs),
    List,
    Renew(SessionRenewArgs),
    Drain(SessionFenceArgs),
    Release(SessionFenceArgs),
    Recover(SessionRecoverArgs),
    Cleanup(SessionCleanupArgs),
    Assert(SessionAssertArgs),
    /// Return the private development roots for the current lease epoch.
    #[command(name = "roots")]
    Roots(SessionFenceArgs),
    /// Pin the bundle ID and digest to the current lease epoch.
    #[command(name = "pin-bundle", visible_alias = "bind-bundle")]
    PinBundle(SessionBundlePinArgs),
    /// Verify an observed bundle ID against the pinned lease identity.
    #[command(name = "verify-bundle", visible_alias = "assert-bundle")]
    VerifyBundle(SessionBundleVerifyArgs),
}

#[derive(Debug, Args)]
pub struct SessionStartArgs {
    #[arg(long)]
    pub worktree: PathBuf,
    #[arg(long = "owner-id")]
    pub owner_id: String,
    #[arg(long, value_enum)]
    pub backend: Backend,
    #[arg(long, value_enum)]
    pub mode: SessionMode,
    #[arg(long = "client-kind", value_enum)]
    pub client_kind: ClientKind,
    #[arg(long = "ttl-seconds", default_value_t = DEFAULT_TTL_SECONDS)]
    pub ttl_seconds: u64,
    /// New proof file for this detached supervisor.  The file is created
    /// with mode 0600 and is never overwritten.
    #[arg(long = "proof-out")]
    pub proof_out: PathBuf,
    /// PID of the long-lived supervisor that owns this lease. When omitted,
    /// the CLI process is recorded as owner.
    #[arg(long = "owner-pid")]
    pub owner_pid: Option<u32>,
    /// Optional owner-bound action policy. Package and operation flags require
    /// an explicit scope profile.
    #[arg(long = "action-scope", value_enum)]
    pub action_scope: Option<Profile>,
    #[arg(long = "allow-package")]
    pub allow_packages: Vec<String>,
    #[arg(long = "allow-operation", value_enum)]
    pub allow_operations: Vec<Action>,
}

#[derive(Debug, Args)]
pub struct SessionStatusArgs {
    #[arg(long = "session-id")]
    pub session_id: String,
}

#[derive(Debug, Args)]
pub struct SessionFenceArgs {
    #[arg(long = "session-id")]
    pub session_id: String,
    #[arg(long)]
    pub generation: u64,
    #[arg(long = "owner-id")]
    pub owner_id: String,
    #[arg(long = "proof-file")]
    pub proof_file: PathBuf,
}

#[derive(Debug, Args)]
pub struct SessionRenewArgs {
    #[command(flatten)]
    pub fence: SessionFenceArgs,
    #[arg(long = "ttl-seconds", default_value_t = DEFAULT_TTL_SECONDS)]
    pub ttl_seconds: u64,
}

#[derive(Debug, Args)]
pub struct SessionRecoverArgs {
    #[arg(long = "session-id")]
    pub session_id: String,
    #[arg(long = "owner-id")]
    pub owner_id: String,
    #[arg(long = "proof-out")]
    pub proof_out: PathBuf,
    #[arg(long = "owner-pid")]
    pub owner_pid: Option<u32>,
}

#[derive(Debug, Args)]
pub struct SessionCleanupArgs {
    #[command(flatten)]
    pub fence: SessionFenceArgs,
    #[arg(long, value_enum)]
    pub target: CleanupTarget,
}

#[derive(Debug, Args)]
pub struct SessionAssertArgs {
    #[command(flatten)]
    pub fence: SessionFenceArgs,
    #[arg(long, value_enum)]
    pub operation: Operation,
}

#[derive(Debug, Args)]
pub struct SessionBundlePinArgs {
    #[command(flatten)]
    pub fence: SessionFenceArgs,
    #[arg(long = "bundle-id")]
    pub bundle_id: String,
    #[arg(long)]
    pub digest: String,
}

#[derive(Debug, Args)]
pub struct SessionBundleVerifyArgs {
    #[command(flatten)]
    pub fence: SessionFenceArgs,
    #[arg(long = "bundle-id", visible_alias = "expected-bundle-id")]
    pub expected_bundle_id: String,
    #[arg(long = "observed-bundle-id")]
    pub observed_bundle_id: String,
}

/// Optional lease attachment for the generic MCP command.  The Linux iOS
/// entrypoint retains its existing unprefixed flags; these prefixed flags are
/// deliberately distinct so attaching an Android MCP client cannot change the
/// legacy Linux iOS command shape.
#[derive(Clone, Debug, Default, Args)]
pub struct McpLeaseArgs {
    #[arg(id = "lease_session_id", long = "lease-session-id", value_name = "ID")]
    pub session_id: Option<String>,
    #[arg(id = "lease_generation", long = "lease-generation", value_name = "N")]
    pub generation: Option<u64>,
    #[arg(id = "lease_owner_id", long = "lease-owner-id", value_name = "OWNER")]
    pub owner_id: Option<String>,
    #[arg(
        id = "lease_proof_file",
        long = "lease-proof-file",
        value_name = "FILE"
    )]
    pub proof_file: Option<PathBuf>,
    #[arg(
        id = "lease_ttl_seconds",
        long = "lease-ttl-seconds",
        default_value_t = DEFAULT_TTL_SECONDS
    )]
    pub ttl_seconds: u64,
    /// Optionally pin the app identity before MCP serving begins.
    #[arg(
        id = "lease_bundle_id",
        long = "lease-bundle-id",
        requires = "lease_bundle_digest"
    )]
    pub bundle_id: Option<String>,
    #[arg(
        id = "lease_bundle_digest",
        long = "lease-bundle-digest",
        requires = "lease_bundle_id"
    )]
    pub bundle_digest: Option<String>,
}

impl McpLeaseArgs {
    pub fn is_requested(&self) -> bool {
        self.session_id.is_some()
            || self.generation.is_some()
            || self.owner_id.is_some()
            || self.proof_file.is_some()
            || self.ttl_seconds != DEFAULT_TTL_SECONDS
            || self.bundle_id.is_some()
            || self.bundle_digest.is_some()
    }

    pub fn attach(&self) -> Result<Option<SessionAttachment>> {
        if !self.is_requested() {
            return Ok(None);
        }
        let session_id = self
            .session_id
            .as_deref()
            .context("--lease-session-id is required for an attached MCP lease")?;
        let generation = self
            .generation
            .context("--lease-generation is required for an attached MCP lease")?;
        ensure!(generation > 0, "--lease-generation must be positive");
        let owner_id = self
            .owner_id
            .as_deref()
            .context("--lease-owner-id is required for an attached MCP lease")?;
        let proof_file = self
            .proof_file
            .as_deref()
            .context("--lease-proof-file is required for an attached MCP lease")?;
        let authority = LeaseAuthority::from_user_state()?;
        let proof = read_private_proof(proof_file)?;
        let fence = authority.authenticate(session_id, generation, owner_id, &proof)?;
        let handle = if let (Some(bundle_id), Some(digest)) = (&self.bundle_id, &self.bundle_digest)
        {
            authority.bind_bundle_identity(&fence, bundle_id, digest)?
        } else {
            authority.assert_current(&fence, Operation::Start)?
        };
        let handle = authority.renew(&handle.fence, self.ttl_seconds)?;
        Ok(Some(SessionAttachment { authority, handle }))
    }
}

/// Authenticated, renewed lease state passed from the CLI boundary into an
/// MCP lifecycle.  It contains the private proof only in memory and is never
/// serialized into an MCP response.
#[derive(Debug)]
pub struct SessionAttachment {
    pub authority: LeaseAuthority,
    pub handle: SessionHandle,
}

pub fn run(args: SessionArgs) -> Result<()> {
    let authority = LeaseAuthority::from_user_state()?;
    match args.command {
        SessionCommand::Start(args) => {
            let request = SessionRequest {
                worktree: args.worktree,
                owner_id: args.owner_id,
                backend: args.backend,
                mode: args.mode,
                client_kind: args.client_kind,
                ttl_seconds: args.ttl_seconds,
            };
            let scoped = match args.action_scope {
                Some(profile) => Some(ActionScope::new(
                    profile,
                    args.allow_packages,
                    args.allow_operations,
                )?),
                None => {
                    ensure!(
                        args.allow_packages.is_empty() && args.allow_operations.is_empty(),
                        "--allow-package and --allow-operation require --action-scope"
                    );
                    None
                }
            };
            if scoped
                .as_ref()
                .is_some_and(|scope| scope.profile() == Profile::Attended)
            {
                ensure!(
                    args.owner_pid.is_some(),
                    "attended action scopes require --owner-pid"
                );
            }
            let handle = match (scoped, args.owner_pid) {
                (Some(scope), Some(owner_pid)) => {
                    authority.acquire_scoped_for_pid(request, scope, owner_pid)?
                }
                (Some(scope), None) => authority.acquire_scoped(request, scope)?,
                (None, Some(owner_pid)) => authority.acquire_for_pid(request, owner_pid)?,
                (None, None) => authority.acquire(request)?,
            };
            if let Err(error) = handle.write_proof(&args.proof_out) {
                authority.drain(&handle.fence)?;
                authority.release(&handle.fence)?;
                return Err(error);
            }
            print_json(&handle)
        }
        SessionCommand::Status(args) => print_json(&authority.status(&args.session_id)?),
        SessionCommand::List => print_json(&authority.list()?),
        SessionCommand::Renew(args) => {
            let proof = read_private_proof(&args.fence.proof_file)?;
            let fence = authority.authenticate(
                &args.fence.session_id,
                args.fence.generation,
                &args.fence.owner_id,
                &proof,
            )?;
            print_json(&authority.renew(&fence, args.ttl_seconds)?)
        }
        SessionCommand::Drain(args) => {
            let proof = read_private_proof(&args.proof_file)?;
            let fence = authority.authenticate(
                &args.session_id,
                args.generation,
                &args.owner_id,
                &proof,
            )?;
            print_json(&authority.drain(&fence)?)
        }
        SessionCommand::Release(args) => {
            let proof = read_private_proof(&args.proof_file)?;
            let fence = authority.authenticate(
                &args.session_id,
                args.generation,
                &args.owner_id,
                &proof,
            )?;
            print_json(&authority.release(&fence)?)
        }
        SessionCommand::Recover(args) => {
            // Recovery replaces the proof, so reserve its destination first. An
            // unwritable path must not consume the generation.
            let mut proof_file = create_private(&args.proof_out).with_context(|| {
                format!("cannot create proof file {}", args.proof_out.display())
            })?;
            let recovered = match args.owner_pid {
                Some(owner_pid) => {
                    authority.recover_abandoned_for_pid(&args.session_id, &args.owner_id, owner_pid)
                }
                None => authority.recover_abandoned(&args.session_id, &args.owner_id),
            };
            let handle = match recovered {
                Ok(handle) => handle,
                Err(error) => {
                    let _ = fs::remove_file(&args.proof_out);
                    return Err(error);
                }
            };
            proof_file.write_all(&handle.fence.proof)?;
            proof_file.sync_all()?;
            print_json(&handle)
        }
        SessionCommand::Cleanup(args) => {
            let proof = read_private_proof(&args.fence.proof_file)?;
            let fence = authority.authenticate(
                &args.fence.session_id,
                args.fence.generation,
                &args.fence.owner_id,
                &proof,
            )?;
            print_json(&authority.cleanup_target(&fence, args.target)?)
        }
        SessionCommand::Assert(args) => {
            let proof = read_private_proof(&args.fence.proof_file)?;
            let fence = authority.authenticate(
                &args.fence.session_id,
                args.fence.generation,
                &args.fence.owner_id,
                &proof,
            )?;
            print_json(&authority.assert_current(&fence, args.operation)?)
        }
        SessionCommand::Roots(args) => {
            let proof = read_private_proof(&args.proof_file)?;
            let fence = authority.authenticate(
                &args.session_id,
                args.generation,
                &args.owner_id,
                &proof,
            )?;
            print_json(&authority.session_data_roots(&fence)?)
        }
        SessionCommand::PinBundle(args) => {
            let proof = read_private_proof(&args.fence.proof_file)?;
            let fence = authority.authenticate(
                &args.fence.session_id,
                args.fence.generation,
                &args.fence.owner_id,
                &proof,
            )?;
            print_json(&authority.bind_bundle_identity(&fence, &args.bundle_id, &args.digest)?)
        }
        SessionCommand::VerifyBundle(args) => {
            let proof = read_private_proof(&args.fence.proof_file)?;
            let fence = authority.authenticate(
                &args.fence.session_id,
                args.fence.generation,
                &args.fence.owner_id,
                &proof,
            )?;
            print_json(&authority.assert_bundle_identity(
                &fence,
                &args.expected_bundle_id,
                &args.observed_bundle_id,
            )?)
        }
    }
}

fn print_json<T: Serialize>(value: &T) -> Result<()> {
    println!("{}", serde_json::to_string_pretty(value)?);
    Ok(())
}

pub(crate) fn read_private_proof(path: &Path) -> Result<Vec<u8>> {
    let mut open = OpenOptions::new();
    open.read(true);
    #[cfg(unix)]
    open.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    let file = open.open(path)?;
    let metadata = file.metadata()?;
    ensure!(
        metadata.file_type().is_file(),
        "proof file is not a regular file"
    );
    ensure_private_metadata(&metadata, false)?;
    let mut proof = Vec::with_capacity(RANDOM_BYTES);
    file.take(RANDOM_BYTES as u64 + 1).read_to_end(&mut proof)?;
    ensure!(
        proof.len() == RANDOM_BYTES,
        "proof file has an invalid length"
    );
    Ok(proof)
}

fn validate_owner_id(owner_id: &str) -> Result<()> {
    ensure!(
        !owner_id.is_empty() && owner_id.len() <= 128,
        "owner id must be 1..=128 bytes"
    );
    ensure!(
        owner_id
            .bytes()
            .all(|byte| { byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-') }),
        "owner id contains unsupported characters"
    );
    Ok(())
}

fn validate_bundle_id(bundle_id: &str) -> Result<()> {
    ensure!(
        (3..=255).contains(&bundle_id.len())
            && bundle_id
                .bytes()
                .all(|byte| { byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-') })
            && bundle_id.contains('.')
            && !bundle_id.starts_with('.')
            && !bundle_id.ends_with('.')
            && !bundle_id.contains(".."),
        "bundle identity is invalid"
    );
    Ok(())
}

fn validate_action_scope(backend: Backend, mode: SessionMode, scope: &ActionScope) -> Result<()> {
    scope.validate()?;
    ensure!(
        backend == Backend::Adb,
        "explicit action scopes require the adb backend"
    );
    if scope.profile() == Profile::Fixture {
        ensure!(
            mode == SessionMode::Fresh,
            "fixture action scopes require a fresh session"
        );
    }
    Ok(())
}

fn assert_operation_not_scope_bypass(
    scope: Option<&ActionScope>,
    operation: Operation,
) -> Result<()> {
    if scope.is_some()
        && matches!(
            operation,
            Operation::Input
                | Operation::Install
                | Operation::Launch
                | Operation::Screenshot
                | Operation::Tree
        )
    {
        bail!("scoped session assertions cannot authorize this operation")
    }
    Ok(())
}

fn validate_digest(digest: &str) -> Result<()> {
    ensure!(
        digest.len() == 64
            && digest
                .bytes()
                .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte)),
        "bundle digest must be a 64-character hexadecimal value"
    );
    Ok(())
}

fn validate_disposal_evidence(evidence: &DisposalEvidence) -> Result<()> {
    ensure!(evidence.schema == 1, "unsupported disposal evidence schema");
    validate_owner_id(&evidence.reservation_id)?;
    validate_session_id(&evidence.session_id)?;
    validate_owner_id(&evidence.owner_id)?;
    validate_owner_id(&evidence.verified_by)?;
    ensure!(
        evidence.verified_by != evidence.owner_id,
        "disposal evidence must come from an independent verifier"
    );
    ensure!(
        evidence.generation > 0,
        "disposal evidence generation must be positive"
    );
    ensure!(
        evidence.owner_pid > 0,
        "disposal evidence owner PID must be positive"
    );
    ensure!(
        evidence.owner_start_time > 0,
        "disposal evidence owner start identity must be positive"
    );
    ensure!(
        evidence.backend_disposed
            && evidence.endpoints_closed
            && evidence.credentials_reset
            && evidence.process_group_empty,
        "disposal evidence is incomplete"
    );
    Ok(())
}

fn validate_disposal_record(record: &LeaseRecord, evidence: &DisposalEvidence) -> Result<()> {
    ensure!(
        record.session_id == evidence.session_id,
        "disposal session mismatch"
    );
    ensure!(
        record.generation == evidence.generation,
        "disposal generation mismatch"
    );
    ensure!(
        record.owner_id == evidence.owner_id,
        "disposal owner mismatch"
    );
    ensure!(
        record.owner_binding.pid == evidence.owner_pid
            && record.owner_binding.start_time == evidence.owner_start_time,
        "disposal owner process identity mismatch"
    );
    Ok(())
}

fn read_bundle_identity_marker(path: &Path) -> Result<BundleIdentity> {
    let metadata = fs::symlink_metadata(path)?;
    ensure!(
        metadata.file_type().is_file(),
        "bundle identity marker is not a regular file"
    );
    ensure_private_metadata(&metadata, false)?;
    let value: serde_json::Value = serde_json::from_slice(&fs::read(path)?)?;
    let object = value
        .as_object()
        .context("bundle identity marker is not an object")?;
    ensure!(
        object.len() == 2 && object.contains_key("bundle_id") && object.contains_key("digest"),
        "bundle identity marker has unexpected fields"
    );
    let identity: BundleIdentity = serde_json::from_value(value)?;
    validate_bundle_id(&identity.bundle_id)?;
    validate_digest(&identity.digest)?;
    Ok(identity)
}

/// Identifies one version of a record file by inode, size, modification time
/// and change time. Every write, rename or permission change gives the file a
/// new change time, which programs cannot choose.
#[derive(Eq, PartialEq)]
struct RecordStamp([u64; 6]);

impl RecordStamp {
    fn parse(text: &str) -> Option<Self> {
        let mut parts = text.split('.');
        let mut values = [0; 6];
        for value in &mut values {
            *value = u64::from_str_radix(parts.next()?, 16).ok()?;
        }
        parts.next().is_none().then_some(Self(values))
    }
}

impl std::fmt::Display for RecordStamp {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let [ino, size, mtime, mtime_nsec, ctime, ctime_nsec] = self.0;
        write!(
            formatter,
            "{ino:x}.{size:x}.{mtime:x}.{mtime_nsec:x}.{ctime:x}.{ctime_nsec:x}"
        )
    }
}

#[cfg(unix)]
impl RecordStamp {
    fn new(file: &CleanupIdentity) -> Self {
        Self([
            file.ino,
            file.size,
            file.mtime.0 as u64,
            file.mtime.1 as u64,
            file.ctime.0 as u64,
            file.ctime.1 as u64,
        ])
    }

    /// `None` for a file that changed too recently: a second change within the
    /// clock's resolution could leave the same stamp.
    fn settled(path: &Path) -> Option<Self> {
        let file = file_identity(&fs::symlink_metadata(path).ok()?);
        let settled = i64::try_from(now_ms() / 1000).ok()? - 2;
        (file.ctime.0 < settled).then(|| Self::new(&file))
    }

    /// Whether the session directory is still private and its record is still
    /// this version. The record's own type, owner and mode need no check: they
    /// were checked when it was read, and changing them changes the stamp.
    fn is_current(&self, sessions: &File, session_id: &str) -> bool {
        let stat = |name: String| {
            let name = CString::new(name).ok()?;
            Some(stat_identity(
                &stat_named(sessions.as_raw_fd(), &name).ok()?,
            ))
        };
        stat(session_id.to_owned())
            .is_some_and(|directory| validate_private_directory_identity(directory).is_ok())
            && stat(format!("{session_id}/lease.json"))
                .is_some_and(|file| Self::new(&file) == *self)
    }
}

#[cfg(not(unix))]
impl RecordStamp {
    fn settled(_path: &Path) -> Option<Self> {
        None
    }

    fn is_current(&self, _sessions: &File, _session_id: &str) -> bool {
        false
    }
}

fn validate_session_id(session_id: &str) -> Result<()> {
    ensure!(
        session_id.len() == SESSION_ID_BYTES * 2,
        "invalid session id"
    );
    ensure!(
        session_id.bytes().all(|byte| byte.is_ascii_hexdigit()),
        "invalid session id"
    );
    Ok(())
}

fn validate_ttl(ttl_seconds: u64) -> Result<()> {
    ensure!(
        (1..=MAX_TTL_SECONDS).contains(&ttl_seconds),
        "ttl-seconds must be between 1 and 604800"
    );
    Ok(())
}

fn canonical_private_worktree(path: &Path) -> Result<PathBuf> {
    ensure!(path.is_absolute(), "worktree must be an absolute path");
    let metadata = fs::symlink_metadata(path)
        .with_context(|| format!("worktree does not exist: {}", path.display()))?;
    ensure!(
        metadata.file_type().is_dir(),
        "worktree symlink or non-directory is not allowed"
    );
    let canonical = fs::canonicalize(path)?;
    ensure!(
        canonical == path,
        "worktree must not use a symlink or alias"
    );
    let canonical_metadata = fs::symlink_metadata(&canonical)?;
    ensure!(
        canonical_metadata.file_type().is_dir(),
        "worktree is not a directory"
    );
    #[cfg(unix)]
    ensure!(
        canonical_metadata.uid() == unsafe { libc::geteuid() },
        "worktree has a different owner"
    );
    Ok(canonical)
}

fn validate_endpoints(endpoints: &[BoundEndpoint]) -> Result<()> {
    let mut names = HashSet::new();
    for endpoint in endpoints {
        ensure!(
            !endpoint.name.is_empty() && endpoint.name.len() <= 64,
            "invalid endpoint name"
        );
        ensure!(
            names.insert(endpoint.name.clone()),
            "duplicate endpoint name"
        );
        let address: SocketAddr = endpoint
            .address
            .parse()
            .context("invalid endpoint address")?;
        ensure!(address.ip().is_loopback(), "endpoint must be loopback");
        ensure!(
            (1024..=65535).contains(&address.port()),
            "endpoint port must be between 1024 and 65535"
        );
    }
    Ok(())
}

fn ensure_private_dir(path: &Path) -> Result<()> {
    match fs::symlink_metadata(path) {
        Ok(metadata) => {
            ensure!(
                metadata.file_type().is_dir(),
                "state path is not a directory"
            );
            ensure_private_metadata(&metadata, true)?;
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            if let Some(parent) = path.parent() {
                ensure_parent_directory(parent)?;
            }
            match create_private_dir(path) {
                Ok(()) => {}
                Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {
                    let metadata = fs::symlink_metadata(path)?;
                    ensure!(
                        metadata.file_type().is_dir(),
                        "state path is not a directory"
                    );
                    ensure_private_metadata(&metadata, true)?;
                }
                Err(error) => {
                    return Err(error).with_context(|| {
                        format!("cannot create private directory {}", path.display())
                    });
                }
            }
        }
        Err(error) => return Err(error.into()),
    }
    Ok(())
}

fn ensure_parent_directory(path: &Path) -> Result<()> {
    if path.as_os_str().is_empty() || path == Path::new(".") || path == Path::new("/") {
        return Ok(());
    }
    match fs::symlink_metadata(path) {
        Ok(metadata) => {
            ensure!(
                !metadata.file_type().is_symlink(),
                "state parent symlink is not allowed"
            );
            ensure!(
                metadata.file_type().is_dir(),
                "state parent is not a directory"
            );
            Ok(())
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            if let Some(parent) = path.parent() {
                ensure_parent_directory(parent)?;
            }
            match create_private_dir(path) {
                Ok(()) => {}
                Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {
                    let metadata = fs::symlink_metadata(path)?;
                    ensure!(
                        metadata.file_type().is_dir(),
                        "state parent is not a directory"
                    );
                }
                Err(error) => {
                    return Err(error)
                        .with_context(|| format!("cannot create state parent {}", path.display()));
                }
            }
            Ok(())
        }
        Err(error) => Err(error.into()),
    }
}

fn ensure_private_metadata(metadata: &fs::Metadata, directory: bool) -> Result<()> {
    if directory {
        ensure!(
            metadata.file_type().is_dir(),
            "expected a private directory"
        );
    } else {
        ensure!(
            metadata.file_type().is_file(),
            "expected a private regular file"
        );
    }
    #[cfg(unix)]
    {
        ensure!(
            metadata.mode() & 0o077 == 0,
            "private path is group/world accessible"
        );
        ensure!(
            metadata.uid() == unsafe { libc::geteuid() },
            "private path has a different owner"
        );
    }
    Ok(())
}

// Concurrent owners may observe the directory immediately after mkdir.
// Supply its final mode in that same syscall so no owner sees a public path.
fn create_private_dir(path: &Path) -> std::io::Result<()> {
    let mut builder = fs::DirBuilder::new();
    #[cfg(unix)]
    builder.mode(0o700);
    builder.create(path)
}

fn set_private_file_permissions(path: &Path) -> Result<()> {
    #[cfg(unix)]
    fs::set_permissions(path, fs::Permissions::from_mode(0o600))?;
    Ok(())
}

fn open_private_file(path: &Path, create: bool, truncate: bool) -> Result<File> {
    let mut options = OpenOptions::new();
    options
        .read(true)
        .write(true)
        .create(create)
        .truncate(truncate);
    #[cfg(unix)]
    options
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC);
    let file = options.open(path)?;
    set_private_file_permissions(path)?;
    Ok(file)
}

fn create_private(path: &Path) -> Result<File> {
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    options
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC);
    let file = options.open(path)?;
    set_private_file_permissions(path)?;
    Ok(file)
}

fn write_new_private(path: &Path, bytes: &[u8]) -> Result<()> {
    let mut file = create_private(path)?;
    file.write_all(bytes)?;
    file.sync_all()?;
    Ok(())
}

fn atomic_private_write(path: &Path, bytes: &[u8]) -> Result<()> {
    let parent = path.parent().context("private file has no parent")?;
    let temporary = parent.join(format!(
        ".{}.tmp-{}",
        path.file_name()
            .and_then(|name| name.to_str())
            .unwrap_or("record"),
        random_hex(8)?
    ));
    write_new_private(&temporary, bytes)?;
    fs::rename(&temporary, path)?;
    let directory = File::open(parent)?;
    directory.sync_all()?;
    Ok(())
}

#[cfg(unix)]
fn remove_owned_file_pinned(path: &Path) -> Result<()> {
    let (parent_path, name) = split_cleanup_path(path)?;
    let parent = open_directory_path(&parent_path)?;
    let file = match open_regular_at(parent.as_raw_fd(), &name) {
        Ok(file) => file,
        Err(error)
            if error
                .downcast_ref::<io::Error>()
                .and_then(|error| error.raw_os_error())
                == Some(libc::ENOENT) =>
        {
            return Ok(());
        }
        Err(error) => return Err(error),
    };
    let identity = file_identity(&file.metadata()?);
    validate_private_file_identity(identity)?;
    ensure_same_named(parent.as_raw_fd(), &name, identity, false)?;
    unlink_owned(parent.as_raw_fd(), &name, false)
}

#[cfg(unix)]
fn remove_owned_directory_pinned(path: &Path) -> Result<()> {
    let (parent_path, name) = split_cleanup_path(path)?;
    let parent = open_directory_path(&parent_path)?;
    let directory = match open_directory_at(parent.as_raw_fd(), &name) {
        Ok(directory) => directory,
        Err(error)
            if error
                .downcast_ref::<io::Error>()
                .and_then(|error| error.raw_os_error())
                == Some(libc::ENOENT) =>
        {
            return Ok(());
        }
        Err(error) => return Err(error),
    };
    let identity = file_identity(&directory.metadata()?);
    validate_private_directory_identity(identity)?;
    ensure_same_named(parent.as_raw_fd(), &name, identity, true)?;
    remove_tree_at(parent.as_raw_fd(), &name)
}

#[cfg(not(unix))]
fn remove_owned_file_pinned(path: &Path) -> Result<()> {
    match fs::symlink_metadata(path) {
        Ok(metadata) => {
            ensure!(
                metadata.file_type().is_file(),
                "cleanup target is not a regular file"
            );
            ensure_private_metadata(&metadata, false)?;
            fs::remove_file(path)?;
            Ok(())
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.into()),
    }
}

#[cfg(not(unix))]
fn remove_owned_directory_pinned(path: &Path) -> Result<()> {
    match fs::symlink_metadata(path) {
        Ok(metadata) => {
            ensure!(
                metadata.file_type().is_dir(),
                "cleanup target is not a directory"
            );
            ensure_private_metadata(&metadata, true)?;
            fs::remove_dir_all(path)?;
            Ok(())
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.into()),
    }
}

#[cfg(unix)]
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
struct CleanupIdentity {
    dev: u64,
    ino: u64,
    mode: u32,
    uid: u32,
    size: u64,
    mtime: (i64, i64),
    ctime: (i64, i64),
}

#[cfg(unix)]
fn file_identity(metadata: &fs::Metadata) -> CleanupIdentity {
    CleanupIdentity {
        dev: metadata.dev(),
        ino: metadata.ino(),
        mode: metadata.mode(),
        uid: metadata.uid(),
        size: metadata.size(),
        mtime: (metadata.mtime(), metadata.mtime_nsec()),
        ctime: (metadata.ctime(), metadata.ctime_nsec()),
    }
}

#[cfg(unix)]
// Darwin and Linux expose different dev_t, ino_t and mode_t widths.
#[allow(clippy::unnecessary_cast)]
fn stat_identity(stat: &libc::stat) -> CleanupIdentity {
    CleanupIdentity {
        dev: stat.st_dev as u64,
        ino: stat.st_ino as u64,
        mode: stat.st_mode as u32,
        uid: stat.st_uid as u32,
        size: stat.st_size.max(0) as u64,
        mtime: (stat.st_mtime, stat.st_mtime_nsec),
        ctime: (stat.st_ctime, stat.st_ctime_nsec),
    }
}

#[cfg(unix)]
fn split_cleanup_path(path: &Path) -> Result<(PathBuf, CString)> {
    let parent = path.parent().context("cleanup path has no parent")?;
    let name = path.file_name().context("cleanup path has no name")?;
    ensure!(
        name.as_bytes().iter().all(|byte| *byte != 0),
        "cleanup name contains NUL"
    );
    Ok((fs::canonicalize(parent)?, CString::new(name.as_bytes())?))
}

#[cfg(unix)]
fn open_directory_path(path: &Path) -> Result<File> {
    ensure!(path.is_absolute(), "cleanup directory must be absolute");
    let mut current = open_directory_at(libc::AT_FDCWD, &CString::new("/")?)?;
    for component in path.components().skip(1) {
        let std::path::Component::Normal(name) = component else {
            bail!("cleanup directory is not canonical");
        };
        current = open_directory_at(current.as_raw_fd(), &CString::new(name.as_bytes())?)?;
    }
    ensure!(
        path.canonicalize()? == path,
        "cleanup directory is not canonical"
    );
    Ok(current)
}

#[cfg(unix)]
fn open_directory_at(parent: RawFd, name: &CString) -> Result<File> {
    let fd = unsafe {
        libc::openat(
            parent,
            name.as_ptr(),
            libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
            0,
        )
    };
    if fd < 0 {
        return Err(io::Error::last_os_error().into());
    }
    Ok(unsafe { File::from_raw_fd(fd) })
}

#[cfg(unix)]
fn open_regular_at(parent: RawFd, name: &CString) -> Result<File> {
    let fd = unsafe {
        libc::openat(
            parent,
            name.as_ptr(),
            libc::O_RDONLY | libc::O_NONBLOCK | libc::O_NOFOLLOW | libc::O_CLOEXEC,
            0,
        )
    };
    if fd < 0 {
        return Err(io::Error::last_os_error().into());
    }
    Ok(unsafe { File::from_raw_fd(fd) })
}

#[cfg(unix)]
#[allow(clippy::unnecessary_cast)] // mode_t is u16 on Darwin and u32 on Linux.
fn is_kind(mode: u32, kind: libc::mode_t) -> bool {
    mode as libc::mode_t & libc::S_IFMT == kind
}

#[cfg(unix)]
fn validate_private_file_identity(identity: CleanupIdentity) -> Result<()> {
    ensure!(
        is_kind(identity.mode, libc::S_IFREG),
        "cleanup target is not a regular file"
    );
    ensure!(
        identity.uid == unsafe { libc::geteuid() },
        "cleanup target has a different owner"
    );
    ensure!(identity.mode & 0o077 == 0, "cleanup target is not private");
    Ok(())
}

#[cfg(unix)]
fn validate_private_directory_identity(identity: CleanupIdentity) -> Result<()> {
    ensure!(
        is_kind(identity.mode, libc::S_IFDIR),
        "cleanup target is not a directory"
    );
    ensure!(
        identity.uid == unsafe { libc::geteuid() },
        "cleanup target has a different owner"
    );
    ensure!(identity.mode & 0o077 == 0, "cleanup target is not private");
    Ok(())
}

#[cfg(unix)]
fn ensure_same_named(
    parent: RawFd,
    name: &CString,
    expected: CleanupIdentity,
    directory: bool,
) -> Result<()> {
    let mut stat = std::mem::MaybeUninit::<libc::stat>::uninit();
    let result = unsafe {
        libc::fstatat(
            parent,
            name.as_ptr(),
            stat.as_mut_ptr(),
            libc::AT_SYMLINK_NOFOLLOW,
        )
    };
    if result != 0 {
        return Err(io::Error::last_os_error().into());
    }
    let stat = unsafe { stat.assume_init() };
    let found = stat_identity(&stat);
    ensure!(
        found == expected,
        "cleanup target was replaced; preserving observed object"
    );
    if directory {
        validate_private_directory_identity(found)
    } else {
        validate_private_file_identity(found)
    }
}

#[cfg(unix)]
fn unlink_owned(parent: RawFd, name: &CString, directory: bool) -> Result<()> {
    let flags = if directory { libc::AT_REMOVEDIR } else { 0 };
    if unsafe { libc::unlinkat(parent, name.as_ptr(), flags) } != 0 {
        return Err(io::Error::last_os_error().into());
    }
    Ok(())
}

#[cfg(unix)]
fn remove_tree_at(parent: RawFd, name: &CString) -> Result<()> {
    let directory = open_directory_at(parent, name)?;
    let names = directory_names(directory.as_raw_fd())?;
    for child in names {
        let child_name = CString::new(child)?;
        let child_stat = stat_named(directory.as_raw_fd(), &child_name)?;
        let child_identity = stat_identity(&child_stat);
        if is_kind(child_identity.mode, libc::S_IFDIR) {
            validate_private_directory_identity(child_identity)?;
            remove_tree_at(directory.as_raw_fd(), &child_name)?;
        } else {
            validate_private_file_identity(child_identity)?;
            ensure_same_named(directory.as_raw_fd(), &child_name, child_identity, false)?;
            unlink_owned(directory.as_raw_fd(), &child_name, false)?;
        }
    }
    unlink_owned(parent, name, true)
}

#[cfg(unix)]
fn stat_named(parent: RawFd, name: &CString) -> Result<libc::stat> {
    let mut stat = std::mem::MaybeUninit::<libc::stat>::uninit();
    if unsafe {
        libc::fstatat(
            parent,
            name.as_ptr(),
            stat.as_mut_ptr(),
            libc::AT_SYMLINK_NOFOLLOW,
        )
    } != 0
    {
        return Err(io::Error::last_os_error().into());
    }
    Ok(unsafe { stat.assume_init() })
}

#[cfg(unix)]
fn directory_names(fd: RawFd) -> Result<Vec<Vec<u8>>> {
    let duplicate = unsafe { libc::dup(fd) };
    if duplicate < 0 {
        return Err(io::Error::last_os_error().into());
    }
    let stream = unsafe { libc::fdopendir(duplicate) };
    if stream.is_null() {
        unsafe {
            libc::close(duplicate);
        }
        return Err(io::Error::last_os_error().into());
    }
    let result = (|| -> io::Result<Vec<Vec<u8>>> {
        let mut names = Vec::new();
        loop {
            unsafe {
                *cleanup_errno_pointer() = 0;
            }
            let entry = unsafe { libc::readdir(stream) };
            if entry.is_null() {
                let error = io::Error::last_os_error();
                if error.raw_os_error() == Some(0) {
                    break;
                }
                return Err(error);
            }
            let name = unsafe { CStr::from_ptr((*entry).d_name.as_ptr()) }.to_bytes();
            if name != b"." && name != b".." {
                names.push(name.to_vec());
            }
        }
        Ok(names)
    })();
    let close_result = unsafe { libc::closedir(stream) };
    let names = result?;
    ensure!(close_result == 0, "could not close cleanup directory");
    Ok(names)
}

#[cfg(target_os = "linux")]
fn cleanup_errno_pointer() -> *mut libc::c_int {
    unsafe { libc::__errno_location() }
}

#[cfg(target_os = "macos")]
fn cleanup_errno_pointer() -> *mut libc::c_int {
    unsafe { libc::__error() }
}

struct AuthorityLock {
    file: File,
}

#[cfg(unix)]
#[derive(Debug)]
struct KernelPermit {
    file: File,
}

#[cfg(unix)]
impl KernelPermit {
    fn acquire(root: &Path, exclusive: bool) -> Result<Self> {
        let file = open_private_file(&root.join("operations.lock"), true, false)?;
        let mode = if exclusive {
            libc::LOCK_EX
        } else {
            libc::LOCK_SH
        };
        let result = unsafe { libc::flock(file.as_raw_fd(), mode) };
        if result != 0 {
            return Err(io::Error::last_os_error().into());
        }
        Ok(Self { file })
    }

    /// Return `None` instead of waiting when another holder conflicts.
    fn try_acquire(root: &Path, exclusive: bool) -> Result<Option<Self>> {
        let file = open_private_file(&root.join("operations.lock"), true, false)?;
        let mode = if exclusive {
            libc::LOCK_EX
        } else {
            libc::LOCK_SH
        };
        if unsafe { libc::flock(file.as_raw_fd(), mode | libc::LOCK_NB) } == 0 {
            return Ok(Some(Self { file }));
        }
        let error = io::Error::last_os_error();
        if error.kind() == io::ErrorKind::WouldBlock {
            return Ok(None);
        }
        Err(error.into())
    }
}

#[cfg(unix)]
impl Drop for KernelPermit {
    fn drop(&mut self) {
        let _ = unsafe { libc::flock(self.file.as_raw_fd(), libc::LOCK_UN) };
    }
}

#[cfg(not(unix))]
#[derive(Debug)]
struct KernelPermit;

#[cfg(not(unix))]
impl KernelPermit {
    fn acquire(_root: &Path, _exclusive: bool) -> Result<Self> {
        bail!("session operation permits require a Unix kernel lock")
    }

    fn try_acquire(_root: &Path, _exclusive: bool) -> Result<Option<Self>> {
        bail!("session operation permits require a Unix kernel lock")
    }
}

impl AuthorityLock {
    fn new(file: File) -> Result<Self> {
        #[cfg(unix)]
        {
            let result = unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX) };
            if result != 0 {
                return Err(std::io::Error::last_os_error().into());
            }
        }
        Ok(Self { file })
    }
}

impl Drop for AuthorityLock {
    fn drop(&mut self) {
        #[cfg(unix)]
        {
            let _ = unsafe { libc::flock(self.file.as_raw_fd(), libc::LOCK_UN) };
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum OwnerProcessStatus {
    Alive,
    Dead,
    Reused,
    Unknown,
}

fn owner_process_status(binding: &OwnerBinding) -> OwnerProcessStatus {
    if binding.pid == 0 || binding.start_time == 0 {
        return OwnerProcessStatus::Unknown;
    }
    #[cfg(target_os = "linux")]
    {
        match process_start_time(binding.pid) {
            Some(start) if start == binding.start_time => OwnerProcessStatus::Alive,
            Some(_) => OwnerProcessStatus::Reused,
            None => match fs::symlink_metadata(format!("/proc/{}/stat", binding.pid)) {
                Ok(_) => OwnerProcessStatus::Unknown,
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                    OwnerProcessStatus::Dead
                }
                Err(_) => OwnerProcessStatus::Unknown,
            },
        }
    }
    #[cfg(target_os = "macos")]
    {
        match process_start_time(binding.pid) {
            Some(start) if start == binding.start_time => OwnerProcessStatus::Alive,
            Some(_) => OwnerProcessStatus::Reused,
            None => {
                let result = unsafe { libc::kill(binding.pid as libc::pid_t, 0) };
                if result != 0
                    && std::io::Error::last_os_error().raw_os_error() == Some(libc::ESRCH)
                {
                    OwnerProcessStatus::Dead
                } else {
                    OwnerProcessStatus::Unknown
                }
            }
        }
    }
    #[cfg(all(not(target_os = "linux"), not(target_os = "macos")))]
    {
        OwnerProcessStatus::Unknown
    }
}

fn current_process_binding() -> OwnerBinding {
    let pid = std::process::id();
    OwnerBinding {
        pid,
        start_time: process_start_time(pid).unwrap_or_else(now_ms),
    }
}

fn process_binding_for_pid(pid: u32) -> Result<OwnerBinding> {
    ensure!(pid > 0, "owner-pid must be positive");
    let start_time = process_start_time(pid)
        .with_context(|| format!("cannot prove owner process {pid} is alive"))?;
    #[cfg(target_os = "linux")]
    {
        let metadata = fs::metadata(format!("/proc/{pid}"))?;
        ensure!(
            metadata.uid() == unsafe { libc::geteuid() },
            "owner process belongs to a different user"
        );
    }
    #[cfg(target_os = "macos")]
    ensure!(
        process_uid(pid).is_some_and(|uid| uid == unsafe { libc::geteuid() }),
        "owner process belongs to a different user or is unavailable"
    );
    Ok(OwnerBinding { pid, start_time })
}

fn owner_process_alive(binding: &OwnerBinding) -> bool {
    if binding.pid == 0 || binding.start_time == 0 {
        // Explicit test-only dead-owner markers remain accepted by the
        // synthetic recovery tests. Real reconciliation uses the stricter
        // OwnerProcessStatus::Dead gate above.
        return false;
    }
    !matches!(owner_process_status(binding), OwnerProcessStatus::Dead)
}

// A process can retain its PID and start time after exit until reaped. Read
// state and start time together for attended dispatch. Recovery and admission
// continue to use the original, conservative process identity check.
fn attended_owner_alive(binding: &OwnerBinding) -> bool {
    binding.pid != 0
        && binding.start_time != 0
        && process_identity(binding.pid) == Some((binding.start_time, true))
}

pub(crate) fn process_start_time(pid: u32) -> Option<u64> {
    process_identity(pid).map(|(start, _)| start)
}

#[cfg(target_os = "linux")]
fn process_identity(pid: u32) -> Option<(u64, bool)> {
    let text = fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
    let end = text.rfind(')')?;
    let mut fields = text.get(end + 2..)?.split_whitespace();
    let state = fields.next()?;
    let start = fields.nth(18)?.parse().ok()?;
    Some((start, matches!(state, "R" | "S" | "D" | "I")))
}

#[cfg(target_os = "macos")]
fn process_identity(pid: u32) -> Option<(u64, bool)> {
    let info = process_bsd_info(pid)?;
    let start = info
        .pbi_start_tvsec
        .checked_mul(1_000_000)?
        .checked_add(info.pbi_start_tvusec)?;
    Some((start, matches!(info.pbi_status, libc::SRUN | libc::SSLEEP)))
}

#[cfg(target_os = "macos")]
fn process_uid(pid: u32) -> Option<u32> {
    Some(process_bsd_info(pid)?.pbi_uid)
}

#[cfg(target_os = "macos")]
fn process_bsd_info(pid: u32) -> Option<libc::proc_bsdinfo> {
    let mut info = unsafe { std::mem::zeroed::<libc::proc_bsdinfo>() };
    let size = unsafe {
        libc::proc_pidinfo(
            pid as libc::c_int,
            libc::PROC_PIDTBSDINFO,
            0,
            &mut info as *mut _ as *mut libc::c_void,
            std::mem::size_of::<libc::proc_bsdinfo>() as libc::c_int,
        )
    };
    (size == std::mem::size_of::<libc::proc_bsdinfo>() as libc::c_int).then_some(info)
}

#[cfg(all(not(target_os = "linux"), not(target_os = "macos")))]
fn process_identity(_pid: u32) -> Option<(u64, bool)> {
    None
}

fn random_bytes(length: usize) -> Result<Vec<u8>> {
    #[cfg(unix)]
    {
        let mut file = File::open("/dev/urandom").context("cannot open OS randomness source")?;
        let mut bytes = vec![0_u8; length];
        file.read_exact(&mut bytes)
            .context("cannot read OS randomness source")?;
        Ok(bytes)
    }
    #[cfg(not(unix))]
    {
        bail!("OS randomness source is unavailable on this platform")
    }
}

fn random_hex(bytes: usize) -> Result<String> {
    let bytes = random_bytes(bytes)?;
    Ok(bytes.iter().map(|byte| format!("{byte:02x}")).collect())
}

fn digest_hex(bytes: &[u8]) -> String {
    let digest = Sha256::digest(bytes);
    digest.iter().map(|byte| format!("{byte:02x}")).collect()
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or(Duration::ZERO)
        .as_millis()
        .try_into()
        .unwrap_or(u64::MAX)
}

fn utc_from_ms(milliseconds: u64) -> String {
    let seconds = milliseconds / 1000;
    let days = (seconds / 86_400) as i64;
    let day_seconds = seconds % 86_400;
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let year = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = mp + if mp < 10 { 3 } else { -9 };
    let year = year + if month <= 2 { 1 } else { 0 };
    let hour = day_seconds / 3_600;
    let minute = (day_seconds % 3_600) / 60;
    let second = day_seconds % 60;
    format!("{year:04}-{month:02}-{day:02}T{hour:02}:{minute:02}:{second:02}Z")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;

    thread_local! {
        pub(super) static RECORD_READS: Cell<usize> = const { Cell::new(0) };
    }

    const RELEASED: usize = 100;

    struct Fixture {
        home: tempfile::TempDir,
        authority: LeaseAuthority,
        released: Vec<String>,
    }

    impl Fixture {
        /// Many released sessions, old enough to be indexed.
        fn new() -> Self {
            // The temporary directory is behind a symlink on macOS.
            let parent = fs::canonicalize(std::env::temp_dir()).unwrap();
            let home = tempfile::tempdir_in(parent).unwrap();
            fs::create_dir(home.path().join("worktree")).unwrap();
            fs::set_permissions(
                home.path().join("worktree"),
                fs::Permissions::from_mode(0o700),
            )
            .unwrap();
            let authority = LeaseAuthority::for_test(home.path().join("state"));
            let mut fixture = Self {
                home,
                authority,
                released: Vec::new(),
            };
            let lease = fixture.acquire("old-0").unwrap();
            fixture.release(&lease.fence);
            let first = lease.fence.session_id;
            let record = fs::read_to_string(fixture.record(&first)).unwrap();
            fixture.released.push(first.clone());
            // Copies avoid thousands of disk syncs.
            for index in 1..RELEASED {
                let session_id = random_hex(SESSION_ID_BYTES).unwrap();
                let path = fixture.record(&session_id);
                create_private_dir(path.parent().unwrap()).unwrap();
                let copy = record
                    .replace(&first, &session_id)
                    .replace("\"old-0\"", &format!("\"old-{index}\""));
                create_private(&path)
                    .unwrap()
                    .write_all(copy.as_bytes())
                    .unwrap();
                fixture.released.push(session_id);
            }
            std::thread::sleep(Duration::from_millis(3100));
            fixture
        }

        fn acquire(&self, owner: &str) -> Result<SessionHandle> {
            self.authority.acquire(SessionRequest {
                worktree: self.home.path().join("worktree"),
                owner_id: owner.to_owned(),
                backend: Backend::Adb,
                mode: SessionMode::Relaunch,
                client_kind: ClientKind::Test,
                ttl_seconds: 300,
            })
        }

        fn release(&self, fence: &LeaseFence) {
            self.authority.drain(fence).unwrap();
            self.authority.confirm_drained(fence).unwrap();
            self.authority.release(fence).unwrap();
        }

        fn index(&self) -> PathBuf {
            self.authority.state_root().join("released.index")
        }

        fn record(&self, session_id: &str) -> PathBuf {
            self.authority
                .sessions_root()
                .join(session_id)
                .join("lease.json")
        }

        fn scan(&self) -> Result<(Vec<LeaseRecord>, usize)> {
            let _lock = self.authority.lock_exclusive()?;
            RECORD_READS.set(0);
            let records = self.authority.read_unreleased_records_locked()?;
            Ok((records, RECORD_READS.get()))
        }

        /// Give a released session back to its owner behind the authority's
        /// back, with the same record size and modification time.
        fn revive(&self, session_id: &str, in_place: bool) {
            let path = self.record(session_id);
            let modified = fs::metadata(&path).unwrap().modified().unwrap();
            let before = fs::read_to_string(&path).unwrap();
            let after = before.replace("\"released\"", "\"draining\"");
            assert_ne!(before, after);
            assert_eq!(before.len(), after.len());
            if in_place {
                fs::write(&path, after).unwrap();
            } else {
                atomic_private_write(&path, after.as_bytes()).unwrap();
            }
            File::options()
                .write(true)
                .open(&path)
                .unwrap()
                .set_modified(modified)
                .unwrap();
        }
    }

    fn endpoint() -> Vec<BoundEndpoint> {
        vec![BoundEndpoint {
            name: "agent".to_owned(),
            address: "127.0.0.1:19999".to_owned(),
        }]
    }

    #[test]
    fn released_records_are_not_read_again() {
        let fixture = Fixture::new();
        let first = fixture.acquire("first").unwrap();
        RECORD_READS.set(0);
        let second = fixture.acquire("second").unwrap();
        assert_eq!(RECORD_READS.get(), 1, "only the live record is read");

        // Live leases still conflict, in every state and in every scan.
        fixture
            .authority
            .publish_endpoints(&first.fence, endpoint())
            .unwrap();
        assert!(
            fixture
                .authority
                .publish_endpoints(&second.fence, endpoint())
                .is_err()
        );
        fixture.authority.drain(&first.fence).unwrap();
        assert!(fixture.acquire("first").is_err());
        assert_eq!(fixture.authority.list().unwrap().len(), RELEASED + 2);
        assert_eq!(
            fixture
                .authority
                .status(&fixture.released[0])
                .unwrap()
                .state,
            LeaseState::Released
        );
        assert_eq!(fs::metadata(fixture.index()).unwrap().mode() & 0o777, 0o600);
    }

    #[test]
    fn a_released_record_made_live_by_hand_conflicts_again() {
        let fixture = Fixture::new();
        fixture.scan().unwrap();
        for (index, in_place) in [(0, true), (1, false)] {
            fixture.revive(&fixture.released[index], in_place);
            assert!(fixture.acquire(&format!("old-{index}")).is_err());
        }
        // Still so once the change is old enough to be indexed.
        std::thread::sleep(Duration::from_millis(3100));
        let (records, _) = fixture.scan().unwrap();
        assert_eq!(records.len(), 2);
        assert!(fixture.acquire("old-0").is_err());

        // A session directory put back from a copy is a different file.
        let path = fixture.record(&fixture.released[2]);
        let live = fs::read_to_string(&path)
            .unwrap()
            .replace("\"released\"", "\"active\"");
        fs::remove_file(&path).unwrap();
        write_new_private(&path, live.as_bytes()).unwrap();
        assert!(fixture.acquire("old-2").is_err());
    }

    #[test]
    fn record_stamps_survive_the_index_format() {
        for ino in [1, u64::MAX] {
            let before_1970 = -1_i64 as u64;
            let stamp = RecordStamp([ino, 700, before_1970, 0, 1_798_202_072, 999_999_999]);
            assert!(RecordStamp::parse(&stamp.to_string()) == Some(stamp));
        }
        for text in [
            "",
            "1.2.3.4.5",
            "1.2.3.4.5.6.7",
            "1.2.3.4.5.",
            "1.2.3.4.5.g",
        ] {
            assert!(RecordStamp::parse(text).is_none(), "{text}");
        }
    }

    #[test]
    fn a_record_that_just_changed_is_not_indexed() {
        let fixture = Fixture::new();
        for session_id in &fixture.released {
            let bytes = fs::read(fixture.record(session_id)).unwrap();
            fs::write(fixture.record(session_id), &bytes).unwrap();
        }
        assert_eq!(fixture.scan().unwrap().1, RELEASED);
        assert!(!fixture.index().exists());
    }

    #[test]
    fn a_damaged_index_never_hides_a_live_lease() {
        let fixture = Fixture::new();
        let live = fixture.acquire("live").unwrap();
        let id = &live.fence.session_id;
        let good = fs::read_to_string(fixture.index()).unwrap();
        let stamp = good.lines().nth(1).unwrap().split_once(' ').unwrap().1;
        let foreign = format!("{good}{} {stamp}\n", "f".repeat(32));
        let mut binary = good.clone().into_bytes();
        binary[good.len() / 2] = 0xff;
        let damaged: Vec<(&str, Vec<u8>, usize)> = vec![
            ("empty", Vec::new(), RELEASED),
            ("zeros", vec![0; good.len()], RELEASED),
            ("not UTF-8", binary, RELEASED),
            ("no header", good.as_bytes()[25..].to_vec(), RELEASED),
            (
                "other version",
                good.replacen("index 1", "index 2", 1).into(),
                RELEASED,
            ),
            ("torn", good.as_bytes()[..good.len() - 3].to_vec(), 1),
            ("bare live ID", format!("{good}{id}\n").into(), 0),
            (
                "live ID with another stamp",
                format!("{good}{id} {stamp}\n").into(),
                0,
            ),
            (
                "live ID with a torn stamp",
                format!("{good}{id} {}", &stamp[..9]).into(),
                0,
            ),
            ("foreign ID", foreign.into(), 0),
        ];
        for (name, bytes, released_reads) in damaged {
            fs::write(fixture.index(), bytes).unwrap();
            let (records, reads) = fixture.scan().unwrap();
            assert_eq!(records.len(), 1, "{name}");
            assert_eq!(&records[0].session_id, id, "{name}");
            assert_eq!(reads, released_reads + 1, "{name}");
            assert!(fixture.acquire("live").is_err(), "{name}");
        }
    }

    #[test]
    fn an_untrusted_index_is_ignored_and_does_not_block_sessions() {
        let fixture = Fixture::new();
        let live = fixture.acquire("live").unwrap();
        let index = fixture.index();
        let check = |name: &str| {
            let (records, reads) = fixture.scan().unwrap();
            assert_eq!(records.len(), 1, "{name}");
            assert_eq!(records[0].session_id, live.fence.session_id, "{name}");
            assert_eq!(reads, RELEASED + 1, "{name}");
        };

        fs::set_permissions(&index, fs::Permissions::from_mode(0o666)).unwrap();
        check("writable by others");
        assert_eq!(fs::metadata(&index).unwrap().mode() & 0o777, 0o600);

        let target = fixture.home.path().join("target");
        fs::rename(&index, &target).unwrap();
        let good = fs::read(&target).unwrap();
        std::os::unix::fs::symlink(&target, &index).unwrap();
        check("symlink");
        assert_eq!(fs::read(&target).unwrap(), good, "the target is untouched");
        assert!(fs::symlink_metadata(&index).unwrap().is_file());

        fs::remove_file(&index).unwrap();
        let fifo = CString::new(index.as_os_str().as_bytes()).unwrap();
        assert_eq!(unsafe { libc::mkfifo(fifo.as_ptr(), 0o600) }, 0);
        check("FIFO");

        // An index that cannot be replaced only costs time.
        fs::remove_file(&index).unwrap();
        fs::create_dir(&index).unwrap();
        check("directory");
        check("directory again");
        assert!(
            !fixture
                .authority
                .state_root()
                .join("released.index.tmp")
                .exists()
        );
    }

    #[test]
    fn skipped_sessions_keep_their_permission_checks() {
        let fixture = Fixture::new();
        fixture.scan().unwrap();
        assert_eq!(fixture.scan().unwrap().1, 0);
        let record = fixture.record(&fixture.released[0]);
        for path in [record.as_path(), record.parent().unwrap()] {
            let mode = fs::metadata(path).unwrap().permissions();
            fs::set_permissions(path, fs::Permissions::from_mode(0o755)).unwrap();
            assert!(fixture.scan().is_err(), "{}", path.display());
            fs::set_permissions(path, mode).unwrap();
        }
        fs::write(&record, b"{").unwrap();
        assert!(
            fixture.scan().is_err(),
            "a malformed record is still refused"
        );
    }
}
