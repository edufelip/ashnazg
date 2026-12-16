#![cfg(unix)]

use std::process::Stdio;
use std::time::Duration;

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
use anyhow::{Context, ensure};
#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
use tokio::process::Child;
use tokio::process::Command;

fn cli() -> Command {
    let mut command = Command::new(env!("CARGO_BIN_EXE_ashnazg"));
    // No HOME means even a stamped test binary must fail before acquisition.
    // These actual-CLI fixtures never download assets or launch a VM.
    command
        .env_clear()
        .arg("mcp")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .kill_on_drop(true);
    command
}

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
async fn terminate(mut child: Child) -> anyhow::Result<std::process::ExitStatus> {
    if child.try_wait()?.is_none() {
        let pid = child.id().context("owned CLI process missing")?;
        // SAFETY: this is the fixture's still-owned child, not a supplied PID.
        ensure!(
            unsafe { libc::kill(pid as libc::pid_t, libc::SIGTERM) } == 0,
            "cannot terminate owned CLI"
        );
    }
    match tokio::time::timeout(Duration::from_secs(5), child.wait()).await {
        Ok(status) => Ok(status?),
        Err(_) => {
            child.start_kill()?;
            child.wait().await?;
            anyhow::bail!("CLI required forced stop instead of joined signal cleanup")
        }
    }
}

#[tokio::test]
async fn explicit_invalid_token_does_not_fall_back_to_native() {
    use std::os::unix::ffi::OsStringExt;
    for value in [
        std::ffi::OsString::new(),
        std::ffi::OsString::from_vec(vec![0xff]),
    ] {
        let output = tokio::time::timeout(
            Duration::from_secs(5),
            cli().env("ASHNAZG_TOKEN", value).output(),
        )
        .await
        .unwrap()
        .unwrap();
        assert!(!output.status.success());
        assert!(output.stdout.is_empty());
        let error = String::from_utf8_lossy(&output.stderr);
        assert!(error.contains("ASHNAZG_TOKEN"));
        assert!(!error.contains("native runtime initialization"));
    }
}

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
async fn reply(
    reader: &mut BufReader<tokio::process::ChildStdout>,
    id: u64,
) -> anyhow::Result<serde_json::Value> {
    tokio::time::timeout(Duration::from_secs(5), async {
        loop {
            let mut line = String::new();
            ensure!(
                reader.read_line(&mut line).await? > 0,
                "CLI closed before MCP reply"
            );
            let value: serde_json::Value = serde_json::from_str(&line)?;
            if value["id"] == id {
                return Ok(value);
            }
        }
    })
    .await
    .context("MCP handshake waited for runtime startup")?
}

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
#[tokio::test]
async fn native_cli_serves_protocol_before_unavailable_runtime_and_joins_sigterm() {
    let mut child = cli().spawn().unwrap();
    let outcome: anyhow::Result<()> = async {
        let mut input = child.stdin.take().context("CLI stdin missing")?;
        let mut output = BufReader::new(child.stdout.take().context("CLI stdout missing")?);
        input.write_all(b"{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"initialize\",\"params\":{\"protocolVersion\":\"2025-11-25\",\"capabilities\":{},\"clientInfo\":{\"name\":\"cli-fixture\",\"version\":\"1\"}}}\n").await?;
        ensure!(reply(&mut output, 1).await?["result"].is_object(), "initialize failed");
        input.write_all(b"{\"jsonrpc\":\"2.0\",\"method\":\"notifications/initialized\"}\n{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/list\",\"params\":{}}\n").await?;
        ensure!(reply(&mut output, 2).await?["result"]["tools"].as_array().is_some_and(|tools| tools.len() == 5), "tool contract missing while runtime unavailable");
        input.write_all(b"{\"jsonrpc\":\"2.0\",\"id\":3,\"method\":\"tools/call\",\"params\":{\"name\":\"ui_snapshot\",\"arguments\":{}}}\n").await?;
        let failure = reply(&mut output, 3).await?;
        ensure!(failure["error"].is_object() || failure["result"]["isError"] == true, "runtime unavailable must not return a successful tool result");
        // Keep the client input open across signal cleanup; EOF is not what
        // unblocks inherited stdin in this fixture.
        let status = terminate_signal(&mut child).await?;
        ensure!(status.code() == Some(1), "unavailable runtime must exit with its startup failure after joined signal cleanup: {status}");
        drop(input);
        Ok(())
    }.await;
    let cleanup = terminate(child).await;
    outcome.unwrap();
    cleanup.unwrap();
}

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
async fn terminate_signal(child: &mut Child) -> anyhow::Result<std::process::ExitStatus> {
    let pid = child.id().context("CLI exited before signal cleanup")?;
    ensure!(
        unsafe { libc::kill(pid as libc::pid_t, libc::SIGTERM) } == 0,
        "owned signal failed"
    );
    tokio::time::timeout(Duration::from_secs(5), child.wait())
        .await
        .context("native CLI signal cleanup timed out")?
        .context("cannot reap CLI")
}

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
#[tokio::test]
async fn native_cli_sigterm_cancels_a_test_owned_terminal_without_enter() {
    use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
    let (mut master, mut slave) = (-1, -1);
    assert_eq!(
        unsafe {
            libc::openpty(
                &mut master,
                &mut slave,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                std::ptr::null_mut(),
            )
        },
        0
    );
    let master = unsafe { OwnedFd::from_raw_fd(master) };
    let slave = unsafe { OwnedFd::from_raw_fd(slave) };
    for fd in [master.as_raw_fd(), slave.as_raw_fd()] {
        let flags = unsafe { libc::fcntl(fd, libc::F_GETFD) };
        assert_eq!(
            unsafe { libc::fcntl(fd, libc::F_SETFD, flags | libc::FD_CLOEXEC) },
            0
        );
    }
    let mut child = cli()
        .stdin(std::fs::File::from(slave.try_clone().unwrap()))
        .stdout(std::fs::File::from(slave))
        .spawn()
        .unwrap();
    let outcome: anyhow::Result<()> = async {
        let mut errors = BufReader::new(child.stderr.take().context("CLI stderr missing")?);
        tokio::time::timeout(Duration::from_secs(5), async {
            loop {
                let mut line = String::new();
                ensure!(
                    errors.read_line(&mut line).await? > 0,
                    "CLI closed before starting its initializer"
                );
                if line.contains("native runtime initialization failed") {
                    return Ok::<(), anyhow::Error>(());
                }
            }
        })
        .await
        .context("native initializer did not start while terminal input was idle")??;
        let status = terminate_signal(&mut child).await?;
        // Signal delivery may race the initializer's error handoff. Require
        // normal completion, not a particular ordering of those two events.
        ensure!(
            matches!(status.code(), Some(0 | 1)),
            "terminal cleanup must return normally: {status}"
        );
        let mut remaining = String::new();
        errors.read_to_string(&mut remaining).await?;
        ensure!(
            !remaining.contains("bridge cleanup failed")
                && !remaining.contains("signal owner cleanup failed"),
            "transport or signal cleanup failed"
        );
        Ok(())
    }
    .await;
    let cleanup = terminate(child).await;
    drop(master);
    outcome.unwrap();
    cleanup.unwrap();
}

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
#[tokio::test]
async fn native_http_rejects_listener_or_bearer_before_initialization() {
    for (bind, token) in [
        ("0.0.0.0:0", "test-bearer"),
        ("127.0.0.1:0", ""),
        ("127.0.0.1:0", "bad\nheader"),
    ] {
        let result = tokio::time::timeout(
            Duration::from_secs(5),
            cli()
                .args(["--http", bind])
                .env("ASHNAZG_HTTP_TOKEN", token)
                .output(),
        )
        .await
        .unwrap()
        .unwrap();
        assert!(!result.status.success());
        assert!(result.stdout.is_empty());
        assert!(
            !String::from_utf8_lossy(&result.stderr)
                .contains("native runtime initialization failed")
        );
    }
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let result = tokio::time::timeout(
        Duration::from_secs(5),
        cli()
            .args(["--http", &listener.local_addr().unwrap().to_string()])
            .env("ASHNAZG_HTTP_TOKEN", "test-bearer")
            .output(),
    )
    .await
    .unwrap()
    .unwrap();
    assert!(!result.status.success());
    assert!(
        !String::from_utf8_lossy(&result.stderr).contains("native runtime initialization failed")
    );
}

#[cfg(all(target_os = "linux", target_arch = "x86_64"))]
mod linux_sim {
    use std::{
        fs,
        os::{
            fd::{AsRawFd, FromRawFd, OwnedFd},
            unix::fs::PermissionsExt,
        },
        path::PathBuf,
        process::{Child, Command, Output, Stdio},
        thread,
        time::{Duration, Instant},
    };

    const READY_BACKEND: &str = r#"trap 'echo interrupted; exit 0' INT
echo 'iOS simulator is up'
for i in {1..150}; do sleep 0.1; done
"#;

    struct Fixture {
        root: tempfile::TempDir,
        state: PathBuf,
        fake_manager: bool,
    }

    impl Fixture {
        fn new(backend: &str, fake_manager: bool) -> Self {
            let root = tempfile::tempdir().unwrap();
            let p2 = root.path().join("p2");
            fs::create_dir_all(p2.join("live-display")).unwrap();
            fs::write(p2.join("live-display/ctl.py"), "").unwrap();
            fs::write(p2.join("sim-ctl.sh"), "").unwrap();
            fs::write(p2.join("run-sim.sh"), backend).unwrap();
            if fake_manager {
                for command in ["systemd-run", "systemctl"] {
                    let path = root.path().join(command);
                    fs::write(&path, include_str!("fixtures/linux-sim-systemd.py")).unwrap();
                    fs::set_permissions(path, fs::Permissions::from_mode(0o755)).unwrap();
                }
            }
            let state = root.path().join("ashnazg/linux-sim");
            Self {
                root,
                state,
                fake_manager,
            }
        }

        fn run(&self, args: &[&str], ignore_int: bool) -> Output {
            let mut command = if ignore_int {
                // Noninteractive shells can run background jobs with SIGINT ignored.
                self.shell_command("trap '' INT; exec \"$@\"")
            } else {
                Command::new(env!("CARGO_BIN_EXE_ashnazg"))
            };
            self.configure(&mut command, args).output().unwrap()
        }

        fn shell_command(&self, script: &str) -> Command {
            let mut shell = Command::new("/bin/bash");
            shell
                .args(["-c", script, "fixture"])
                .arg(env!("CARGO_BIN_EXE_ashnazg"));
            shell
        }

        fn configure<'a>(&self, command: &'a mut Command, args: &[&str]) -> &'a mut Command {
            if self.fake_manager {
                command.env_clear().env(
                    "PATH",
                    format!("{}:/usr/bin:/bin", self.root.path().display()),
                );
            } else {
                command
                    .env("PATH", "/usr/bin:/bin")
                    .env("R", self.root.path().join("wrong-backend"))
                    .env_remove("SSH_CONNECTION");
            }
            command
                .current_dir(self.root.path())
                .args(["linux-sim", "--root"])
                .arg(self.root.path())
                .args(args)
                .env("XDG_STATE_HOME", self.root.path())
        }

        fn record(&self) -> serde_json::Value {
            serde_json::from_slice(&fs::read(self.state.join("session.json")).unwrap()).unwrap()
        }

        fn assert_unrecorded(&self) {
            assert!(!self.state.join("session.json").exists());
            assert!(!self.state.join("session.pid").exists());
        }
    }

    impl Drop for Fixture {
        fn drop(&mut self) {
            if self.fake_manager {
                let _ = fs::remove_file(self.root.path().join("fail-stop"));
            }
            if self.state.join("session.json").exists() {
                let _ = self.run(&["stop"], false);
            }
        }
    }

    struct OwnedChild(Child);

    impl Drop for OwnedChild {
        fn drop(&mut self) {
            let _ = self.0.kill();
            let _ = self.0.wait();
        }
    }

    fn assert_success(output: Output) {
        assert!(output.status.success(), "{output:?}");
    }

    #[test]
    fn linux_sim_warm_commands_use_the_selected_backend_despite_inherited_r() {
        let fixture = Fixture::new("", false);
        fs::write(
            fixture.root.path().join("p2/sim-ctl.sh"),
            r#"[[ "$R" == "$PWD" && "$R/p2/sim-ctl.sh" == "$0" ]] || exit 9
echo "$1"
"#,
        )
        .unwrap();
        for verb in ["install", "reset"] {
            let output = fixture.run(&[verb, "Fake.app"], false);
            assert_eq!(output.stdout, format!("{verb}\n").as_bytes());
            assert_success(output);
        }
    }

    #[test]
    fn linux_sim_background_start_aborts_on_default_probe_timeout() {
        let fixture = Fixture::new(
            r#"trap 'echo interrupted; exit 130' INT
echo 'A5_LAUNCH install call returned; waiting for completion'
echo 'warning: app launch exited 124; see tool.stdout'
echo 'iOS simulator is up'
echo '   app    : probe   (exit=124)'
for i in {1..40}; do sleep 0.1; done
"#,
            true,
        );
        let run = fixture.run(&["start", "--timeout", "15"], true);
        let err = String::from_utf8_lossy(&run.stderr);
        assert!(!run.status.success());
        assert!(err.contains("app install timed out (exit 124)"), "{err}");
        fixture.assert_unrecorded();
        let log = fs::read_to_string(fixture.state.join("session.log")).unwrap();
        assert!(log.contains("interrupted"), "{log}");
    }

    #[test]
    fn linux_sim_retries_stop_and_replaces_stale_record_without_signalling_an_unrelated_pid() {
        let fixture = Fixture::new(READY_BACKEND, true);
        let mut unrelated = OwnedChild(Command::new("/bin/sleep").arg("45").spawn().unwrap());
        let start = ["start", "--no-app", "--timeout", "15"];
        assert_success(fixture.run(&start, false));

        let record_path = fixture.state.join("session.json");
        let pid_path = fixture.state.join("session.pid");
        let first_record = fs::read(&record_path).unwrap();
        let first = fixture.record();
        let fake_unit: serde_json::Value =
            serde_json::from_slice(&fs::read(fixture.root.path().join("fake-unit.json")).unwrap())
                .unwrap();
        assert_eq!(first["unit"], fake_unit["unit"]);
        assert_eq!(
            first["root"].as_str().unwrap(),
            fixture
                .root
                .path()
                .canonicalize()
                .unwrap()
                .to_str()
                .unwrap()
        );
        assert_eq!(first["ready"], true);
        let first_pid = fs::read_to_string(&pid_path).unwrap();
        assert_eq!(
            first_pid.trim().parse::<u64>().unwrap(),
            fake_unit["pid"].as_u64().unwrap()
        );

        let duplicate = fixture.run(&start, false);
        assert!(!duplicate.status.success(), "{duplicate:?}");
        let starts = fixture.root.path().join("starts");
        assert_eq!(fs::read_to_string(&starts).unwrap().lines().count(), 1);
        assert_eq!(fs::read(&record_path).unwrap(), first_record);

        // Overwrite only the diagnostic PID. The unit record still owns the session.
        fs::write(&pid_path, unrelated.0.id().to_string()).unwrap();
        let fail_stop = fixture.root.path().join("fail-stop");
        fs::write(&fail_stop, "").unwrap();
        let failed = fixture.run(&["stop"], false);
        assert!(!failed.status.success(), "{failed:?}");
        assert!(String::from_utf8_lossy(&failed.stderr).contains("fixture stop failure"));
        assert_eq!(fs::read(&record_path).unwrap(), first_record);
        assert!(unrelated.0.try_wait().unwrap().is_none());

        fs::remove_file(&fail_stop).unwrap();
        assert_success(fixture.run(&["stop"], false));
        fixture.assert_unrecorded();
        let log = fs::read_to_string(fixture.state.join("session.log")).unwrap();
        assert!(log.contains("interrupted"), "{log}");
        assert!(unrelated.0.try_wait().unwrap().is_none());

        // Restore the collected unit's record with a live, unrelated diagnostic PID.
        fs::write(&record_path, first_record).unwrap();
        fs::write(&pid_path, unrelated.0.id().to_string()).unwrap();
        assert_success(fixture.run(&start, false));
        assert_ne!(fixture.record()["unit"], first["unit"]);
        assert_eq!(fs::read_to_string(starts).unwrap().lines().count(), 2);
        assert_success(fixture.run(&["stop"], false));
        fixture.assert_unrecorded();
        assert!(unrelated.0.try_wait().unwrap().is_none());
    }

    struct OwnHelper(OwnedFd);

    impl OwnHelper {
        fn open(pid: libc::pid_t) -> Self {
            // SAFETY: pidfd_open returns a new descriptor on success.
            let fd = unsafe { libc::syscall(libc::SYS_pidfd_open, pid, 0) } as i32;
            assert!(fd >= 0, "pidfd_open: {}", std::io::Error::last_os_error());
            Self(unsafe { OwnedFd::from_raw_fd(fd) })
        }

        fn exited(&self, timeout_ms: i32) -> bool {
            let mut fd = libc::pollfd {
                fd: self.0.as_raw_fd(),
                events: libc::POLLIN,
                revents: 0,
            };
            // An exited orphan may remain a zombie if the host's reaper is slow.
            unsafe { libc::poll(&mut fd, 1, timeout_ms) == 1 && fd.revents & libc::POLLIN != 0 }
        }
    }

    impl Drop for OwnHelper {
        fn drop(&mut self) {
            // SAFETY: the descriptor identifies the fixture's helper even if its PID was reused.
            unsafe {
                libc::syscall(
                    libc::SYS_pidfd_send_signal,
                    self.0.as_raw_fd(),
                    libc::SIGKILL,
                    std::ptr::null::<libc::siginfo_t>(),
                    0,
                );
            }
        }
    }

    const LIFECYCLE_BACKEND: &str = r#"p2=${0%/*}
[[ "$R/p2" == "$p2" ]] || exit 9
if [[ -f "$p2/slot-functions.sh" ]]; then
    # Exercise the real slot protocol without running any Darling commands.
    source "$p2/slot-functions.sh"
    mkdir -p "$R/a5" || exit 1
    exec 9>"$lock"
    flock -n 9 || exit 1
    prepare_run_slots < /proc/self/cgroup
    [[ "$owner_published" == yes ]] || exit 1
    mkdir -p "$dev" || exit 1
    touch "$dev/fixture" "$fb_shm"
    svc=fixture inspector_env=""
    publish_session_env || exit 1
fi
cleanup() {
    local rc=$?
    trap - EXIT
    trap '' INT TERM HUP
    if [[ -f "$p2/slow-cleanup" ]]; then
        sleep 2.3
        echo complete > "$p2/cleanup-complete"
    fi
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
echo "$$" > "$p2/launcher.pid.tmp"
mv "$p2/launcher.pid.tmp" "$p2/launcher.pid"
setsid bash -c 'echo "$$" > "$1.tmp"; mv "$1.tmp" "$1"; exec sleep 90' helper "$p2/helper.pid" &
if [[ -f "$p2/ready" ]]; then
    echo 'iOS simulator is up'
fi
for i in {1..600}; do
    [[ -f "$p2/exit-launcher" ]] && exit 42
    sleep 0.1
done
"#;

    const START: [&str; 4] = ["start", "--no-app", "--timeout", "15"];

    fn wait_for_file(path: &std::path::Path, timeout: Duration) -> String {
        let deadline = Instant::now() + timeout;
        loop {
            if let Ok(contents) = fs::read_to_string(path)
                && !contents.is_empty()
            {
                return contents;
            }
            assert!(Instant::now() < deadline, "timed out waiting for {path:?}");
            thread::sleep(Duration::from_millis(25));
        }
    }

    fn lifecycle_processes(fixture: &Fixture) -> (OwnHelper, OwnHelper) {
        let pid = |file| {
            wait_for_file(
                &fixture.root.path().join("p2").join(file),
                Duration::from_secs(8),
            )
            .trim()
            .parse::<libc::pid_t>()
            .unwrap()
        };
        let helper_pid = pid("helper.pid");
        let helper = OwnHelper::open(helper_pid);
        let launcher = OwnHelper::open(pid("launcher.pid"));
        assert_eq!(unsafe { libc::getsid(helper_pid) }, helper_pid);
        assert!(!launcher.exited(0), "fake launcher must be alive");
        assert!(!helper.exited(0), "detached helper must be alive");
        (launcher, helper)
    }

    fn assert_lifecycle_exited(processes: &[(&str, &OwnHelper)]) {
        let deadline = Instant::now() + Duration::from_secs(8);
        for (name, process) in processes {
            let remaining_ms = deadline
                .saturating_duration_since(Instant::now())
                .as_millis();
            assert!(
                process.exited(remaining_ms as i32),
                "{name} survived automatic cleanup"
            );
        }
    }

    #[test]
    #[ignore = "requires a real systemd user manager, delegated cgroups, and pidfd support"]
    fn linux_sim_systemd_cli_death_during_boot_cleans_session_and_allows_restart() {
        let fixture = Fixture::new(LIFECYCLE_BACKEND, false);
        let mut cli = OwnedChild(
            fixture
                .configure(&mut Command::new(env!("CARGO_BIN_EXE_ashnazg")), &START)
                .stdout(Stdio::null())
                .spawn()
                .unwrap(),
        );
        let (launcher, helper) = lifecycle_processes(&fixture);
        let stale = fixture.record();
        assert_eq!(stale["ready"], false);
        assert!(cli.0.try_wait().unwrap().is_none());
        cli.0.kill().unwrap();
        assert!(!cli.0.wait().unwrap().success());
        assert_lifecycle_exited(&[("fake launcher", &launcher), ("detached helper", &helper)]);

        fs::write(fixture.root.path().join("p2/run-sim.sh"), READY_BACKEND).unwrap();
        assert_success(fixture.run(&START, false));
        let replacement = fixture.record();
        assert_eq!(replacement["ready"], true);
        assert_ne!(replacement["unit"], stale["unit"]);
    }

    fn assert_owner_death_cleans_ready_session(canary: bool) {
        let fixture = Fixture::new(LIFECYCLE_BACKEND, false);
        let p2 = fixture.root.path().join("p2");
        fs::write(p2.join("ready"), "").unwrap();
        if canary {
            fs::write(p2.join("slow-cleanup"), "").unwrap();
        }
        let prefix = if canary { "ci-canary" } else { "ssh-owner" };
        let label = format!(
            "{prefix}-{}",
            fixture
                .root
                .path()
                .file_name()
                .unwrap()
                .to_str()
                .unwrap()
                .trim_start_matches(".")
        );
        let mut command = fixture.shell_command(
            r#"exec setsid /bin/bash -c '"$@" || exit $?; echo ready > owner-ready
for i in {1..300}; do sleep 0.1; done' owner "$@""#,
        );
        fixture.configure(
            &mut command,
            &["start", "--no-app", "--timeout", "15", "--label", &label],
        );
        if !canary {
            command.env("SSH_CONNECTION", "192.0.2.1 12345 192.0.2.2 22");
        }
        let mut owner = OwnedChild(command.spawn().unwrap());
        wait_for_file(
            &fixture.root.path().join("owner-ready"),
            Duration::from_secs(20),
        );
        let owner_pid = owner.0.id() as libc::pid_t;
        assert_eq!(unsafe { libc::getsid(owner_pid) }, owner_pid);
        let (launcher, helper) = lifecycle_processes(&fixture);
        let service = OwnHelper::open(
            fs::read_to_string(fixture.state.join("session.pid"))
                .unwrap()
                .trim()
                .parse()
                .unwrap(),
        );
        assert!(!service.exited(0), "service must survive CLI exit");
        assert_eq!(fixture.record()["ready"], true);
        assert!(owner.0.try_wait().unwrap().is_none());
        owner.0.kill().unwrap();
        assert!(!owner.0.wait().unwrap().success());
        assert_lifecycle_exited(&[
            ("service", &service),
            ("fake launcher", &launcher),
            ("detached helper", &helper),
        ]);
        if canary {
            assert_eq!(
                fs::read_to_string(p2.join("cleanup-complete")).unwrap(),
                "complete\n"
            );
        }
    }

    #[test]
    #[ignore = "requires a real systemd user manager, delegated cgroups, and pidfd support"]
    fn linux_sim_systemd_canary_owner_death_cleans_ready_session() {
        assert_owner_death_cleans_ready_session(true);
    }

    #[test]
    #[ignore = "requires a real systemd user manager, delegated cgroups, and pidfd support"]
    fn linux_sim_systemd_ssh_owner_death_cleans_ready_session() {
        assert_owner_death_cleans_ready_session(false);
    }

    #[test]
    #[ignore = "requires a real systemd user manager, delegated cgroups, and pidfd support"]
    fn linux_sim_systemd_unexpected_launcher_exit_cleans_ready_session() {
        let fixture = Fixture::new(LIFECYCLE_BACKEND, false);
        let root = fixture.root.path();
        let p2 = root.join("p2");
        fs::write(
            p2.join("slot-functions.sh"),
            include_str!("../research/ios-sim-linux/p2/run-sim.sh"),
        )
        .unwrap();
        fs::write(p2.join("ready"), "").unwrap();
        assert_success(fixture.run(&START, false));
        let (launcher, helper) = lifecycle_processes(&fixture);
        fs::write(p2.join("exit-launcher"), "").unwrap();
        assert_lifecycle_exited(&[("fake launcher", &launcher), ("detached helper", &helper)]);

        // The launcher crashed without its EXIT trap. A replacement can boot
        // only after the CLI verifies the old unit and recovers its slots.
        let marker = p2.join("run/.ashnazg-owner");
        let old_owner = fs::read(&marker).unwrap();
        fs::remove_file(p2.join("exit-launcher")).unwrap();
        assert_success(fixture.run(&START, false));
        assert_ne!(fs::read(&marker).unwrap(), old_owner);
        let devices = root.join("a5/app-launch/simdevice");
        assert!(
            fs::read_dir(&devices).unwrap().any(|e| e
                .unwrap()
                .path()
                .join("s2-live/fixture")
                .exists())
        );
        assert_success(fixture.run(&["stop"], false));
        assert!(!marker.exists());
        assert!(!devices.join("s2-live").exists());
        fixture.assert_unrecorded();
    }

    #[test]
    #[ignore = "requires a real systemd user manager, delegated cgroups, and pidfd support"]
    fn linux_sim_systemd_stop_cleans_an_orphaned_setsid_helper() {
        let fixture = Fixture::new(
            r#"trap 'echo interrupted; exit 0' INT
setsid bash -c 'echo "$$" > "$1"; exec sleep 90' helper "${0%/*}/helper.pid" &
for i in {1..50}; do
    if [[ -s "${0%/*}/helper.pid" ]]; then break; fi
    sleep 0.1
done
[[ -s "${0%/*}/helper.pid" ]] || exit 1
echo 'iOS simulator is up'
for i in {1..750}; do sleep 0.1; done
"#,
            false,
        );
        assert_success(fixture.run(&["start", "--no-app", "--timeout", "15"], false));
        let pid: libc::pid_t = fs::read_to_string(fixture.root.path().join("p2/helper.pid"))
            .unwrap()
            .trim()
            .parse()
            .unwrap();
        let helper = OwnHelper::open(pid);
        assert_eq!(
            unsafe { libc::getsid(pid) },
            pid,
            "helper must have detached"
        );
        assert!(!helper.exited(0), "helper must be alive before stop");

        assert_success(fixture.run(&["stop"], false));
        assert!(
            helper.exited(2000),
            "detached helper survived a successful stop"
        );
        assert!(
            fs::read_to_string(fixture.state.join("session.log"))
                .unwrap()
                .contains("interrupted")
        );
        fixture.assert_unrecorded();
    }
}
