//! Pass only embedded runner sources to isolated Python. A flow directory
//! is data, never a search path for imports, plugins or executables.
use anyhow::{Context, Result, ensure};
use clap::Args;
use serde_json::{Value, json};
use std::{
    io::Seek, os::fd::AsRawFd, os::unix::process::CommandExt, path::PathBuf, process::Command,
};

#[derive(Args)]
#[command(group(clap::ArgGroup::new("intent").required(true).args(["plan", "execute"])))]
pub struct TestArgs {
    /// Directory containing schema 1 flows and an optional suite.json.
    suite: PathBuf,
    /// Expand the workload without starting a worker.
    #[arg(long)]
    plan: bool,
    /// Run on dedicated, prebooted test emulators only. Reinstalls the two fixture packages.
    #[arg(long, requires_all=["output","agent","fixture","serial"])]
    execute: bool,
    #[arg(long, default_value = "1")]
    workers: String,
    #[arg(long, conflicts_with = "repeat")]
    split: bool,
    #[arg(long)]
    repeat: bool,
    /// Load scheduling estimates only from matching, independently verified evidence.
    #[arg(long, num_args=3, value_names=["DIRECTORY", "RUN_ID", "MANIFEST_SHA256"])]
    history: Option<Vec<String>>,
    /// Bind the Android worker to a specific API level and CPU ABI.
    #[arg(long, requires = "abi")]
    api: Option<u32>,
    #[arg(long, requires="api", value_parser=["x86","x86_64","arm64-v8a","armeabi-v7a"])]
    abi: Option<String>,
    /// Explicit device serials, one per available fixture worker.
    #[arg(long, requires = "execute")]
    serial: Vec<String>,
    #[arg(long, requires = "execute")]
    output: Option<PathBuf>,
    #[arg(long, requires = "fixture")]
    agent: Option<PathBuf>,
    #[arg(long, requires = "agent")]
    fixture: Option<PathBuf>,
    #[arg(long,default_value="android",value_parser=["android","ios"])]
    platform: String,
}

#[derive(Args)]
pub struct VerifyArgs {
    directory: PathBuf,
    #[arg(long)]
    run_id: String,
    #[arg(long)]
    manifest_sha256: String,
}

pub fn run(args: TestArgs) -> Result<()> {
    let workers = if args.workers == "auto" {
        ensure!(!args.repeat, "repeat requires an explicit worker count");
        // Planning must be read-only, never create an admission ledger.
        ashnazg::admission::estimate().max(1)
    } else {
        args.workers
            .parse::<u64>()
            .context("expected --workers auto or 1 through 64")?
    };
    ensure!((1..=64).contains(&workers), "expected 1 through 64 workers");
    ensure!(
        args.plan || args.platform == "android",
        "live iOS execution requires the separate qualification harness"
    );
    let mut inputs = json!({"backend":if args.platform=="android"{"adb"}else{"x86sim"},
                          "mode":if args.platform=="android"{"relaunch"}else{"fresh"}});
    if let (Some(api), Some(abi)) = (args.api, args.abi) {
        ensure!(
            args.platform == "android" && api >= 34,
            "unsupported Android configuration"
        );
        inputs["api"] = json!(api);
        inputs["abi"] = json!(abi);
        inputs["profile"] = json!(format!("android-{api}-{abi}"));
    }
    for (role, apk, package) in [
        ("agent", &args.agent, "dev.ashnazg.agent"),
        ("fixture", &args.fixture, "dev.ashnazg.fixture"),
    ] {
        if let Some(path) = apk {
            let report = ashnazg::apk_doctor::diagnose(path)?;
            ensure!(
                report.package == package,
                "unexpected package identity for {role}"
            );
            ensure!(
                report.within_native_limit,
                "APK exceeds fixture staging limit"
            );
            if let Some(api) = args.api {
                ensure!(
                    report.min_sdk.is_none_or(|min| min <= api)
                        && (report.abis.is_empty()
                            || report.abis.iter().any(|abi| inputs["abi"] == *abi)),
                    "incompatible APK"
                );
            }
            inputs[role] = json!(report.sha256);
        }
    }
    launch(
        json!({"suite":args.suite,"workers":workers,"strategy":if args.repeat {"repeat"} else {"split"},
          "serials":args.serial,"history":args.history,"output":args.output,"agent":args.agent,"fixture":args.fixture,
          "platform":args.platform,"execute":args.execute,"inputs":inputs}),
    )
}

pub fn verify(args: VerifyArgs) -> Result<()> {
    launch(
        json!({"verify":args.directory,"run_id":args.run_id,"manifest_sha256":args.manifest_sha256}),
    )
}

pub(crate) fn embedded_sources() -> Value {
    macro_rules! sources {
        ($($name:literal),*)=> {
            json!({$($name:include_str!(concat!("../scripts/",$name,".py"))),*})
        };
    }
    sources!(
        "__init__",
        "experience/__init__",
        "experience/contracts",
        "experience/flight_recorder",
        "suite_cli",
        "suite_launch",
        "suite_plan",
        "suite_io",
        "suite_runner",
        "suite_queue",
        "suite_evidence",
        "suite_junit",
        "fleet_benchmark",
        "flow_spec",
        "suite_android",
        "session_status",
        "android_bundle_check",
        "benchmark",
        "harness",
        "integration",
        "agent_session_benchmark",
        "redroid",
        "session_data",
        "ci_emulator"
    )
}

const BOOTSTRAP: &str = r#"
import json, os, pathlib, sys, tempfile
if len(sys.argv) == 2:
    with os.fdopen(int(sys.argv[1]), "rb") as payload:
        sources, options, binary = json.load(payload)
else:
    sources, options, binary = json.load(sys.stdin)
with tempfile.TemporaryDirectory(prefix="ashnazg-suite-") as directory:
    root = pathlib.Path(directory)
    (root / "scripts").mkdir(mode=0o700)
    for name, content in sources.items():
        path = root / "scripts" / (name + ".py")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    sys.path.insert(0, directory)
    if "workflow_argv" in options:
        from scripts.workflows.__main__ import main
        sys.exit(main(options["workflow_argv"]))
    from scripts.suite_cli import main
    sys.exit(main(binary, options))
"#;

pub(crate) fn launch(options: Value) -> Result<()> {
    launch_bundle(embedded_sources(), options)
}

pub(crate) fn launch_bundle(files: Value, options: Value) -> Result<()> {
    let mut file = tempfile::tempfile()?;
    serde_json::to_writer(&file, &(files, &options, std::env::current_exe()?))?;
    file.rewind()?;
    let mut command = Command::new("python3");
    command.args(["-I", "-B", "-c", BOOTSTRAP]);
    if options["hold_ready"] == true {
        // Preserve the caller's control stream. Only this child inherits the
        // unnamed payload file, which is closed before loading worker code.
        let fd = file.as_raw_fd();
        ensure!(fd > libc::STDERR_FILENO, "missing standard stream");
        command.arg(fd.to_string());
        // SAFETY: file is live through exec. fcntl is async-signal-safe and
        // only changes this descriptor's close-on-exec flag.
        unsafe {
            command.pre_exec(move || {
                if libc::fcntl(fd, libc::F_SETFD, 0) < 0 {
                    return Err(std::io::Error::last_os_error());
                }
                Ok(())
            });
        }
    } else {
        command.stdin(file);
    }
    let err = command
        .env_remove("ASHNAZG_TOKEN")
        .env_remove("ASHNAZG_AGENT_ADDR")
        .exec();
    Err(err).context("cannot start isolated Python 3 suite runner")
}

#[cfg(test)]
mod tests {
    use super::*;
    use clap::Parser;
    #[test]
    fn production_bundle_imports_android_worker_outside_the_repository() {
        let empty = tempfile::tempdir().unwrap();
        let mut file = tempfile::tempfile().unwrap();
        serde_json::to_writer(&file, &(embedded_sources(), json!({}), "unused")).unwrap();
        file.rewind().unwrap();
        let check = BOOTSTRAP.replace(
            "sys.exit(main(binary, options))",
            "from scripts.suite_android import AndroidWorker\n    from scripts.suite_launch import LaunchWorker\n    from scripts.integration import read_mcp_line",
        );
        let result = Command::new("python3")
            .args(["-I", "-B", "-c", &check])
            .current_dir(empty.path())
            .stdin(file)
            .output()
            .unwrap();
        assert!(
            result.status.success(),
            "{}",
            String::from_utf8_lossy(&result.stderr)
        );
    }
    #[derive(Parser)]
    struct Opts {
        #[command(flatten)]
        args: TestArgs,
    }
    #[test]
    fn execution_requires_explicit_devices_and_apks() {
        assert!(Opts::try_parse_from(["suite", "flows", "--execute"]).is_err());
        assert!(Opts::try_parse_from(["suite", "flows", "--plan", "--execute"]).is_err());
        assert!(Opts::try_parse_from(["suite", "flows", "--plan", "--split", "--repeat"]).is_err());
        assert!(Opts::try_parse_from(["suite", "flows", "--plan"]).is_ok());
    }
}
