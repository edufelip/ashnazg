//! Experimental, local-only Google Android CLI bridge. Never register the
//! independent aglose implementation here. Never shell out for UI actions.
use crate::session::{Backend, ClientKind, LeaseAuthority, LeaseFence, Operation};
use anyhow::{Context, Result, bail, ensure};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::{self, BufRead, BufReader, Read, Write},
    os::unix::{
        fs::{FileTypeExt, MetadataExt, OpenOptionsExt, PermissionsExt},
        net::UnixStream,
    },
    path::{Path, PathBuf},
    process::Stdio,
    time::{Duration, Instant},
};
use tokio::process::{Child, Command};

const MAX_FRAME: usize = 8 * 1024 * 1024;
const FIXTURE: &str = "dev.ashnazg.fixture";
const PINNED_CLI_VERSION: &str = "android apksim 0.1.0";
const PROBE_OUTPUT_LIMIT: usize = 64 * 1024;
const PROBE_TIMEOUT: Duration = Duration::from_secs(5);
const INSTALL_TIMEOUT: Duration = Duration::from_secs(120);
const READINESS_TIMEOUT: Duration = Duration::from_secs(15);
const CONTROL_READ_TIMEOUT: Duration = Duration::from_secs(5);
const CONTROL_WRITE_TIMEOUT: Duration = Duration::from_secs(3);
const STOP_TIMEOUT: Duration = Duration::from_secs(5);

/// The only version/capability surface accepted by this opt-in adapter.
///
/// These values are intentionally kept as a local contract.  The CLI is
/// probed before an instance is started; a version or command-surface change
/// therefore disables the adapter instead of being guessed at runtime.
pub const APKSIM_VERSION: &str = PINNED_CLI_VERSION;

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct ProbeOutput {
    pub version: String,
    pub help: String,
}

pub fn validate_probe(output: &ProbeOutput, expected_version: &str) -> Result<()> {
    ensure!(
        output.version.trim() == expected_version,
        "APKSim CLI version drift"
    );
    for marker in ["--instance", "dump-views", "control.sock"] {
        ensure!(
            output.help.split_whitespace().any(|token| token == marker),
            "APKSim CLI command surface drift"
        );
    }
    Ok(())
}

fn private_dir(path: &Path, owner: u32) -> Result<()> {
    let metadata = fs::symlink_metadata(path)?;
    ensure!(
        metadata.file_type().is_dir(),
        "APKSim private path is not a directory"
    );
    ensure!(
        metadata.uid() == owner,
        "APKSim private path owner mismatch"
    );
    ensure!(
        metadata.mode() & 0o777 == 0o700,
        "APKSim private path permissions"
    );
    Ok(())
}

fn create_private_dir(path: &Path, owner: u32) -> Result<()> {
    match fs::symlink_metadata(path) {
        Ok(metadata) => ensure!(
            metadata.file_type().is_dir(),
            "APKSim private path is not a directory"
        ),
        Err(error) if error.kind() == io::ErrorKind::NotFound => fs::create_dir(path)?,
        Err(error) => return Err(error.into()),
    }
    fs::set_permissions(path, fs::Permissions::from_mode(0o700))?;
    private_dir(path, owner)
}

fn private_socket(path: &Path, owner: u32) -> Result<()> {
    let metadata = fs::symlink_metadata(path)?;
    ensure!(metadata.file_type().is_socket(), "invalid control socket");
    ensure!(metadata.uid() == owner, "invalid control socket owner");
    ensure!(
        metadata.mode() & 0o777 == 0o600,
        "invalid control socket permissions"
    );
    Ok(())
}

fn prepare_socket_parent(home: &Path, instance: &str) -> Result<()> {
    let owner = fs::symlink_metadata(home)?.uid();
    private_dir(home, owner)?;
    let apksim = home.join(".apksim");
    let run = apksim.join("run");
    let instance_dir = run.join(instance);
    create_private_dir(&apksim, owner)?;
    create_private_dir(&run, owner)?;
    create_private_dir(&instance_dir, owner)?;
    Ok(())
}

fn validate_dump_envelope<'a>(
    dump: &'a Value,
    package: &str,
    instance: &str,
) -> Result<&'a [Value]> {
    ensure!(
        dump["package"].as_str() == Some(package),
        "wrong APKSim package"
    );
    ensure!(
        dump["instance"].as_str() == Some(instance),
        "wrong APKSim instance"
    );
    dump["windows"]
        .as_array()
        .map(Vec::as_slice)
        .context("missing APKSim windows")
}

fn has_precise_foreground(dump: &Value, package: &str, instance: &str) -> Result<bool> {
    let windows = validate_dump_envelope(dump, package, instance)?;
    Ok(windows.iter().any(|window| {
        window["focused"] == true
            && window["package"].as_str() == Some(package)
            && window["instance"].as_str() == Some(instance)
            && window["root"].is_object()
    }))
}

fn is_transient_socket_error(error: &anyhow::Error) -> bool {
    error.chain().any(|cause| {
        cause.downcast_ref::<io::Error>().is_some_and(|io_error| {
            matches!(
                io_error.kind(),
                io::ErrorKind::NotFound
                    | io::ErrorKind::ConnectionRefused
                    | io::ErrorKind::TimedOut
                    | io::ErrorKind::WouldBlock
            )
        })
    })
}

async fn terminate_child(child: &mut Child) -> Result<()> {
    if child.try_wait()?.is_none() {
        child.kill().await?;
    }
    tokio::time::timeout(STOP_TIMEOUT, child.wait())
        .await
        .map_err(|_| anyhow::anyhow!("APKSim child cleanup timeout"))??;
    Ok(())
}

fn best_effort_release(authority: &LeaseAuthority, fence: &LeaseFence) {
    if authority.drain(fence).is_ok() && authority.confirm_drained(fence).is_ok() {
        let _ = authority.release(fence);
    }
}

fn keep_first_failure(failure: &mut Option<anyhow::Error>, result: Result<()>) {
    if failure.is_none() {
        *failure = result.err();
    }
}

fn receive<R: Read>(mut reader: BufReader<R>) -> Result<Vec<u8>> {
    let mut line = String::new();
    reader.by_ref().take(32).read_line(&mut line)?;
    let length = line
        .strip_prefix("OK ")
        .and_then(|s| s.strip_suffix('\n'))
        .context("invalid control header")?;
    ensure!(
        !length.is_empty() && length.bytes().all(|b| b.is_ascii_digit()),
        "invalid frame size"
    );
    let size: usize = length.parse()?;
    ensure!(size <= MAX_FRAME, "frame exceeds limit");
    let mut payload = vec![0; size];
    reader.read_exact(&mut payload)?;
    ensure!(reader.buffer().is_empty(), "trailing frame data");
    Ok(payload)
}

fn instance_name(id: &str) -> Result<String> {
    ensure!(
        id.len() == 32 && id.bytes().all(|x| x.is_ascii_hexdigit()),
        "invalid session ID"
    );
    Ok(format!("{FIXTURE}-{id}"))
}

/// Constructed at the local CLI boundary, independently of workload data.
pub struct LocalApproval {
    executable: PathBuf,
    executable_digest: String,
    fixture_digest: String,
}

impl LocalApproval {
    pub fn explicit(
        executable: &Path,
        executable_digest: &str,
        fixture_digest: &str,
    ) -> Result<Self> {
        ensure!(
            executable.is_absolute() && executable.canonicalize()? == executable,
            "expected pinned absolute CLI"
        );
        for digest in [executable_digest, fixture_digest] {
            ensure!(
                digest.len() == 64 && digest.bytes().all(|b| b.is_ascii_hexdigit()),
                "invalid digest"
            );
        }
        Ok(Self {
            executable: executable.to_owned(),
            executable_digest: executable_digest.into(),
            fixture_digest: fixture_digest.into(),
        })
    }

    fn check(&self) -> Result<()> {
        let file = fs::OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(&self.executable)?;
        let info = file.metadata()?;
        ensure!(
            info.is_file()
                && info.len() <= 512 << 20
                && info.mode() & 0o022 == 0
                && info.mode() & 0o111 != 0,
            "unapproved Android CLI permissions"
        );
        let mut hash = Sha256::new();
        let mut source = file.take((512 << 20) + 1);
        let mut buf = [0u8; 65536];
        let mut size = 0u64;
        loop {
            let n = source.read(&mut buf)?;
            if n == 0 {
                break;
            }
            hash.update(&buf[..n]);
            size += n as u64;
        }
        let digest = hash
            .finalize()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>();
        ensure!(
            size == info.len() && digest == self.executable_digest,
            "unapproved Android CLI digest"
        );
        Ok(())
    }

    async fn probe_command(&self, home: &Path, args: &[&str]) -> Result<String> {
        let mut command = Command::new(&self.executable);
        command
            .args(args)
            .env_clear()
            .env("HOME", home)
            .env("TMPDIR", home)
            .env("PATH", "/usr/bin:/bin")
            .env("ANDROID_CLI_APKSIM", "1")
            .current_dir(home)
            .kill_on_drop(true)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        let child = command.spawn()?;
        let output = tokio::time::timeout(PROBE_TIMEOUT, child.wait_with_output())
            .await
            .map_err(|_| anyhow::anyhow!("APKSim CLI probe timeout"))??;
        ensure!(output.status.success(), "APKSim CLI probe failed");
        ensure!(
            output.stdout.len().saturating_add(output.stderr.len()) <= PROBE_OUTPUT_LIMIT,
            "APKSim CLI probe output exceeds limit"
        );
        let mut text = String::from_utf8(output.stdout)?;
        text.push_str(&String::from_utf8(output.stderr)?);
        Ok(text)
    }

    async fn probe(&self, home: &Path) -> Result<ProbeOutput> {
        let version = self
            .probe_command(home, &["apksim", "--", "--version"])
            .await?;
        let help = self
            .probe_command(home, &["apksim", "--", "--help"])
            .await?;
        let output = ProbeOutput { version, help };
        validate_probe(&output, PINNED_CLI_VERSION)?;
        Ok(output)
    }
}

pub struct Instance {
    home: tempfile::TempDir,
    child: Child,
    package: String,
    instance: String,
    fence: LeaseFence,
    authority: LeaseAuthority,
}

impl Instance {
    /// Opt-in qualification lane. Host support and live readiness are separate checks.
    pub async fn start(
        approval: LocalApproval,
        fixture: &Path,
        authority: LeaseAuthority,
        fence: LeaseFence,
    ) -> Result<Self> {
        ensure!(
            cfg!(all(target_os = "macos", target_arch = "aarch64")),
            "google-apksim unavailable on this host"
        );
        let handle = authority.assert_current(&fence, Operation::Start)?;
        ensure!(
            handle.backend == Backend::GoogleApkSim && handle.client_kind == ClientKind::Cli,
            "local CLI lease required"
        );
        let instance = instance_name(&fence.session_id)?;
        let home = tempfile::Builder::new().prefix("az").tempdir_in("/tmp")?;
        let home_owner = fs::symlink_metadata(home.path())?.uid();
        fs::set_permissions(home.path(), fs::Permissions::from_mode(0o700))?;
        private_dir(home.path(), home_owner)?;
        prepare_socket_parent(home.path(), &instance)?;
        approval.check()?;
        approval.probe(home.path()).await?;
        approval.check()?;
        let staged = home.path().join("fixture.apk");
        let input = fs::OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(fixture)?;
        let limit = 128u64 << 20;
        ensure!(
            input.metadata()?.is_file() && input.metadata()?.len() <= limit,
            "unsupported APK"
        );
        let mut out = fs::OpenOptions::new()
            .mode(0o600)
            .write(true)
            .create_new(true)
            .open(&staged)?;
        ensure!(
            std::io::copy(&mut input.take(limit + 1), &mut out)? <= limit,
            "unsupported APK"
        );
        out.sync_all()?;
        drop(out);
        let report = crate::apk_doctor::diagnose(&staged)?;
        ensure!(
            report.package == FIXTURE && report.sha256 == approval.fixture_digest,
            "fixture identity mismatch"
        );
        let command = || {
            let mut cmd = Command::new(&approval.executable);
            cmd.env_clear()
                .env("HOME", home.path())
                .env("TMPDIR", home.path())
                .env("PATH", "/usr/bin:/bin")
                .env("ANDROID_CLI_APKSIM", "1")
                .current_dir(home.path())
                .kill_on_drop(true)
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null());
            cmd
        };
        let mut attached = false;
        let child = async {
            authority.mark_attached(&fence)?;
            attached = true;
            authority.assert_current(&fence, Operation::Install)?;
            let status = tokio::time::timeout(
                INSTALL_TIMEOUT,
                command()
                    .args(["apksim", "--", "install", "--instance", &instance])
                    .arg(staged)
                    .status(),
            )
            .await
            .map_err(|_| anyhow::anyhow!("APKSim installation timeout"))??;
            ensure!(status.success(), "APKSim installation failed");
            approval.check()?;
            authority.assert_current(&fence, Operation::Launch)?;
            Ok::<Child, anyhow::Error>(
                command()
                    .args([
                        "apksim",
                        "--",
                        "run",
                        FIXTURE,
                        "--instance",
                        &instance,
                        "--headless",
                    ])
                    .spawn()?,
            )
        }
        .await;
        let child = match child {
            Ok(child) => child,
            Err(error) => {
                if attached {
                    best_effort_release(&authority, &fence);
                }
                return Err(error);
            }
        };
        let mut live = Self {
            home,
            child,
            package: FIXTURE.to_owned(),
            instance,
            authority,
            fence,
        };
        match live.wait_ready().await {
            Ok(()) => Ok(live),
            Err(error) => {
                let authority = live.authority.clone();
                let fence = live.fence.clone();
                if live.abort().await.is_ok() {
                    best_effort_release(&authority, &fence);
                } else {
                    let _ = authority.drain(&fence);
                }
                Err(error)
            }
        }
    }

    fn socket_path(&self) -> PathBuf {
        self.home
            .path()
            .join(".apksim/run")
            .join(&self.instance)
            .join("control.sock")
    }

    fn checked_socket_path(&self) -> Result<PathBuf> {
        let home = self.home.path();
        let owner = fs::symlink_metadata(home)?.uid();
        private_dir(home, owner)?;
        private_dir(&home.join(".apksim"), owner)?;
        private_dir(&home.join(".apksim/run"), owner)?;
        let parent = home.join(".apksim/run").join(&self.instance);
        private_dir(&parent, owner)?;

        let path = parent.join("control.sock");
        let socket_metadata = fs::symlink_metadata(&path)?;
        ensure!(
            socket_metadata.file_type().is_socket(),
            "invalid control socket"
        );
        ensure!(
            socket_metadata.uid() == owner,
            "invalid control socket owner"
        );
        fs::set_permissions(&path, fs::Permissions::from_mode(0o600))?;
        private_socket(&path, owner)?;
        let expected = fs::canonicalize(home)?
            .join(".apksim/run")
            .join(&self.instance)
            .join("control.sock");
        ensure!(
            fs::canonicalize(&path)? == expected,
            "invalid control socket path"
        );
        Ok(path)
    }

    async fn wait_ready(&mut self) -> Result<()> {
        let deadline = Instant::now() + READINESS_TIMEOUT;
        loop {
            ensure!(
                self.child.try_wait()?.is_none(),
                "APKSim exited before readiness"
            );
            if self.socket_path().exists() {
                match self.raw_snapshot() {
                    Ok(dump) if has_precise_foreground(&dump, &self.package, &self.instance)? => {
                        return Ok(());
                    }
                    Ok(_) => {}
                    Err(error) if is_transient_socket_error(&error) => {}
                    Err(error) => return Err(error),
                }
            }
            let now = Instant::now();
            if now >= deadline {
                bail!("APKSim readiness timeout");
            }
            tokio::time::sleep((deadline - now).min(Duration::from_millis(100))).await;
        }
    }

    async fn wait_socket_gone(&self) -> bool {
        let deadline = Instant::now() + STOP_TIMEOUT;
        loop {
            if !self.socket_path().exists() {
                return true;
            }
            let now = Instant::now();
            if now >= deadline {
                return false;
            }
            tokio::time::sleep((deadline - now).min(Duration::from_millis(50))).await;
        }
    }

    async fn abort(mut self) -> Result<()> {
        terminate_child(&mut self.child).await?;
        ensure!(
            self.wait_socket_gone().await,
            "unverified instance disposal"
        );
        Ok(())
    }

    fn send(&self, operation: Operation, line: &str) -> Result<Vec<u8>> {
        ensure!(
            line.len() <= 8192 && !line.contains(['\r', '\n', '\0']),
            "invalid control command"
        );
        let guard = self.authority.begin_operation(&self.fence, operation)?;
        guard.check()?;
        let path = self.checked_socket_path()?;
        let mut socket = UnixStream::connect(&path)?;
        socket.set_read_timeout(Some(CONTROL_READ_TIMEOUT))?;
        socket.set_write_timeout(Some(CONTROL_WRITE_TIMEOUT))?;
        writeln!(socket, "{line}")?;
        let response = receive(BufReader::new(socket))?;
        guard.check()?;
        Ok(response)
    }

    fn raw_snapshot(&self) -> Result<Value> {
        let dump: Value = serde_json::from_slice(&self.send(Operation::Tree, "dump-views")?)?;
        validate_dump_envelope(&dump, &self.package, &self.instance)?;
        Ok(dump)
    }

    pub fn snapshot(&self) -> Result<Value> {
        let dump = self.raw_snapshot()?;
        ensure!(
            has_precise_foreground(&dump, &self.package, &self.instance)?,
            "wrong APKSim foreground"
        );
        Ok(dump)
    }
    pub fn screenshot(&self) -> Result<Vec<u8>> {
        let png = self.send(Operation::Screenshot, "screenshot")?;
        ensure!(png.starts_with(b"\x89PNG\r\n\x1a\n"), "invalid screenshot");
        Ok(png)
    }
    pub fn tap(&self, x: u16, y: u16) -> Result<()> {
        self.snapshot()?;
        self.send(Operation::Input, &format!("input tap {x} {y}"))?;
        Ok(())
    }
    pub fn type_text(&self, value: &str) -> Result<()> {
        ensure!(value.len() <= 1024, "text too long");
        self.snapshot()?;
        self.send(
            Operation::Input,
            &format!("input text {}", serde_json::to_string(value)?),
        )?;
        Ok(())
    }
    pub async fn stop(mut self) -> Result<()> {
        let mut failure = self
            .authority
            .assert_current(&self.fence, Operation::Stop)
            .err();
        if failure.is_none() {
            failure = self.send(Operation::Stop, "quit").err();
        }
        if failure.is_none() {
            if let Err(error) = terminate_child(&mut self.child).await {
                failure = Some(error);
            }
        } else {
            let _ = terminate_child(&mut self.child).await;
        }

        let socket_gone = self.wait_socket_gone().await;
        if !socket_gone && failure.is_none() {
            failure = Some(anyhow::anyhow!("unverified instance disposal"));
        }
        if socket_gone && failure.is_none() {
            if let Err(error) = self.authority.drain(&self.fence) {
                keep_first_failure(&mut failure, Err(error));
            } else if let Err(error) = self.authority.confirm_drained(&self.fence) {
                keep_first_failure(&mut failure, Err(error));
            } else if let Err(error) = self.authority.release(&self.fence) {
                keep_first_failure(&mut failure, Err(error));
            }
        } else {
            // Keep the lease unreleased when cleanup or the owned socket was
            // not proven safe. This is deliberately fail-closed for recovery.
            let _ = self.authority.drain(&self.fence);
        }
        if let Some(error) = failure {
            return Err(error);
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::net::UnixListener;
    #[test]
    fn bounded_frames() {
        assert_eq!(receive(BufReader::new(&b"OK 3\nabc"[..])).unwrap(), b"abc");
        for bad in [
            "OK 3\nab",
            "OK -1\n",
            "ERR private details\n",
            "OK 2\nabc",
            "OK 99999999999\n",
            "OK 2",
        ] {
            assert!(receive(BufReader::new(bad.as_bytes())).is_err());
        }
    }
    #[test]
    fn package_and_run_both_participate_in_instance_identity() {
        let a = instance_name(&"a".repeat(32)).unwrap();
        assert!(a.starts_with(FIXTURE));
        assert_ne!(a, instance_name(&"b".repeat(32)).unwrap());
        assert!(instance_name("../socket").is_err());
    }

    #[test]
    fn probe_rejects_version_or_command_surface_drift() {
        let ok = ProbeOutput {
            version: APKSIM_VERSION.into(),
            help: "--instance dump-views control.sock".into(),
        };
        assert!(validate_probe(&ok, APKSIM_VERSION).is_ok());

        let wrong = ProbeOutput {
            version: "android apksim 0.2.0".into(),
            help: ok.help.clone(),
        };
        assert!(validate_probe(&wrong, APKSIM_VERSION).is_err());

        let missing = ProbeOutput {
            version: ok.version,
            help: "--instance".into(),
        };
        assert!(validate_probe(&missing, APKSIM_VERSION).is_err());
    }

    #[test]
    fn private_socket_parent_requires_0700_and_socket_requires_0600() {
        // Use the same short parent as the adapter, independent of a long build TMPDIR.
        let home = tempfile::Builder::new()
            .prefix("az")
            .tempdir_in("/tmp")
            .unwrap();
        let owner = fs::symlink_metadata(home.path()).unwrap().uid();
        fs::set_permissions(home.path(), fs::Permissions::from_mode(0o700)).unwrap();
        prepare_socket_parent(
            home.path(),
            "dev.ashnazg.fixture-0123456789abcdef0123456789abcdef",
        )
        .unwrap();
        let parent = home
            .path()
            .join(".apksim/run/dev.ashnazg.fixture-0123456789abcdef0123456789abcdef");
        private_dir(&parent, owner).unwrap();
        fs::set_permissions(&parent, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(private_dir(&parent, owner).is_err());

        fs::set_permissions(&parent, fs::Permissions::from_mode(0o700)).unwrap();
        let socket_path = parent.join("control.sock");
        let _listener = UnixListener::bind(&socket_path).unwrap();
        fs::set_permissions(&socket_path, fs::Permissions::from_mode(0o600)).unwrap();
        private_socket(&socket_path, owner).unwrap();
        fs::set_permissions(&socket_path, fs::Permissions::from_mode(0o660)).unwrap();
        assert!(private_socket(&socket_path, owner).is_err());
    }

    #[test]
    fn foreground_requires_exact_package_and_instance_not_a_title_prefix() {
        let package = FIXTURE;
        let instance = "dev.ashnazg.fixture-0123456789abcdef0123456789abcdef";
        let titled_only = serde_json::json!({
            "package": package,
            "instance": instance,
            "windows": [{
                "focused": true,
                "title": "dev.ashnazg.fixture/Counter",
                "root": {}
            }]
        });
        assert!(!has_precise_foreground(&titled_only, package, instance).unwrap());

        let exact = serde_json::json!({
            "package": package,
            "instance": instance,
            "windows": [{
                "focused": true,
                "package": package,
                "instance": instance,
                "title": "untrusted title",
                "root": {}
            }]
        });
        assert!(has_precise_foreground(&exact, package, instance).unwrap());

        let wrong_instance = serde_json::json!({
            "package": package,
            "instance": "dev.ashnazg.fixture-other",
            "windows": []
        });
        assert!(has_precise_foreground(&wrong_instance, package, instance).is_err());
    }
}
