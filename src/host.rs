use std::{
    env,
    io::{self, Read},
    net::SocketAddr,
    path::{Path, PathBuf},
    process::{Child, Command, ExitStatus, Stdio},
    sync::mpsc,
    thread,
    time::Duration,
};

use anyhow::{Context, bail};
use serde_json::Value;

use crate::GuestClient;

const MAX_RPC_BYTES: usize = 8 * 1024 * 1024;

#[derive(Clone)]
pub struct HostConfig {
    pub guest: GuestClient,
    pub adb: String,
}

impl HostConfig {
    pub fn from_env() -> anyhow::Result<Self> {
        let addr = env::var("ASHNAZG_AGENT_ADDR").unwrap_or_else(|_| "127.0.0.1:7777".into());
        let addr = validate_loopback_addr(&addr)?;
        let token = env::var("ASHNAZG_TOKEN").context("ASHNAZG_TOKEN is required for guest RPC")?;
        if token.is_empty() {
            bail!("ASHNAZG_TOKEN must not be empty");
        }
        Ok(Self {
            guest: GuestClient::new(addr, token),
            adb: env::var("ASHNAZG_ADB").unwrap_or_else(|_| "adb".into()),
        })
    }
}

pub fn validate_loopback_addr(input: &str) -> anyhow::Result<SocketAddr> {
    let addr: SocketAddr = input.parse().context("invalid socket address")?;
    if !addr.ip().is_loopback() {
        bail!("address must use a loopback IP");
    }
    Ok(addr)
}

pub fn validate_ui_act(params: &Value) -> anyhow::Result<()> {
    let object = params.as_object().context("params must be an object")?;
    for key in object.keys() {
        if !matches!(
            key.as_str(),
            "action" | "target" | "text" | "direction" | "expect" | "trace"
        ) {
            bail!("unknown ui_act field: {key}");
        }
    }
    let action = object
        .get("action")
        .and_then(Value::as_str)
        .context("action is required")?;
    match action {
        "tap" | "long_press" | "type" | "clear" | "scroll_to" => {
            let target = object
                .get("target")
                .and_then(Value::as_object)
                .context("target is required")?;
            validate_target(target, true)?;
        }
        "back" => {
            if object.contains_key("target") {
                bail!("back does not accept a target");
            }
        }
        "deep_link" => {
            let uri = object
                .get("text")
                .and_then(Value::as_str)
                .context("deep_link requires text containing a URI")?;
            let (scheme, _) = uri
                .split_once(':')
                .context("deep_link text must be an absolute URI")?;
            if scheme.is_empty()
                || !scheme.as_bytes()[0].is_ascii_alphabetic()
                || !scheme
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'+' | b'-' | b'.'))
            {
                bail!("deep_link text must have a valid URI scheme");
            }
        }
        _ => bail!("unsupported ui_act action"),
    }
    if !matches!(action, "type" | "deep_link") && object.contains_key("text") {
        bail!("text is only valid for type and deep_link actions");
    }
    if action != "scroll_to" && object.contains_key("direction") {
        bail!("direction is only valid for scroll_to actions");
    }
    if action == "deep_link" && object.contains_key("target") {
        bail!("deep_link does not accept a target");
    }
    if action == "type" && object.get("text").and_then(Value::as_str).is_none() {
        bail!("type requires text");
    }
    if action == "scroll_to"
        && object.get("direction").is_some()
        && !matches!(
            object.get("direction").and_then(Value::as_str),
            Some("up" | "down" | "left" | "right")
        )
    {
        bail!("scroll_to requires a valid direction");
    }
    if let Some(trace) = object.get("trace")
        && !trace.is_boolean()
    {
        bail!("trace must be a boolean");
    }
    if let Some(expect) = object.get("expect") {
        let expect = expect.as_object().context("expect must be an object")?;
        let visible = expect
            .get("visible")
            .and_then(Value::as_object)
            .context("expect.visible is required")?;
        validate_target(visible, true)?;
        if let Some(timeout) = expect.get("timeoutMs").filter(|value| !value.is_null()) {
            let timeout = timeout
                .as_u64()
                .context("expect.timeoutMs must be an unsigned integer")?;
            if timeout > 5_000 {
                bail!("expect.timeoutMs must be between 0 and 5000");
            }
        }
        for key in expect.keys() {
            if !matches!(key.as_str(), "visible" | "timeoutMs") {
                bail!("unknown expectation field: {key}");
            }
        }
    }
    let encoded = serde_json::to_vec(params)?;
    if encoded.len() > MAX_RPC_BYTES {
        bail!("params exceed 8 MiB limit");
    }
    Ok(())
}

pub fn validate_ui_snapshot(params: &Value) -> anyhow::Result<()> {
    let object = params.as_object().context("params must be an object")?;
    for key in object.keys() {
        if !matches!(
            key.as_str(),
            "includeInvisible" | "sinceSnapshotId" | "maxBytes" | "trace"
        ) {
            bail!("unknown ui_snapshot field: {key}");
        }
    }
    if let Some(include) = object.get("includeInvisible")
        && !include.is_boolean()
    {
        bail!("includeInvisible must be a boolean");
    }
    if let Some(id) = object
        .get("sinceSnapshotId")
        .filter(|value| !value.is_null())
        && !id.is_u64()
    {
        bail!("sinceSnapshotId must be an unsigned integer");
    }
    if let Some(max) = object.get("maxBytes").filter(|value| !value.is_null()) {
        let max = max
            .as_u64()
            .context("maxBytes must be an unsigned integer")?;
        if !(32_768..=7_500_000).contains(&max) {
            bail!("maxBytes must be between 32768 and 7500000");
        }
    }
    if let Some(trace) = object.get("trace")
        && !trace.is_boolean()
    {
        bail!("trace must be a boolean");
    }
    Ok(())
}

pub fn validate_ui_screenshot(params: &Value) -> anyhow::Result<()> {
    let object = params.as_object().context("params must be an object")?;
    for key in object.keys() {
        if !matches!(key.as_str(), "format" | "somOverlay" | "trace" | "crop") {
            bail!("unknown ui_screenshot field: {key}");
        }
    }
    if let Some(format) = object.get("format")
        && !format.is_null()
        && !matches!(format.as_str(), Some("png" | "webp"))
    {
        bail!("format must be webp or png");
    }
    if let Some(overlay) = object.get("somOverlay")
        && !overlay.is_boolean()
    {
        bail!("somOverlay must be a boolean");
    }
    if let Some(trace) = object.get("trace")
        && !trace.is_boolean()
    {
        bail!("trace must be a boolean");
    }
    if let Some(crop) = object.get("crop") {
        let crop = crop.as_object().context("crop must be an object")?;
        let target = crop
            .get("target")
            .and_then(Value::as_object)
            .context("crop.target is required")?;
        validate_target(target, true)?;
        let padding = crop
            .get("paddingPx")
            .and_then(Value::as_u64)
            .context("crop.paddingPx must be an unsigned integer")?;
        if padding > 512 {
            bail!("crop.paddingPx must be between 0 and 512");
        }
        for key in crop.keys() {
            if !matches!(key.as_str(), "target" | "paddingPx") {
                bail!("unknown crop field: {key}");
            }
        }
    }
    Ok(())
}

pub fn validate_ui_wait(params: &Value) -> anyhow::Result<()> {
    let object = params.as_object().context("params must be an object")?;
    for key in object.keys() {
        if !matches!(key.as_str(), "condition" | "target" | "value" | "timeoutMs") {
            bail!("unknown ui_wait field: {key}");
        }
    }
    let condition = object
        .get("condition")
        .and_then(Value::as_str)
        .context("condition is required")?;
    if !matches!(condition, "visible" | "disappeared" | "focused" | "value") {
        bail!("unsupported wait condition");
    }
    let target = object
        .get("target")
        .and_then(Value::as_object)
        .context("target is required")?;
    validate_target(target, true)?;
    match (condition, object.get("value")) {
        ("value", Some(value)) if value.is_string() => {}
        ("value", _) => bail!("value is required for the value condition"),
        (_, Some(_)) => bail!("value is only valid for the value condition"),
        _ => {}
    }
    if let Some(timeout) = object.get("timeoutMs").filter(|value| !value.is_null()) {
        let timeout = timeout
            .as_u64()
            .context("timeoutMs must be an unsigned integer")?;
        if timeout > 5_000 {
            bail!("timeoutMs must be between 0 and 5000");
        }
    }
    Ok(())
}

fn validate_target(
    target: &serde_json::Map<String, Value>,
    allow_scope: bool,
) -> anyhow::Result<()> {
    for key in target.keys() {
        if !matches!(
            key.as_str(),
            "testId" | "text" | "id" | "snapshotId" | "scope"
        ) {
            bail!("unknown target field: {key}");
        }
    }
    let selectors = ["testId", "text", "id"]
        .iter()
        .filter(|k| target.get(**k).is_some_and(|v| !v.is_null()))
        .count();
    if selectors != 1 {
        bail!("target must contain exactly one of testId, text, or id");
    }
    if target.contains_key("id") && target.get("snapshotId").and_then(Value::as_u64).is_none() {
        bail!("id targets require snapshotId");
    }
    if target.contains_key("snapshotId") && !target.contains_key("id") {
        bail!("snapshotId is only valid with an id selector");
    }
    for key in ["testId", "text"] {
        if target.get(key).is_some_and(|v| !v.is_string()) {
            bail!("{key} selector must be a string");
        }
    }
    if target.get("id").is_some_and(|v| !v.is_u64()) {
        bail!("id selector must be an unsigned integer");
    }
    if !allow_scope && target.contains_key("scope") {
        bail!("scope is not supported here");
    }
    if let Some(scope) = target.get("scope") {
        let scope = scope.as_object().context("scope must be an object")?;
        let anchors = ["row", "dialog", "ancestor"]
            .iter()
            .filter(|key| scope.get(**key).is_some_and(|value| !value.is_null()))
            .count();
        if anchors != 1 {
            bail!("scope must contain exactly one of row, dialog, or ancestor");
        }
        let anchor = ["row", "dialog", "ancestor"]
            .iter()
            .find_map(|key| scope.get(*key).and_then(Value::as_object))
            .context("scope anchor must be an object")?;
        if anchor.contains_key("id")
            || anchor.contains_key("snapshotId")
            || anchor.contains_key("scope")
        {
            bail!("scope anchors only support testId or text");
        }
        let count = ["testId", "text"]
            .iter()
            .filter(|key| anchor.get(**key).is_some_and(|value| !value.is_null()))
            .count();
        if count != 1 {
            bail!("scope anchor must contain exactly one of testId or text");
        }
        for key in ["testId", "text"] {
            if anchor.get(key).is_some_and(|value| !value.is_string()) {
                bail!("scope {key} must be a string");
            }
        }
        for key in scope.keys() {
            if !matches!(key.as_str(), "row" | "dialog" | "ancestor") {
                bail!("unknown scope field: {key}");
            }
        }
        for key in anchor.keys() {
            if !matches!(key.as_str(), "testId" | "text") {
                bail!("unknown scope anchor field: {key}");
            }
        }
    }
    Ok(())
}

pub fn app_install(
    adb: &str,
    apk: &Path,
    launch_requested: bool,
    package: Option<&str>,
) -> anyhow::Result<Value> {
    let serial = env::var("ANDROID_SERIAL")
        .context("ANDROID_SERIAL is required; select an explicit Android device")?;
    if serial.trim().is_empty() {
        bail!("ANDROID_SERIAL must not be empty");
    }
    if !apk.is_file() {
        bail!("APK does not exist or is not a regular file");
    }
    let launch_package = if launch_requested {
        let package = match package {
            Some(package) => package.to_owned(),
            None => apk_package_name(apk)?,
        };
        if !valid_package_name(&package) {
            bail!("launch package is not a valid Android package name");
        }
        Some(package)
    } else {
        if package.is_some() {
            bail!("package requires launch=true");
        }
        None
    };
    let mut install = Command::new(adb);
    install
        .args(["-s", &serial, "install", "-r"])
        .arg(apk)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    run_adb(&mut install, Duration::from_secs(120), "adb install")?;
    if let Some(package) = launch_package.as_deref() {
        let mut query = Command::new(adb);
        query.args([
            "-s",
            &serial,
            "shell",
            "cmd",
            "package",
            "query-activities",
            "--brief",
            "-a",
            "android.intent.action.MAIN",
            "-c",
            "android.intent.category.LAUNCHER",
            "-p",
            package,
        ]);
        let query_output = run_capture(
            &mut query,
            Duration::from_secs(15),
            "adb query launcher activities",
        )?;
        let candidate = parse_resolved_activity(&String::from_utf8_lossy(&query_output), package)?;

        let mut resolve = Command::new(adb);
        resolve.args([
            "-s",
            &serial,
            "shell",
            "cmd",
            "package",
            "resolve-activity",
            "--brief",
            "-a",
            "android.intent.action.MAIN",
            "-c",
            "android.intent.category.LAUNCHER",
            "-p",
            package,
        ]);
        let resolution = run_capture(
            &mut resolve,
            Duration::from_secs(15),
            "adb resolve launcher activity",
        )?;
        let component = parse_resolved_activity(&String::from_utf8_lossy(&resolution), package)?;
        if component != candidate {
            bail!(
                "resolved launcher activity did not match the unique queried launcher for package {package}"
            );
        }
        let mut launch = Command::new(adb);
        launch.args([
            "-s", &serial, "shell", "am", "start", "-W", "-n", &component,
        ]);
        let output = run_capture(&mut launch, Duration::from_secs(30), "adb launch")?;
        parse_am_start_output(&String::from_utf8_lossy(&output))?;
    }
    Ok(serde_json::json!({"installed":true,"package":launch_package,"serial":serial}))
}

fn apk_package_name(apk: &Path) -> anyhow::Result<String> {
    let aapt = aapt_executable()?;
    let mut command = Command::new(aapt);
    command.args(["dump", "badging"]).arg(apk);
    let stdout = run_capture(&mut command, Duration::from_secs(15), "aapt dump badging")?;
    parse_aapt_package(&String::from_utf8_lossy(&stdout))
}

fn aapt_executable() -> anyhow::Result<PathBuf> {
    if let Ok(path) = env::var("ASHNAZG_AAPT")
        && !path.trim().is_empty()
    {
        let path = PathBuf::from(path);
        if path.is_file() {
            return Ok(path);
        }
        bail!("ASHNAZG_AAPT does not point to a file: {}", path.display());
    }
    let sdk = env::var_os("ANDROID_SDK_ROOT")
        .or_else(|| env::var_os("ANDROID_HOME"))
        .map(PathBuf::from);
    if let Some(sdk) = sdk {
        let tools = sdk.join("build-tools");
        let mut candidates = std::fs::read_dir(&tools)
            .with_context(|| format!("cannot read Android build-tools at {}", tools.display()))?
            .filter_map(Result::ok)
            .map(|entry| entry.path().join("aapt"))
            .filter(|path| path.is_file())
            .collect::<Vec<_>>();
        candidates.sort();
        if let Some(path) = candidates.pop() {
            return Ok(path);
        }
    }
    if let Some(paths) = env::var_os("PATH") {
        for directory in env::split_paths(&paths) {
            let path = directory.join("aapt");
            if path.is_file() {
                return Ok(path);
            }
        }
    }
    bail!(
        "aapt was not found; set ANDROID_SDK_ROOT/ANDROID_HOME or ASHNAZG_AAPT, or pass --launch PACKAGE"
    )
}

fn parse_aapt_package(output: &str) -> anyhow::Result<String> {
    for line in output.lines() {
        if let Some(rest) = line.strip_prefix("package: ")
            && let Some(rest) = rest.strip_prefix("name='")
            && let Some((name, _)) = rest.split_once('\'')
        {
            if valid_package_name(name) {
                return Ok(name.to_owned());
            }
            bail!("aapt returned an invalid Android package name");
        }
    }
    bail!(
        "could not find APK package name; set ASHNAZG_AAPT to an Android SDK build-tools aapt executable or pass a package name"
    )
}

fn parse_resolved_activity(output: &str, package: &str) -> anyhow::Result<String> {
    let mut components = Vec::new();
    for line in output.lines().map(str::trim) {
        let raw = line
            .strip_prefix("ComponentInfo{")
            .and_then(|line| line.strip_suffix('}'))
            .unwrap_or(line);
        if raw.contains('/') && !raw.chars().any(char::is_whitespace) {
            components.push(validate_component(raw, package)?);
        }
    }
    components.sort();
    components.dedup();
    match components.as_slice() {
        [] => bail!("no launcher activity found for package {package}"),
        [component] => Ok(component.clone()),
        _ => bail!("multiple launcher activities found for package {package}"),
    }
}

fn validate_component(component: &str, package: &str) -> anyhow::Result<String> {
    let (component_package, class) = component
        .split_once('/')
        .context("launcher activity did not contain a package/class component")?;
    if component_package != package || class.is_empty() || class.contains('/') {
        bail!("launcher activity package did not match the installed package");
    }
    // A DEV applicationIdSuffix changes the component owner, but Android
    // keeps the fully qualified launcher class in the base Java namespace.
    let dev_namespace = package
        .strip_suffix(".dev")
        .filter(|base| base.contains('.'));
    let relative_class = if let Some(relative) = class.strip_prefix(&format!("{package}.")) {
        relative
    } else if let Some(relative) =
        dev_namespace.and_then(|base| class.strip_prefix(base)?.strip_prefix('.'))
    {
        relative
    } else if let Some(relative) = class.strip_prefix('.') {
        relative
    } else if !class.contains('.') {
        class
    } else {
        bail!("launcher activity class was outside the installed package");
    };
    if !valid_java_name(relative_class) {
        bail!("launcher activity class contains invalid characters");
    }
    let canonical_class = if class.contains('.') || class.contains('$') {
        class.to_owned()
    } else {
        format!(".{class}")
    };
    Ok(format!("{package}/{canonical_class}"))
}

fn valid_java_name(name: &str) -> bool {
    !name.is_empty()
        && name.split('.').all(|part| {
            !part.is_empty()
                && (part.as_bytes()[0].is_ascii_alphabetic()
                    || matches!(part.as_bytes()[0], b'_' | b'$'))
                && part
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'$'))
        })
}

fn parse_am_start_output(output: &str) -> anyhow::Result<()> {
    let mut saw_ok = false;
    for line in output.lines().map(str::trim) {
        if line.starts_with("Error:") || line.starts_with("Exception:") {
            bail!("adb launch failed: {line}");
        }
        if let Some(status) = line.strip_prefix("Status:") {
            if status.trim() != "ok" {
                bail!("adb launch returned status: {}", status.trim());
            }
            saw_ok = true;
        }
    }
    if !saw_ok {
        bail!("adb launch did not report Status: ok");
    }
    Ok(())
}

fn run_adb(command: &mut Command, deadline: Duration, label: &str) -> anyhow::Result<()> {
    let mut child = command
        .spawn()
        .with_context(|| format!("failed to start {label}"))?;
    let status = wait_until(&mut child, deadline, label)?;
    if !status.success() {
        bail!("{label} exited with status {status}");
    }
    Ok(())
}

/// Returns as soon as the child exits, or kills it at the deadline. A launching
/// install runs five short commands in a row, so waiting for a poll tick after
/// each of them adds up.
fn wait_until(child: &mut Child, deadline: Duration, label: &str) -> anyhow::Result<ExitStatus> {
    let pid = child.id();
    let (exited, exit) = mpsc::channel();
    let waiter = thread::spawn(move || {
        let _ = exited.send(wait_without_reaping(pid));
    });
    let outcome = exit.recv_timeout(deadline);
    if outcome.is_err() {
        let _ = child.kill();
    }
    // Only this thread reaps, and only after the waiter is done with the pid.
    let _ = waiter.join();
    match outcome {
        Ok(waited) => waited
            .and_then(|()| child.wait())
            .with_context(|| format!("failed while waiting for {label}")),
        Err(_) => {
            let _ = child.wait();
            bail!(
                "{label} exceeded its {} second deadline and was terminated",
                deadline.as_secs()
            )
        }
    }
}

/// Blocks until the child exits but leaves it a zombie, so its pid stays
/// reserved and the owner can still kill or reap it safely.
fn wait_without_reaping(pid: u32) -> io::Result<()> {
    loop {
        // SAFETY: siginfo_t is plain data for which all zeroes is valid.
        let mut info: libc::siginfo_t = unsafe { std::mem::zeroed() };
        // SAFETY: info outlives the call, and pid is our own unreaped child.
        let result = unsafe {
            libc::waitid(
                libc::P_PID,
                pid as libc::id_t,
                &mut info,
                libc::WEXITED | libc::WNOWAIT,
            )
        };
        if result == 0 {
            return Ok(());
        }
        let error = io::Error::last_os_error();
        if error.kind() != io::ErrorKind::Interrupted {
            return Err(error);
        }
    }
}

fn run_capture(command: &mut Command, deadline: Duration, label: &str) -> anyhow::Result<Vec<u8>> {
    let mut child = command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .with_context(|| format!("failed to start {label}"))?;
    let mut stdout = child.stdout.take().context("stdout pipe missing")?;
    let mut stderr = child.stderr.take().context("stderr pipe missing")?;
    let out_thread = thread::spawn(move || {
        let mut bytes = Vec::new();
        let _ = stdout.read_to_end(&mut bytes);
        bytes
    });
    let err_thread = thread::spawn(move || {
        let mut bytes = Vec::new();
        let _ = stderr.read_to_end(&mut bytes);
        bytes
    });
    let status = wait_until(&mut child, deadline, label)?;
    let mut stdout = out_thread
        .join()
        .map_err(|_| anyhow::anyhow!("{label} stdout reader failed"))?;
    let stderr = err_thread
        .join()
        .map_err(|_| anyhow::anyhow!("{label} stderr reader failed"))?;
    if !status.success() {
        bail!(
            "{label} failed: {}",
            String::from_utf8_lossy(&stderr).trim()
        );
    }
    if !stderr.is_empty() {
        stdout.extend_from_slice(b"\n");
        stdout.extend_from_slice(&stderr);
    }
    Ok(stdout)
}

pub(crate) fn valid_package_name(name: &str) -> bool {
    !name.is_empty()
        && name.split('.').all(|part| {
            !part.is_empty()
                && part.as_bytes()[0].is_ascii_alphabetic()
                && part.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_')
        })
}

#[cfg(test)]
mod tests {
    use super::{
        parse_aapt_package, parse_am_start_output, parse_resolved_activity, run_adb, run_capture,
    };
    use std::{
        process::Command,
        time::{Duration, Instant},
    };

    fn sh(script: &str) -> Command {
        let mut command = Command::new("/bin/sh");
        command.args(["-c", script]);
        command
    }

    #[test]
    fn a_finished_command_is_noticed_without_waiting_for_a_poll_tick() {
        // The best of many attempts, so that a busy machine cannot fail this.
        let fastest = |run: fn(&mut Command)| {
            (0..20)
                .map(|_| {
                    let started = Instant::now();
                    run(&mut sh("sleep 0.02"));
                    started.elapsed()
                })
                .min()
                .unwrap()
        };
        let limit = Duration::from_millis(90);
        assert!(fastest(|c| run_adb(c, Duration::from_secs(30), "test").unwrap()) < limit);
        assert!(
            fastest(|c| {
                run_capture(c, Duration::from_secs(30), "test").unwrap();
            }) < limit
        );
    }

    #[test]
    fn a_command_past_its_deadline_is_killed_and_reported() {
        let deadline = Duration::from_secs(2);
        for capture in [false, true] {
            let directory = tempfile::tempdir().unwrap();
            let pid_file = directory.path().join("pid");
            let mut command = sh("echo $$ > \"$PID_FILE\"; exec sleep 60");
            command.env("PID_FILE", &pid_file);
            let started = Instant::now();
            let error = if capture {
                run_capture(&mut command, deadline, "adb launch").unwrap_err()
            } else {
                run_adb(&mut command, deadline, "adb launch").unwrap_err()
            };
            assert_eq!(
                error.to_string(),
                "adb launch exceeded its 2 second deadline and was terminated"
            );
            assert!(started.elapsed() >= deadline);
            assert!(started.elapsed() < Duration::from_secs(30));
            let pid: libc::pid_t = std::fs::read_to_string(&pid_file)
                .unwrap()
                .trim()
                .parse()
                .unwrap();
            // SAFETY: signal 0 only asks whether the process still exists.
            assert_eq!(unsafe { libc::kill(pid, 0) }, -1, "child was not reaped");
        }
    }

    #[test]
    fn parses_and_validates_apk_package_name() {
        assert_eq!(
            parse_aapt_package(
                "application-label:'Fixture'\npackage: name='dev.ashnazg.fixture' versionCode='1'\n"
            )
            .unwrap(),
            "dev.ashnazg.fixture"
        );
        assert!(
            parse_aapt_package("package: name='dev;touch /tmp/pwned' versionCode='1'\n").is_err()
        );
        assert!(parse_aapt_package("no package line").is_err());
    }

    #[test]
    fn resolves_one_valid_launcher_component_only() {
        assert_eq!(
            parse_resolved_activity(
                "priority=0 preferredOrder=0 match=0x108000 specificIndex=-1 isDefault=true\ncom.example.app/.MainActivity\n",
                "com.example.app"
            ).unwrap(),
            "com.example.app/.MainActivity"
        );
        assert!(parse_resolved_activity("No activity found\n", "com.example.app").is_err());
        assert!(
            parse_resolved_activity(
                "com.example.app/.One\ncom.example.app/.Two\n",
                "com.example.app"
            )
            .is_err()
        );
        assert!(parse_resolved_activity("com.other/.MainActivity\n", "com.example.app").is_err());
        assert!(
            parse_resolved_activity("com.example.app/.MainActivity;touch\n", "com.example.app")
                .is_err()
        );
        assert!(
            parse_resolved_activity(
                "ComponentInfo{com.example.app/com.example.app.MainActivity}\n",
                "com.example.app"
            )
            .is_ok()
        );
    }

    #[test]
    fn resolves_dev_flavor_launcher_in_base_namespace() {
        let package = "com.example.app.dev";
        let component = "com.example.app.dev/com.example.app.MainActivity";
        assert_eq!(
            parse_resolved_activity(component, package).unwrap(),
            component
        );
        for invalid in [
            "com.example.app/.MainActivity",
            "com.example.app.dev/com.example.app2.MainActivity",
            "com.example.app.dev/com.example.app..MainActivity",
            "com.example.app.dev/com.example.app.MainActivity;id",
        ] {
            assert!(parse_resolved_activity(invalid, package).is_err());
        }
        assert!(
            parse_resolved_activity("com.example.app/com.example.Main", "com.example.app").is_err()
        );
    }

    #[test]
    fn accepts_successful_am_start_and_surfaces_exit_zero_errors() {
        assert!(parse_am_start_output("Starting: Intent { cmp=com.example.app/.MainActivity }\nStatus: ok\nActivity: com.example.app/.MainActivity\nComplete\n").is_ok());
        assert!(
            parse_am_start_output(
                "Starting: Intent { }\nError: Activity not started, unable to resolve Intent\n"
            )
            .is_err()
        );
        assert!(parse_am_start_output("Starting: Intent { }\nStatus: timeout\n").is_err());
    }
}
