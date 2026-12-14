use std::{
    env,
    ffi::OsString,
    fs::{self, OpenOptions},
    path::{Path, PathBuf},
    process::{Child, Command, ExitStatus, Stdio},
    thread,
    time::{Duration, Instant},
};

use anyhow::{Context, Result, anyhow, bail};
use clap::{Args, Subcommand, value_parser};

/// Point geometry the guest reports for the simulated screen.
const SCREEN_WIDTH: f64 = 402.0;
const SCREEN_HEIGHT: f64 = 874.0;
const READY_MARKER: &str = "iOS simulator is up";
const PID_FILE: &str = "session.pid";
const LOG_FILE: &str = "session.log";

#[derive(Debug, Args)]
pub struct LinuxSimArgs {
    /// Checkout of the ios-sim-linux backend (the directory holding p2/run-sim.sh).
    #[arg(long, env = "ASHNAZG_LINUX_IOS_ROOT", value_name = "DIR")]
    pub root: Option<PathBuf>,
    #[command(subcommand)]
    pub command: LinuxSimCommand,
}

#[derive(Debug, Subcommand)]
pub enum LinuxSimCommand {
    /// Boot the simulator session and wait until it is up.
    Start(StartArgs),
    /// Stop the recorded session.
    Stop,
    /// Print the live session status.
    Status,
    /// Install and launch an app in the warm session.
    Install { app: PathBuf },
    /// Wipe the app's data container and relaunch it in the warm session.
    Reset { app: PathBuf },
    /// Save a framebuffer screenshot to this path.
    Screenshot { path: PathBuf },
    /// Tap a screen point in points.
    Tap { x: f64, y: f64 },
    /// Tap the accessibility element with this test id.
    TapId { id: String },
    /// Tap the first accessibility element whose label matches.
    TapText { text: String },
    /// Swipe between two screen points.
    Swipe {
        x1: f64,
        y1: f64,
        x2: f64,
        y2: f64,
        #[arg(long, default_value_t = 300, value_name = "MS")]
        ms: u32,
    },
    /// Type text into the focused field.
    Type { text: String },
    /// Print the UIKit accessibility tree as JSON.
    Tree,
}

#[derive(Debug, Args)]
pub struct StartArgs {
    /// App bundle to install and launch (defaults to the probe app from run-sim.sh).
    #[arg(long, value_name = "PATH", conflicts_with = "no_app")]
    pub app: Option<PathBuf>,
    /// Boot to SpringBoard only.
    #[arg(long)]
    pub no_app: bool,
    /// Inject the UIKit inspector.
    #[arg(long)]
    pub inspector: bool,
    /// Inject the Metal guard.
    #[arg(long)]
    pub metal_guard: bool,
    /// Session label, `[a-zA-Z0-9_-]+`.
    #[arg(long, default_value = "live", value_name = "L")]
    pub label: String,
    /// Viewer HTTP port.
    #[arg(long, default_value_t = 8765, value_parser = value_parser!(u16).range(1024..))]
    pub port: u16,
    /// Seconds to wait for the boot marker.
    #[arg(long, default_value_t = 900, value_parser = value_parser!(u16).range(15..=3600))]
    pub timeout: u16,
}

pub fn run(args: LinuxSimArgs) -> Result<()> {
    ensure_supported(env::consts::OS, env::consts::ARCH)?;
    let root = resolve_root(args.root)?;
    match args.command {
        LinuxSimCommand::Start(start) => start_session(&root, &start),
        LinuxSimCommand::Stop => stop_session(),
        LinuxSimCommand::Status => forward("status", &ctl_argv(&root, &["status".into()])),
        LinuxSimCommand::Install { app } => forward(
            "install",
            &sim_ctl_argv(&root, &["install".into(), app.into()]),
        ),
        LinuxSimCommand::Reset { app } => {
            forward("reset", &sim_ctl_argv(&root, &["reset".into(), app.into()]))
        }
        LinuxSimCommand::Screenshot { path } => forward(
            "screenshot",
            &ctl_argv(&root, &["screenshot".into(), path.into()]),
        ),
        LinuxSimCommand::Tap { x, y } => {
            check_point(x, y)?;
            forward("tap", &tap_argv(&root, x, y))
        }
        LinuxSimCommand::TapId { id } => {
            forward("tap-id", &ctl_argv(&root, &["tap-id".into(), id.into()]))
        }
        LinuxSimCommand::TapText { text } => forward(
            "tap-text",
            &ctl_argv(&root, &["tap-text".into(), text.into()]),
        ),
        LinuxSimCommand::Swipe { x1, y1, x2, y2, ms } => {
            check_swipe(x1, y1, x2, y2, ms)?;
            forward("swipe", &swipe_argv(&root, x1, y1, x2, y2, ms))
        }
        LinuxSimCommand::Type { text } => {
            check_text(&text)?;
            forward("type", &ctl_argv(&root, &["text".into(), text.into()]))
        }
        LinuxSimCommand::Tree => forward("tree", &ctl_argv(&root, &["tree".into()])),
    }
}

fn ensure_supported(os: &str, arch: &str) -> Result<()> {
    if os != "linux" || arch != "x86_64" {
        bail!(
            "`ashnazg linux-sim` requires the Linux/x86_64 simulator backend; this host is {os}/{arch}"
        );
    }
    Ok(())
}

fn resolve_root(root: Option<PathBuf>) -> Result<PathBuf> {
    let candidate = root.unwrap_or_else(|| PathBuf::from("research/ios-sim-linux"));
    let required = ["p2/run-sim.sh", "p2/sim-ctl.sh", "p2/live-display/ctl.py"];
    let missing: Vec<_> = required
        .iter()
        .filter(|script| !candidate.join(script).is_file())
        .copied()
        .collect();
    if !missing.is_empty() {
        bail!(
            "The Linux iOS Simulator backend is unavailable in {} (missing: {}). Pass `--root DIR` or set `ASHNAZG_LINUX_IOS_ROOT` to the ios-sim-linux checkout.",
            candidate.display(),
            missing.join(", ")
        );
    }
    Ok(candidate)
}

/// Interpreter, script path, then arguments. Never a shell string.
fn script_argv(root: &Path, interpreter: &str, script: &str, args: &[OsString]) -> Vec<OsString> {
    let mut argv = vec![interpreter.into(), root.join(script).into_os_string()];
    argv.extend(args.iter().cloned());
    argv
}

fn ctl_argv(root: &Path, args: &[OsString]) -> Vec<OsString> {
    script_argv(root, "python3", "p2/live-display/ctl.py", args)
}

fn sim_ctl_argv(root: &Path, args: &[OsString]) -> Vec<OsString> {
    script_argv(root, "bash", "p2/sim-ctl.sh", args)
}

fn point(value: f64) -> OsString {
    value.to_string().into()
}

fn tap_argv(root: &Path, x: f64, y: f64) -> Vec<OsString> {
    ctl_argv(root, &["tap".into(), point(x), point(y)])
}

fn swipe_argv(root: &Path, x1: f64, y1: f64, x2: f64, y2: f64, ms: u32) -> Vec<OsString> {
    ctl_argv(
        root,
        &[
            "swipe".into(),
            point(x1),
            point(y1),
            point(x2),
            point(y2),
            ms.to_string().into(),
        ],
    )
}

/// Whether run-sim.sh launches an app. An omitted `--app` still launches its default probe unless `--no-app`.
fn launches_app(args: &StartArgs) -> bool {
    !args.no_app
}

fn start_argv(root: &Path, args: &StartArgs) -> Vec<OsString> {
    let mut argv = script_argv(root, "bash", "p2/run-sim.sh", &[]);
    argv.push("--port".into());
    argv.push(args.port.to_string().into());
    argv.push("--label".into());
    argv.push(args.label.clone().into());
    if let Some(app) = &args.app {
        argv.push("--app".into());
        argv.push(app.into());
    }
    if args.no_app {
        argv.push("--no-app".into());
    }
    if args.inspector {
        argv.push("--inspector".into());
    }
    if args.metal_guard {
        argv.push("--metal-guard".into());
    }
    argv
}

fn forward(what: &str, argv: &[OsString]) -> Result<()> {
    let (program, rest) = argv.split_first().context("empty command")?;
    let status = Command::new(program)
        .args(rest)
        .status()
        .with_context(|| format!("failed to run {what}"))?;
    if !status.success() {
        bail!("{what} exited {status}");
    }
    Ok(())
}

fn check_point(x: f64, y: f64) -> Result<()> {
    if !(0.0..=SCREEN_WIDTH).contains(&x) || !(0.0..=SCREEN_HEIGHT).contains(&y) {
        bail!("({x}, {y}) is outside the {SCREEN_WIDTH}x{SCREEN_HEIGHT} point screen");
    }
    Ok(())
}

fn check_swipe(x1: f64, y1: f64, x2: f64, y2: f64, ms: u32) -> Result<()> {
    check_point(x1, y1)?;
    check_point(x2, y2)?;
    if !(1..=60_000).contains(&ms) {
        bail!("swipe duration must be 1..=60000 ms");
    }
    Ok(())
}

fn check_text(text: &str) -> Result<()> {
    if let Some(bad) = text
        .chars()
        .find(|c| !((' '..='~').contains(c) || *c == '\n' || *c == '\t'))
    {
        bail!("text contains {bad:?}, which the guest keyboard cannot type");
    }
    Ok(())
}

fn validate_label(label: &str) -> Result<()> {
    if label.is_empty()
        || !label
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-')
    {
        bail!("label must match [a-zA-Z0-9_-]+, got {label:?}");
    }
    Ok(())
}

/// What the run-sim.sh log says about the boot so far.
#[derive(Debug, PartialEq, Eq)]
enum Boot {
    Pending,
    Ready,
    Failed(String),
}

/// Lines the script has finished writing. A line without its newline may still grow, so it is ignored.
fn complete_lines(log: &str) -> Vec<&str> {
    match log.rfind('\n') {
        Some(end) => log[..=end].lines().collect(),
        None => Vec::new(),
    }
}

/// `warning: app launch exited N; see ...`, printed by run-sim.sh only when the app step failed.
fn warning_exit(line: &str) -> Option<i32> {
    let rest = line.trim().strip_prefix("warning: app launch exited ")?;
    rest.split(|c: char| !c.is_ascii_digit())
        .next()?
        .parse()
        .ok()
}

/// The banner's app line is `app    : <app>   (exit=N)`; it says `(not requested)` when no app was asked for.
/// Any other line that merely begins with `app` is not the banner's app line.
fn banner_app_exit(line: &str) -> Option<i32> {
    let line = line.trim();
    let rest = line.strip_prefix("app")?.trim_start();
    if !rest.starts_with(':') {
        return None;
    }
    let (_, code) = line.strip_suffix(')')?.rsplit_once("(exit=")?;
    if code.is_empty() || !code.bytes().all(|byte| byte.is_ascii_digit()) {
        return None;
    }
    code.parse().ok()
}

/// `A5_LAUNCH launch result=N` is the launch step's final result; intermediate attempts say `attempt=`.
fn final_launch_result(line: &str) -> Option<i32> {
    line.trim()
        .strip_prefix("A5_LAUNCH launch result=")?
        .parse()
        .ok()
}

/// The install or launch step the tool reached, from its own markers. None when the output does not prove it.
fn app_phase(lines: &[&str]) -> Option<&'static str> {
    let has = |needle: &str| lines.iter().any(|line| line.contains(needle));
    if has("A5_LAUNCH step=launch") || has("A5_LAUNCH launch ") || has("A5_LAUNCH install ok") {
        Some("launch")
    } else if has("A5_LAUNCH step=install") || has("A5_LAUNCH install ") {
        Some("install")
    } else {
        None
    }
}

/// Message for a nonzero app exit. Exit 3 and 4 are the tool's install and launch failure codes.
fn app_failure(code: i32, lines: &[&str]) -> String {
    match (code, app_phase(lines)) {
        (3, _) => "app install failed (exit 3)".into(),
        (4, _) => "app launch failed (exit 4)".into(),
        (124, Some(phase)) => format!("app {phase} timed out (exit 124)"),
        (124, None) => {
            "app install or launch timed out (exit 124); the tool output does not show which step"
                .into()
        }
        (other, _) => format!("app exited {other}"),
    }
}

/// Ready needs the banner. An app-requested start also needs positive app exit evidence: `(exit=0)` on a
/// complete app line after the banner. Any app failure is reported as soon as its line is complete,
/// even when the banner has already been printed.
fn assess_boot(log: &str, app_requested: bool) -> Boot {
    let lines = complete_lines(log);
    if app_requested {
        for line in &lines {
            if let Some(code) = warning_exit(line)
                .or_else(|| banner_app_exit(line))
                .filter(|code| *code != 0)
            {
                return Boot::Failed(app_failure(code, &lines));
            }
            if let Some(code) = final_launch_result(line).filter(|code| *code != 0) {
                return Boot::Failed(format!(
                    "app launch failed (A5_LAUNCH launch result={code})"
                ));
            }
            if line.trim() == "A5_LAUNCH launch FAILED" {
                return Boot::Failed("app launch failed (A5_LAUNCH launch FAILED)".into());
            }
        }
    }
    let Some(marker) = lines.iter().position(|line| line.contains(READY_MARKER)) else {
        return Boot::Pending;
    };
    if !app_requested {
        return Boot::Ready;
    }
    match lines[marker..]
        .iter()
        .find_map(|line| banner_app_exit(line))
    {
        Some(0) => Boot::Ready,
        Some(code) => Boot::Failed(app_failure(code, &lines)),
        None => Boot::Pending,
    }
}

fn read_log(path: &Path) -> String {
    fs::read(path)
        .map(|bytes| String::from_utf8_lossy(&bytes).into_owned())
        .unwrap_or_default()
}

fn cmdline_matches_session(cmdline: &[u8]) -> bool {
    cmdline
        .split(|byte| *byte == 0)
        .any(|arg| arg.ends_with(b"run-sim.sh"))
}

fn state_dir_in(xdg_state_home: Option<OsString>, home: Option<OsString>) -> PathBuf {
    let base = xdg_state_home
        .map(PathBuf::from)
        .or_else(|| home.map(|home| PathBuf::from(home).join(".local/state")))
        .unwrap_or_else(|| PathBuf::from("."));
    base.join("ashnazg").join("linux-sim")
}

fn state_dir() -> PathBuf {
    state_dir_in(env::var_os("XDG_STATE_HOME"), env::var_os("HOME"))
}

fn read_pid(path: &Path) -> Result<Option<u32>> {
    match fs::read_to_string(path) {
        Ok(text) => {
            let pid = text
                .trim()
                .parse()
                .with_context(|| format!("{} does not hold a PID", path.display()))?;
            Ok(Some(pid))
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error).with_context(|| format!("cannot read {}", path.display())),
    }
}

#[cfg(unix)]
fn signal(pid: u32, signal: i32) -> bool {
    // SAFETY: `pid` is read from our own pidfile and verified against /proc before signalling.
    unsafe { libc::kill(pid as libc::pid_t, signal) == 0 }
}

fn start_session(root: &Path, args: &StartArgs) -> Result<()> {
    validate_label(&args.label)?;
    let state = state_dir();
    fs::create_dir_all(&state).with_context(|| format!("cannot create {}", state.display()))?;
    let pid_path = state.join(PID_FILE);
    let log_path = state.join(LOG_FILE);
    if let Some(pid) = read_pid(&pid_path)? {
        bail!("a session is already recorded (pid {pid}); run `ashnazg linux-sim stop` first");
    }

    let argv = start_argv(root, args);
    let (program, rest) = argv.split_first().context("empty command")?;
    let log = OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(true)
        .open(&log_path)
        .with_context(|| format!("cannot open {}", log_path.display()))?;
    let mut session = Command::new(program);
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        // A background shell may pass SIG_IGN to the CLI. Bash cannot trap an
        // interrupt ignored on entry, so stop would wait for TERM escalation.
        // SAFETY: this only calls async-signal-safe signal(2) in the child.
        unsafe {
            session.pre_exec(|| {
                if libc::signal(libc::SIGINT, libc::SIG_DFL) == libc::SIG_ERR {
                    return Err(std::io::Error::last_os_error());
                }
                Ok(())
            });
        }
    }
    let mut child = session
        .args(rest)
        .stdin(Stdio::null())
        .stdout(Stdio::from(log.try_clone()?))
        .stderr(Stdio::from(log))
        .spawn()
        .with_context(|| format!("failed to start {}", root.join("p2/run-sim.sh").display()))?;

    fs::write(&pid_path, child.id().to_string())
        .with_context(|| format!("cannot write {}", pid_path.display()))?;

    let app_requested = launches_app(args);
    let deadline = Instant::now() + Duration::from_secs(args.timeout.into());
    let verdict = loop {
        match assess_boot(&read_log(&log_path), app_requested) {
            Boot::Ready => break accept_ready(&mut child),
            Boot::Failed(reason) => break Verdict::Failed(reason),
            Boot::Pending => {}
        }
        match child.try_wait() {
            Ok(Some(status)) => break Verdict::Exited(status),
            Ok(None) => {}
            Err(error) => break Verdict::Failed(format!("cannot poll the session: {error}")),
        }
        if Instant::now() >= deadline {
            break Verdict::TimedOut;
        }
        thread::sleep(Duration::from_millis(250));
    };
    match verdict {
        Verdict::Ready => {}
        Verdict::Exited(status) => {
            let _ = fs::remove_file(&pid_path);
            bail!(
                "session exited before it became ready ({status}); see {}",
                log_path.display()
            );
        }
        Verdict::Failed(reason) => {
            return Err(abort_start(&mut child, &pid_path, &reason, &log_path));
        }
        Verdict::TimedOut => {
            let waited = if app_requested {
                "the simulator and its app launch (no app exit=0 confirmation)"
            } else {
                "the simulator"
            };
            let reason = format!("timed out after {}s waiting for {waited}", args.timeout);
            return Err(abort_start(&mut child, &pid_path, &reason, &log_path));
        }
    }

    println!(
        "linux iOS simulator ready  label={}  pid={}  log={}",
        args.label,
        child.id(),
        log_path.display()
    );
    Ok(())
}

#[cfg(unix)]
fn signal_session_int(pid: u32) {
    signal(pid, libc::SIGINT);
}

/// The outcome of waiting for a freshly started session.
enum Verdict {
    Ready,
    Exited(ExitStatus),
    Failed(String),
    TimedOut,
}

/// A complete boot is accepted only while the child is still running. A child that exited after printing
/// the banner did not stay up, so it is reported as exited rather than ready.
fn accept_ready(child: &mut Child) -> Verdict {
    match child.try_wait() {
        Ok(None) => Verdict::Ready,
        Ok(Some(status)) => Verdict::Exited(status),
        Err(error) => Verdict::Failed(format!("cannot poll the session: {error}")),
    }
}

/// Tears down a session whose start failed, then returns the error to report. The child is reaped before
/// its pidfile goes, so a session that will not die stays recorded for `stop`.
fn abort_start(child: &mut Child, pid_path: &Path, reason: &str, log_path: &Path) -> anyhow::Error {
    match stop_child(child, pid_path) {
        Ok(()) => anyhow!("{reason}; see {}", log_path.display()),
        Err(teardown) => anyhow!("{reason}; {teardown:#}; see {}", log_path.display()),
    }
}

#[cfg(unix)]
fn stop_child(child: &mut Child, pid_path: &Path) -> Result<()> {
    // The same scoped SIGINT as the timeout path; run-sim.sh's EXIT trap shuts the session down.
    signal_session_int(child.id());
    if !wait_child(child, Duration::from_secs(30))? {
        signal(child.id(), libc::SIGTERM);
        if !wait_child(child, Duration::from_secs(15))? {
            bail!(
                "session {} ignored SIGINT and SIGTERM during start; its pidfile is kept so `ashnazg linux-sim stop` can retry",
                child.id()
            );
        }
    }
    let _ = fs::remove_file(pid_path);
    Ok(())
}

#[cfg(unix)]
fn wait_child(child: &mut Child, limit: Duration) -> Result<bool> {
    let deadline = Instant::now() + limit;
    loop {
        if child.try_wait()?.is_some() {
            return Ok(true);
        }
        if Instant::now() >= deadline {
            return Ok(false);
        }
        thread::sleep(Duration::from_millis(200));
    }
}

#[cfg(not(unix))]
fn stop_child(child: &mut Child, pid_path: &Path) -> Result<()> {
    let _ = child.kill();
    let _ = child.wait();
    let _ = fs::remove_file(pid_path);
    Ok(())
}

fn stop_session() -> Result<()> {
    let pid_path = state_dir().join(PID_FILE);
    let Some(pid) = read_pid(&pid_path)? else {
        println!("no recorded simulator session");
        return Ok(());
    };
    match fs::read(format!("/proc/{pid}/cmdline")) {
        Ok(cmdline) if cmdline_matches_session(&cmdline) => {
            terminate(pid)?;
            let _ = fs::remove_file(&pid_path);
            println!("stopped simulator session {pid}");
            Ok(())
        }
        Ok(_) => {
            let _ = fs::remove_file(&pid_path);
            bail!("pid {pid} is not a run-sim.sh session; removed the stale pidfile")
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            let _ = fs::remove_file(&pid_path);
            println!("simulator session {pid} is not running; removed the stale pidfile");
            Ok(())
        }
        Err(error) => Err(error).with_context(|| format!("cannot read /proc/{pid}/cmdline")),
    }
}

#[cfg(unix)]
fn terminate(pid: u32) -> Result<()> {
    signal(pid, libc::SIGINT);
    if wait_gone(pid, Duration::from_secs(15)) {
        return Ok(());
    }
    signal(pid, libc::SIGTERM);
    if wait_gone(pid, Duration::from_secs(15)) {
        return Ok(());
    }
    bail!("session {pid} ignored SIGINT and SIGTERM; it is still running")
}

#[cfg(unix)]
fn wait_gone(pid: u32, limit: Duration) -> bool {
    let deadline = Instant::now() + limit;
    while Instant::now() < deadline {
        if !signal(pid, 0) {
            return true;
        }
        thread::sleep(Duration::from_millis(200));
    }
    !signal(pid, 0)
}

#[cfg(not(unix))]
fn terminate(_pid: u32) -> Result<()> {
    bail!("stopping a session requires a unix host")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn root() -> PathBuf {
        PathBuf::from("/research/ios-sim-linux")
    }

    fn default_start() -> StartArgs {
        StartArgs {
            app: None,
            no_app: false,
            inspector: false,
            metal_guard: false,
            label: "live".into(),
            port: 8765,
            timeout: 900,
        }
    }

    fn strings(argv: &[OsString]) -> Vec<String> {
        argv.iter()
            .map(|arg| arg.to_string_lossy().into_owned())
            .collect()
    }

    #[test]
    fn accepts_only_linux_x86_64() {
        assert!(ensure_supported("linux", "x86_64").is_ok());
        for (os, arch) in [
            ("linux", "aarch64"),
            ("macos", "aarch64"),
            ("macos", "x86_64"),
            ("windows", "x86_64"),
        ] {
            assert!(
                ensure_supported(os, arch).is_err(),
                "{os}/{arch} must be refused"
            );
        }
    }

    #[test]
    fn missing_backend_explains_the_override() {
        let error = resolve_root(Some(PathBuf::from("/definitely/missing/ios-sim")))
            .unwrap_err()
            .to_string();
        assert!(error.contains("ASHNAZG_LINUX_IOS_ROOT"));
        assert!(error.contains("p2/run-sim.sh"));
        assert!(error.contains("p2/sim-ctl.sh"));
        assert!(error.contains("p2/live-display/ctl.py"));
    }

    #[test]
    fn present_backend_resolves() {
        let temporary = tempfile::tempdir().unwrap();
        fs::create_dir_all(temporary.path().join("p2/live-display")).unwrap();
        for script in ["p2/run-sim.sh", "p2/sim-ctl.sh", "p2/live-display/ctl.py"] {
            fs::write(temporary.path().join(script), "").unwrap();
        }
        assert_eq!(
            resolve_root(Some(temporary.path().to_path_buf())).unwrap(),
            temporary.path()
        );
    }

    #[test]
    fn start_defaults_match_the_script_contract() {
        assert_eq!(
            strings(&start_argv(&root(), &default_start())),
            [
                "bash",
                "/research/ios-sim-linux/p2/run-sim.sh",
                "--port",
                "8765",
                "--label",
                "live",
            ]
        );
    }

    #[test]
    fn start_passes_app_and_injection_flags() {
        let args = StartArgs {
            app: Some(PathBuf::from("/tmp/Meer.app")),
            inspector: true,
            metal_guard: true,
            label: "session_1".into(),
            port: 9000,
            ..default_start()
        };
        assert_eq!(
            strings(&start_argv(&root(), &args)),
            [
                "bash",
                "/research/ios-sim-linux/p2/run-sim.sh",
                "--port",
                "9000",
                "--label",
                "session_1",
                "--app",
                "/tmp/Meer.app",
                "--inspector",
                "--metal-guard",
            ]
        );
    }

    #[test]
    fn start_no_app_boots_springboard_only() {
        let args = StartArgs {
            no_app: true,
            ..default_start()
        };
        assert!(strings(&start_argv(&root(), &args)).contains(&"--no-app".to_string()));
    }

    #[test]
    fn omitted_app_still_launches_the_default_probe() {
        // No --app and no --no-app: run-sim.sh installs and launches its default probe, so the start must
        // wait for app exit evidence exactly as an explicit --app does.
        let defaults = default_start();
        assert!(!strings(&start_argv(&root(), &defaults)).contains(&"--app".to_string()));
        assert!(!strings(&start_argv(&root(), &defaults)).contains(&"--no-app".to_string()));
        assert!(launches_app(&defaults));
        assert!(launches_app(&StartArgs {
            app: Some(PathBuf::from("/tmp/Meer.app")),
            ..default_start()
        }));
        assert!(!launches_app(&StartArgs {
            no_app: true,
            ..default_start()
        }));
    }

    #[test]
    fn omitted_app_is_not_ready_on_the_banner_alone() {
        let requested = launches_app(&default_start());
        assert_eq!(assess_boot(BANNER, requested), Boot::Pending);
        let not_requested =
            format!("{BANNER}   app    : none (SpringBoard only)   (not requested)\n");
        assert_eq!(assess_boot(&not_requested, requested), Boot::Pending);
        assert_eq!(assess_boot(&banner_with_app(0), requested), Boot::Ready);
        assert_eq!(
            assess_boot(&banner_with_app(4), requested),
            Boot::Failed("app launch failed (exit 4)".into())
        );
    }

    #[test]
    fn label_rejects_shell_metacharacters() {
        assert!(validate_label("live").is_ok());
        assert!(validate_label("session_1-a").is_ok());
        for label in ["", "two words", "../escape", "a/b", "x;y"] {
            assert!(validate_label(label).is_err(), "{label:?} must be refused");
        }
    }

    #[test]
    fn tap_arguments_are_passed_verbatim() {
        assert_eq!(
            strings(&tap_argv(&root(), 201.0, 437.0)),
            [
                "python3",
                "/research/ios-sim-linux/p2/live-display/ctl.py",
                "tap",
                "201",
                "437",
            ]
        );
    }

    #[test]
    fn tap_bounds_cover_the_whole_screen_only() {
        assert!(check_point(0.0, 0.0).is_ok());
        assert!(check_point(402.0, 874.0).is_ok());
        for (x, y) in [(-0.1, 10.0), (402.1, 10.0), (10.0, -1.0), (10.0, 874.5)] {
            assert!(check_point(x, y).is_err(), "({x}, {y}) must be refused");
        }
        assert!(check_point(f64::NAN, 10.0).is_err());
    }

    #[test]
    fn swipe_validates_both_endpoints_and_duration() {
        assert!(check_swipe(201.0, 700.0, 201.0, 200.0, 400).is_ok());
        assert!(check_swipe(201.0, 700.0, 201.0, 200.0, 1).is_ok());
        assert!(check_swipe(201.0, 700.0, 201.0, 200.0, 60_000).is_ok());
        assert!(check_swipe(201.0, 700.0, 201.0, 200.0, 0).is_err());
        assert!(check_swipe(201.0, 700.0, 201.0, 200.0, 60_001).is_err());
        assert!(check_swipe(201.0, 700.0, 999.0, 200.0, 400).is_err());
        assert_eq!(
            strings(&swipe_argv(&root(), 201.0, 700.0, 201.0, 200.0, 400)),
            [
                "python3",
                "/research/ios-sim-linux/p2/live-display/ctl.py",
                "swipe",
                "201",
                "700",
                "201",
                "200",
                "400",
            ]
        );
    }

    #[test]
    fn typed_text_stays_printable_ascii() {
        assert!(check_text("hello world\n").is_ok());
        assert!(check_text("tab\there").is_ok());
        assert!(check_text("").is_ok());
        for text in ["olá", "snowman ☃", "bell \u{7}"] {
            assert!(check_text(text).is_err(), "{text:?} must be refused");
        }
    }

    #[test]
    fn inspector_and_warm_session_verbs_route_to_their_scripts() {
        assert_eq!(
            strings(&sim_ctl_argv(
                &root(),
                &["install".into(), "/tmp/Meer.app".into()]
            )),
            [
                "bash",
                "/research/ios-sim-linux/p2/sim-ctl.sh",
                "install",
                "/tmp/Meer.app",
            ]
        );
        assert_eq!(
            strings(&sim_ctl_argv(
                &root(),
                &["reset".into(), "/tmp/Meer.app".into()]
            )),
            [
                "bash",
                "/research/ios-sim-linux/p2/sim-ctl.sh",
                "reset",
                "/tmp/Meer.app",
            ]
        );
        assert_eq!(
            strings(&ctl_argv(&root(), &["status".into()])),
            [
                "python3",
                "/research/ios-sim-linux/p2/live-display/ctl.py",
                "status",
            ]
        );
        assert_eq!(
            strings(&ctl_argv(
                &root(),
                &["screenshot".into(), "/tmp/f.png".into()]
            )),
            [
                "python3",
                "/research/ios-sim-linux/p2/live-display/ctl.py",
                "screenshot",
                "/tmp/f.png",
            ]
        );
        assert_eq!(
            strings(&ctl_argv(&root(), &["tap-id".into(), "login".into()])),
            [
                "python3",
                "/research/ios-sim-linux/p2/live-display/ctl.py",
                "tap-id",
                "login",
            ]
        );
        assert_eq!(
            strings(&ctl_argv(&root(), &["tap-text".into(), "Entrar".into()])),
            [
                "python3",
                "/research/ios-sim-linux/p2/live-display/ctl.py",
                "tap-text",
                "Entrar",
            ]
        );
        assert_eq!(
            strings(&ctl_argv(&root(), &["text".into(), "hello".into()])),
            [
                "python3",
                "/research/ios-sim-linux/p2/live-display/ctl.py",
                "text",
                "hello",
            ]
        );
        assert_eq!(
            strings(&ctl_argv(&root(), &["tree".into()])),
            [
                "python3",
                "/research/ios-sim-linux/p2/live-display/ctl.py",
                "tree",
            ]
        );
    }

    const BANNER: &str = "  ============================================================\n   iOS simulator is up   label=live\n";

    fn banner_with_app(exit: i32) -> String {
        format!("{BANNER}   app    : com.edufelip.meer  (/p/Meer.app)   (exit={exit})\n")
    }

    #[test]
    fn ready_marker_comes_only_from_a_complete_boot() {
        assert_eq!(
            assess_boot("booting\ntext:   iOS simulator is up   label=live\n", false),
            Boot::Ready
        );
        assert_eq!(
            assess_boot("booting\ntext: iOS simulator is starting\n", false),
            Boot::Pending
        );
        assert_eq!(assess_boot("iOS simulator", false), Boot::Pending);
    }

    #[test]
    fn no_app_session_is_ready_on_the_banner_alone() {
        let log = format!("{BANNER}   app    : none (SpringBoard only)   (not requested)\n");
        assert_eq!(assess_boot(&log, false), Boot::Ready);
        assert_eq!(assess_boot(BANNER, false), Boot::Ready);
    }

    #[test]
    fn app_start_needs_positive_exit_evidence() {
        assert_eq!(assess_boot(BANNER, true), Boot::Pending);
        let not_requested =
            format!("{BANNER}   app    : none (SpringBoard only)   (not requested)\n");
        assert_eq!(assess_boot(&not_requested, true), Boot::Pending);
        assert_eq!(assess_boot(&banner_with_app(0), true), Boot::Ready);
    }

    #[test]
    fn nonzero_app_exit_fails_even_after_the_ready_banner() {
        let log = format!(
            "warning: app launch exited 124; see /s/tool.stdout\n\n{}",
            banner_with_app(124)
        );
        assert_eq!(
            assess_boot(&log, true),
            Boot::Failed(
                "app install or launch timed out (exit 124); the tool output does not show which step".into()
            )
        );
    }

    #[test]
    fn app_failure_is_reported_before_the_banner_arrives() {
        let log = "  A5_LAUNCH install FAILED: no completion\nwarning: app launch exited 3; see /s/tool.stdout\n";
        assert_eq!(
            assess_boot(log, true),
            Boot::Failed("app install failed (exit 3)".into())
        );
    }

    #[test]
    fn failure_followed_by_ready_banner_still_fails() {
        let log = format!(
            "  A5_LAUNCH launch result=4\n  A5_LAUNCH launch FAILED\nwarning: app launch exited 4; see /s/tool.stdout\n{}",
            banner_with_app(4)
        );
        // The final launch result is the more specific evidence, so it names the failure.
        assert_eq!(
            assess_boot(&log, true),
            Boot::Failed("app launch failed (A5_LAUNCH launch result=4)".into())
        );
        let warning_only = format!(
            "warning: app launch exited 4; see /s/tool.stdout\n{}",
            banner_with_app(4)
        );
        assert_eq!(
            assess_boot(&warning_only, true),
            Boot::Failed("app launch failed (exit 4)".into())
        );
    }

    #[test]
    fn final_launch_result_failure_fails_the_start() {
        assert_eq!(
            assess_boot("  A5_LAUNCH launch result=7\n", true),
            Boot::Failed("app launch failed (A5_LAUNCH launch result=7)".into())
        );
        assert_eq!(
            assess_boot("  A5_LAUNCH launch FAILED\n", true),
            Boot::Failed("app launch failed (A5_LAUNCH launch FAILED)".into())
        );
    }

    #[test]
    fn timeouts_name_the_step_only_when_the_tool_output_proves_it() {
        let install = "  A5_LAUNCH install call returned; waiting for completion (up to 2400 s, launch-req w2400)\nwarning: app launch exited 124; see /s/tool.stdout\n";
        assert_eq!(
            assess_boot(install, true),
            Boot::Failed("app install timed out (exit 124)".into())
        );
        let launch = "  A5_LAUNCH install ok\n  A5_LAUNCH launch attempt=2 result=11 (timeout)\nwarning: app launch exited 124; see /s/tool.stdout\n";
        assert_eq!(
            assess_boot(launch, true),
            Boot::Failed("app launch timed out (exit 124)".into())
        );
        let unproven = "warning: app launch exited 124; see /s/tool.stdout\n";
        assert_eq!(
            assess_boot(unproven, true),
            Boot::Failed(
                "app install or launch timed out (exit 124); the tool output does not show which step".into()
            )
        );
    }

    #[test]
    fn retried_launch_attempts_do_not_fail_a_start_that_succeeds() {
        let attempts = "  A5_LAUNCH launch attempt=1 result=11 (timeout)\n  A5_LAUNCH launch attempt=2 result=0 (unknown error)\n  A5_LAUNCH launch result=0\n  A5_LAUNCH done\n";
        assert_eq!(assess_boot(attempts, true), Boot::Pending);
        let log = format!("{attempts}{}", banner_with_app(0));
        assert_eq!(assess_boot(&log, true), Boot::Ready);
    }

    #[test]
    fn growing_log_moves_from_pending_to_ready_without_a_false_verdict() {
        let full = format!(
            "  A5_LAUNCH step=launch bundle=com.edufelip.meer\n  A5_LAUNCH launch result=0\n{}",
            banner_with_app(0)
        );
        let mut seen = Vec::new();
        for end in 0..=full.len() {
            if full.is_char_boundary(end) {
                seen.push(assess_boot(&full[..end], true));
            }
        }
        assert!(seen.iter().all(|boot| !matches!(boot, Boot::Failed(_))));
        assert_eq!(seen.last(), Some(&Boot::Ready));
        let first_ready = seen.iter().position(|boot| *boot == Boot::Ready).unwrap();
        assert!(seen[first_ready..].iter().all(|boot| *boot == Boot::Ready));
    }

    #[test]
    fn partial_lines_wait_for_their_newline() {
        assert_eq!(
            assess_boot("warning: app launch exited 1", true),
            Boot::Pending
        );
        assert_eq!(
            assess_boot("  A5_LAUNCH launch result=1", true),
            Boot::Pending
        );
        assert_eq!(
            assess_boot("warning: app launch exited 124; see /s/tool.stdout\n", true),
            Boot::Failed(
                "app install or launch timed out (exit 124); the tool output does not show which step".into()
            )
        );
        let partial_app_line =
            format!("{BANNER}   app    : com.edufelip.meer  (/p/Meer.app)   (exit=0");
        assert_eq!(assess_boot(&partial_app_line, true), Boot::Pending);
        let complete_app_line = format!("{partial_app_line})\n");
        assert_eq!(assess_boot(&complete_app_line, true), Boot::Ready);
        assert_eq!(
            assess_boot("booting\niOS simulator is up   label=live", false),
            Boot::Pending
        );
        assert_eq!(assess_boot("ok\niOS simulator is", false), Boot::Pending);
    }

    #[test]
    fn unrelated_warnings_do_not_block_an_app_start() {
        let log = format!(
            "warning: configd step failed (rc=1); the session continues without it. See /s/health.txt\n{}",
            banner_with_app(0)
        );
        assert_eq!(assess_boot(&log, true), Boot::Ready);
    }

    #[test]
    fn banner_app_line_must_match_the_banner_format() {
        assert_eq!(
            banner_app_exit("   app    : com.edufelip.meer  (/p/Meer.app)   (exit=0)"),
            Some(0)
        );
        assert_eq!(
            banner_app_exit("   app    : com.edufelip.meer  (/p/Meer.app)   (exit=124)"),
            Some(124)
        );
        assert_eq!(
            banner_app_exit("   app    : none (SpringBoard only)   (not requested)"),
            None
        );
        for line in [
            "app crashed (exit=3)",
            "application note (exit=3)",
            "appinfo : com.edufelip.meer (exit=3)",
            "app    : com.edufelip.meer (exit=3) trailing",
            "app    : com.edufelip.meer (exit=)",
            "app    : com.edufelip.meer (exit=-1)",
            "app    : com.edufelip.meer (exit=x)",
            "   warning: app launch exited 3; see /s/tool.stdout",
        ] {
            assert_eq!(banner_app_exit(line), None, "{line:?} must not be a banner");
        }
    }

    #[test]
    fn stray_app_lines_do_not_fail_or_pass_a_start() {
        let stray = format!("app crashed (exit=3)\n{}", banner_with_app(0));
        assert_eq!(assess_boot(&stray, true), Boot::Ready);
        let stray_only = "application note (exit=3)\n";
        assert_eq!(assess_boot(stray_only, true), Boot::Pending);
    }

    #[cfg(unix)]
    #[test]
    fn banner_is_ready_only_while_the_child_is_running() {
        // The banner says Ready, but the child already exited: the start must not be accepted.
        assert_eq!(assess_boot(&banner_with_app(0), true), Boot::Ready);
        let mut exited = Command::new("true").spawn().unwrap();
        exited.wait().unwrap();
        assert!(matches!(
            accept_ready(&mut exited),
            Verdict::Exited(status) if status.success()
        ));

        let mut running = Command::new("sleep")
            .arg("60")
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        assert!(matches!(accept_ready(&mut running), Verdict::Ready));
        running.kill().unwrap();
        running.wait().unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn failed_start_reaps_its_child_and_drops_the_pidfile() {
        let temporary = tempfile::tempdir().unwrap();
        let pid_path = temporary.path().join(PID_FILE);
        let log_path = temporary.path().join(LOG_FILE);
        let mut child = Command::new("sleep")
            .arg("60")
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        fs::write(&pid_path, child.id().to_string()).unwrap();
        let error = abort_start(
            &mut child,
            &pid_path,
            "app launch failed (exit 4)",
            &log_path,
        )
        .to_string();
        assert!(
            error.starts_with("app launch failed (exit 4); see "),
            "{error}"
        );
        assert!(
            child.try_wait().unwrap().is_some(),
            "the child must be reaped"
        );
        assert!(!pid_path.exists(), "no pidfile may outlive its child");
    }

    #[test]
    fn session_ownership_requires_run_sim_in_the_cmdline() {
        let mut cmdline = b"bash\0/research/ios-sim-linux/p2/run-sim.sh\0--port\0".to_vec();
        cmdline.extend(b"8765\0");
        assert!(cmdline_matches_session(&cmdline));
        assert!(!cmdline_matches_session(
            b"bash\0/research/ios-sim-linux/p2/sim-ctl.sh\0status\0"
        ));
        assert!(!cmdline_matches_session(b""));
        assert!(!cmdline_matches_session(b"run-sim.sh-marker\0"));
    }

    #[test]
    fn state_dir_prefers_xdg_then_home() {
        assert_eq!(
            state_dir_in(Some("/xdg".into()), Some("/home/u".into())),
            PathBuf::from("/xdg/ashnazg/linux-sim")
        );
        assert_eq!(
            state_dir_in(None, Some("/home/u".into())),
            PathBuf::from("/home/u/.local/state/ashnazg/linux-sim")
        );
        assert_eq!(
            state_dir_in(None, None),
            PathBuf::from("./ashnazg/linux-sim")
        );
    }

    #[test]
    fn pidfile_round_trips_and_rejects_garbage() {
        let temporary = tempfile::tempdir().unwrap();
        let path = temporary.path().join(PID_FILE);
        assert_eq!(read_pid(&path).unwrap(), None);
        fs::write(&path, "4242\n").unwrap();
        assert_eq!(read_pid(&path).unwrap(), Some(4242));
        fs::write(&path, "not-a-pid").unwrap();
        assert!(read_pid(&path).is_err());
    }
}
