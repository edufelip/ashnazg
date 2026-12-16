use std::{
    env,
    ffi::OsString,
    fs::{self, File, OpenOptions, TryLockError},
    io::{ErrorKind, Write},
    path::{Path, PathBuf},
    process::Command,
    thread,
    time::{Duration, Instant},
};

use anyhow::{Context, Result, anyhow, bail};
use clap::{Args, Subcommand, value_parser};
use serde::{Deserialize, Serialize};

mod scratch;
mod unit;
use unit::{Status, Unit};

/// Point geometry the guest reports for the simulated screen.
const SCREEN_WIDTH: f64 = 402.0;
const SCREEN_HEIGHT: f64 = 874.0;
const READY_MARKER: &str = "iOS simulator is up";
const SESSION_FILE: &str = "session.json";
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
    let root = resolve_root(args.root)?
        .canonicalize()
        .context("cannot resolve the simulator backend root")?;
    match args.command {
        LinuxSimCommand::Start(start) => start_session(&root, &start),
        LinuxSimCommand::Stop => stop_session(&root),
        LinuxSimCommand::Status => forward(&root, "status", &ctl_argv(&root, &["status".into()])),
        LinuxSimCommand::Install { app } => forward(
            &root,
            "install",
            &sim_ctl_argv(&root, &["install".into(), app.into()]),
        ),
        LinuxSimCommand::Reset { app } => forward(
            &root,
            "reset",
            &sim_ctl_argv(&root, &["reset".into(), app.into()]),
        ),
        LinuxSimCommand::Screenshot { path } => forward(
            &root,
            "screenshot",
            &ctl_argv(&root, &["screenshot".into(), path.into()]),
        ),
        LinuxSimCommand::Tap { x, y } => {
            check_point(x, y)?;
            forward(&root, "tap", &tap_argv(&root, x, y))
        }
        LinuxSimCommand::TapId { id } => forward(
            &root,
            "tap-id",
            &ctl_argv(&root, &["tap-id".into(), id.into()]),
        ),
        LinuxSimCommand::TapText { text } => forward(
            &root,
            "tap-text",
            &ctl_argv(&root, &["tap-text".into(), text.into()]),
        ),
        LinuxSimCommand::Swipe { x1, y1, x2, y2, ms } => {
            check_swipe(x1, y1, x2, y2, ms)?;
            forward(&root, "swipe", &swipe_argv(&root, x1, y1, x2, y2, ms))
        }
        LinuxSimCommand::Type { text } => {
            check_text(&text)?;
            forward(
                &root,
                "type",
                &ctl_argv(&root, &["text".into(), text.into()]),
            )
        }
        LinuxSimCommand::Tree => forward(&root, "tree", &ctl_argv(&root, &["tree".into()])),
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

fn forward(root: &Path, what: &str, argv: &[OsString]) -> Result<()> {
    let (program, rest) = argv.split_first().context("empty command")?;
    let status = Command::new(program)
        .env("R", root)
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

fn read_optional(path: &Path) -> Result<Option<Vec<u8>>> {
    match fs::read(path) {
        Ok(bytes) => Ok(Some(bytes)),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error).with_context(|| format!("cannot read {}", path.display())),
    }
}

fn read_pid(path: &Path) -> Result<Option<u32>> {
    let Some(bytes) = read_optional(path)? else {
        return Ok(None);
    };
    let pid = std::str::from_utf8(&bytes)
        .ok()
        .and_then(|text| text.trim().parse::<i32>().ok())
        .filter(|pid| *pid > 0)
        .with_context(|| format!("{} does not hold a valid PID", path.display()))?;
    Ok(Some(pid as u32))
}

fn lock_state(state: &Path) -> Result<File> {
    let lock = OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(state.join("session.lock"))
        .context("cannot open the simulator session lock")?;
    match lock.try_lock() {
        Ok(()) => Ok(lock),
        Err(TryLockError::WouldBlock) => bail!("another simulator start or stop is in progress"),
        Err(error) => Err(error).context("cannot lock simulator session state"),
    }
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct SessionRecord {
    root: PathBuf,
    unit: String,
    ready: bool,
}

impl SessionRecord {
    fn load(state: &Path, root: &Path) -> Result<Option<(Self, Unit)>> {
        let Some(bytes) = read_optional(&state.join(SESSION_FILE))? else {
            return Ok(None);
        };
        let record: Self = serde_json::from_slice(&bytes).map_err(|_| {
            anyhow!("invalid simulator session.json; inspect the recorded state before retrying")
        })?;
        if record.root != root {
            bail!(
                "the recorded simulator session belongs to a different backend root; retry with its original `--root`"
            );
        }
        let unit = Unit::parse(&record.unit)
            .map_err(|_| anyhow!("invalid unit name in simulator session.json; inspect the recorded state before retrying"))?;
        Ok(Some((record, unit)))
    }

    fn save(&self, state: &Path) -> Result<()> {
        let bytes = serde_json::to_vec(self).context("cannot encode simulator session state")?;
        write_atomic(state, SESSION_FILE, &bytes)
    }
}

fn remove_optional(path: &Path) -> Result<bool> {
    match fs::remove_file(path) {
        Ok(()) => Ok(true),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error).with_context(|| format!("cannot remove {}", path.display())),
    }
}

fn write_atomic(state: &Path, name: &str, bytes: &[u8]) -> Result<()> {
    // The session lock serializes writers, including recovery of an interrupted write.
    let pending = state.join(format!("{name}.tmp"));
    remove_optional(&pending)?;
    let write = || -> std::io::Result<()> {
        let mut file = OpenOptions::new()
            .create_new(true)
            .write(true)
            .open(&pending)?;
        file.write_all(bytes)?;
        file.sync_all()?;
        fs::rename(&pending, state.join(name))?;
        File::open(state)?.sync_all()
    };
    write().with_context(|| format!("cannot persist simulator {name}"))
}

fn clean_session(
    state: &Path,
    root: &Path,
    unit: &Unit,
    stop: impl FnOnce() -> Result<()>,
) -> Result<()> {
    stop().context(
        "simulator service cleanup could not be verified; retry `ashnazg linux-sim stop`",
    )?;
    scratch::reclaim(root, unit).with_context(|| {
        format!(
            "cannot recover simulator scratch in {}; resolve the conflict and retry `ashnazg linux-sim stop`",
            root.display()
        )
    })?;
    // Keep the authoritative record until the compatibility PID file is gone.
    remove_optional(&state.join(PID_FILE))?;
    remove_optional(&state.join(SESSION_FILE))?;
    Ok(())
}

fn refuses_restart(ready: bool, status: impl FnOnce() -> Result<Status>) -> Result<bool> {
    Ok(ready && matches!(status()?, Status::Running(_)))
}

fn check_legacy_session(state: &Path, root: &Path) -> Result<bool> {
    let pid_path = state.join(PID_FILE);
    if let Some(pid) = read_pid(&pid_path)? {
        match fs::metadata(format!("/proc/{pid}")) {
            Ok(_) => bail!(
                "legacy simulator PID {pid} is still in use; verify and stop the original session before retrying"
            ),
            Err(error) if error.kind() == ErrorKind::NotFound => {}
            Err(error) => return Err(error).context("cannot verify the legacy simulator PID"),
        }
    }
    // The backend also refuses these paths. Without our record, neither an
    // old descriptor nor a missing launcher proves who owns the guest.
    scratch::check_unrecorded(root)?;
    remove_optional(&pid_path)
}

fn wait_ready(
    state: &Path,
    log_path: &Path,
    args: &StartArgs,
    mut status: impl FnMut() -> Result<Status>,
) -> Result<u32> {
    let app_requested = launches_app(args);
    let deadline = Instant::now() + Duration::from_secs(args.timeout.into());
    let mut recorded_pid = None;
    loop {
        let boot = assess_boot(&read_log(log_path), app_requested);
        if let Boot::Failed(reason) = boot {
            bail!("{reason}");
        }
        let pid = match status().context("cannot poll the simulator service")? {
            Status::Running(pid) => pid,
            Status::Gone | Status::Draining => bail!("session exited before it became ready"),
        };
        if recorded_pid != Some(pid) {
            write_atomic(state, PID_FILE, pid.to_string().as_bytes())?;
            recorded_pid = Some(pid);
        }
        if boot == Boot::Ready {
            return Ok(pid);
        }
        if Instant::now() >= deadline {
            let waited = if app_requested {
                "the simulator and its app launch (no app exit=0 confirmation)"
            } else {
                "the simulator"
            };
            bail!("timed out after {}s waiting for {waited}", args.timeout);
        }
        thread::sleep(Duration::from_millis(250));
    }
}

fn start_session(root: &Path, args: &StartArgs) -> Result<()> {
    validate_label(&args.label)?;
    let state = state_dir();
    fs::create_dir_all(&state).context("cannot create the simulator state directory")?;
    let state = state
        .canonicalize()
        .context("cannot resolve the simulator state directory")?;
    let _lock = lock_state(&state)?;

    if let Some((record, unit)) = SessionRecord::load(&state, root)? {
        if refuses_restart(record.ready, || unit.status())? {
            bail!("a session is already recorded and running; run `ashnazg linux-sim stop` first");
        }
        clean_session(&state, root, &unit, || unit.stop())?;
    }
    check_legacy_session(&state, root)?;

    let log_path = state.join(LOG_FILE);
    let unit = Unit::new()?;
    let mut record = SessionRecord {
        root: root.to_owned(),
        unit: unit.name().to_owned(),
        ready: false,
    };
    record.save(&state)?;
    let started = (|| -> Result<u32> {
        write_atomic(&state, LOG_FILE, b"").context("cannot truncate the simulator log")?;
        unit.launch(&record.root, args, &log_path)
            .map_err(|_| anyhow!("cannot launch the simulator service; check that systemd-run and the user systemd manager are available"))?;
        let pid = wait_ready(&state, &log_path, args, || unit.status())?;
        record.ready = true;
        record.save(&state)?;
        Ok(pid)
    })();
    let pid = match started {
        Ok(pid) => pid,
        Err(error) => {
            if let Err(cleanup) = clean_session(&state, &record.root, &unit, || unit.stop()) {
                bail!("{error:#}; {cleanup:#}; see {}", log_path.display());
            }
            bail!("{error:#}; see {}", log_path.display());
        }
    };

    println!(
        "linux iOS simulator ready  label={}  pid={}  log={}",
        args.label,
        pid,
        log_path.display()
    );
    Ok(())
}

fn stop_session(root: &Path) -> Result<()> {
    let state = state_dir();
    fs::create_dir_all(&state).context("cannot create the simulator state directory")?;
    let _lock = lock_state(&state)?;

    if let Some((_, unit)) = SessionRecord::load(&state, root)? {
        clean_session(&state, root, &unit, || unit.stop())?;
        println!("stopped simulator session");
    } else if check_legacy_session(&state, root)? {
        println!("removed the stale simulator pidfile");
    } else {
        println!("no recorded simulator session");
    }
    Ok(())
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

    #[test]
    fn boot_banner_requires_a_running_service_and_records_its_main_pid() {
        let state = tempfile::tempdir().unwrap();
        let log = state.path().join(LOG_FILE);
        fs::write(&log, banner_with_app(0)).unwrap();

        let exited: [fn() -> Status; 2] = [|| Status::Gone, || Status::Draining];
        for status in exited {
            let error =
                wait_ready(state.path(), &log, &default_start(), || Ok(status())).unwrap_err();
            assert!(error.to_string().contains("exited before it became ready"));
            assert_eq!(read_pid(&state.path().join(PID_FILE)).unwrap(), None);
        }

        let pid = wait_ready(state.path(), &log, &default_start(), || {
            Ok(Status::Running(4242))
        })
        .unwrap();
        assert_eq!(pid, 4242);
        assert_eq!(read_pid(&state.path().join(PID_FILE)).unwrap(), Some(pid));
    }

    #[test]
    fn recovery_preserves_a_ready_running_service() {
        assert!(refuses_restart(true, || Ok(Status::Running(4242))).unwrap());
        assert!(!refuses_restart(true, || Ok(Status::Gone)).unwrap());
        assert!(!refuses_restart(true, || Ok(Status::Draining)).unwrap());
        assert!(
            !refuses_restart(false, || panic!(
                "interrupted starts go straight to verified stop"
            ))
            .unwrap()
        );
        assert!(refuses_restart(true, || bail!("status unavailable")).is_err());
    }

    #[test]
    fn cleanup_keeps_state_until_service_stop_is_verified() {
        let state = tempfile::tempdir().unwrap();
        let session_path = state.path().join(SESSION_FILE);
        let pid_path = state.path().join(PID_FILE);
        fs::write(&session_path, "{}").unwrap();
        fs::write(&pid_path, "4242").unwrap();

        let unit =
            Unit::parse("ashnazg-linux-sim-0123456789abcdef0123456789abcdef.service").unwrap();
        assert!(
            clean_session(state.path(), state.path(), &unit, || bail!(
                "cgroup remains populated"
            ))
            .is_err()
        );
        assert!(session_path.exists());
        assert!(pid_path.exists());

        clean_session(state.path(), state.path(), &unit, || Ok(())).unwrap();
        assert!(!session_path.exists());
        assert!(!pid_path.exists());
    }

    #[test]
    fn session_record_validates_root_and_unit_name() {
        let state = tempfile::tempdir().unwrap();
        let unit =
            Unit::parse("ashnazg-linux-sim-0123456789abcdef0123456789abcdef.service").unwrap();
        let mut record = SessionRecord {
            root: root(),
            unit: unit.name().to_owned(),
            ready: false,
        };
        record.save(state.path()).unwrap();
        let (loaded, _) = SessionRecord::load(state.path(), &root()).unwrap().unwrap();
        assert!(!loaded.ready);
        assert!(SessionRecord::load(state.path(), Path::new("/elsewhere")).is_err());

        record.ready = true;
        record.save(state.path()).unwrap();
        let (loaded, _) = SessionRecord::load(state.path(), &root()).unwrap().unwrap();
        assert!(loaded.ready);

        record.unit = "unrelated.service".into();
        record.save(state.path()).unwrap();
        assert!(SessionRecord::load(state.path(), &root()).is_err());
    }

    #[test]
    fn session_lock_excludes_other_transitions_until_released() {
        let state = tempfile::tempdir().unwrap();
        let lock = lock_state(state.path()).unwrap();
        assert!(lock_state(state.path()).is_err());
        drop(lock);
        assert!(lock_state(state.path()).is_ok());
    }

    #[test]
    fn unrecorded_scratch_blocks_start_without_touching_the_guest() {
        let state = tempfile::tempdir().unwrap();
        let run = state.path().join("p2/run");
        fs::create_dir_all(&run).unwrap();
        for name in [
            "session.env",
            "fb.shm",
            "hid.pipe",
            "mDNSResponder",
            ".ashnazg-owner",
        ] {
            let path = run.join(name);
            fs::write(&path, "previous owner").unwrap();
            let err = check_legacy_session(state.path(), state.path()).unwrap_err();
            assert!(err.to_string().contains(name), "{err}");
            assert_eq!(fs::read_to_string(&path).unwrap(), "previous owner");
            fs::remove_file(path).unwrap();
        }
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn legacy_pid_in_use_is_preserved_and_absent_pid_is_removed() {
        let state = tempfile::tempdir().unwrap();
        let pid_path = state.path().join(PID_FILE);
        fs::write(&pid_path, std::process::id().to_string()).unwrap();
        assert!(check_legacy_session(state.path(), state.path()).is_err());
        assert!(pid_path.exists());

        fs::write(&pid_path, i32::MAX.to_string()).unwrap();
        assert!(check_legacy_session(state.path(), state.path()).unwrap());
        assert!(!pid_path.exists());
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
