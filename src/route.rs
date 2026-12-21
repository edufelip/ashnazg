//! Offline compatibility inspection and explicit, admitted Android fixture launches.
use anyhow::{Context, Result, ensure};
use ashnazg::apk_doctor::{self, ApkDoctorReport};
use clap::Args;
use serde::Deserialize;
use serde_json::json;
use std::{fs::OpenOptions, io::Read, os::unix::fs::OpenOptionsExt, path::PathBuf};

#[derive(Args)]
#[command(group(clap::ArgGroup::new("intent").required(true).args(["plan", "execute"])))]
pub struct RunArgs {
    /// Explain an Android launch request without acquiring a worker.
    #[arg(long)]
    plan: Option<PathBuf>,
    /// Execute the pinned fixture on a dedicated Android emulator.
    #[arg(long,requires_all=["serial","output"])]
    execute: Option<PathBuf>,
    #[arg(long, requires = "execute")]
    serial: Option<String>,
    #[arg(long, requires = "execute")]
    output: Option<PathBuf>,
    /// Pause a single pinned flow at its first visible selector for fenced JSON commands on stdin.
    #[arg(long)]
    hold_ready: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Artifact {
    path: PathBuf,
    sha256: String,
    package: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    schema: u8,
    app: Artifact,
    agent: Option<Artifact>,
    backend: String,
    abi: String,
    api: u32,
    requires: Vec<String>,
    suite: Option<PathBuf>,
    workload_sha256: Option<String>,
    /// Optional identity fields are accepted for forward-compatible plans.
    /// They are informational until a live session authority supplies the
    /// matching execution gate; old plans do not need to be rewritten.
    #[serde(default)]
    host_id: Option<String>,
    #[serde(default)]
    build_source_sha: Option<String>,
    #[serde(default)]
    backend_version: Option<String>,
    #[serde(default)]
    mode: Option<String>,
}

use ashnazg::android::{EXTERNAL_OPS as SUPPORTED, descriptor};

fn reasons(request: &Request, app: &ApkDoctorReport, executing: bool) -> Vec<&'static str> {
    let mut reasons = Vec::new();
    match descriptor(&request.backend) {
        Ok(adapter) => {
            if adapter.trust == ashnazg::android::BackendTrust::Experimental {
                reasons.push("experimental_backend");
            }
            // Only an explicit ADB fixture request can enter the live worker
            // gate. It acquires a fresh capacity lease, checks the dedicated
            // serial and verifies installed bytes before launching. A plan
            // cannot promote an adapter, mint a lease or provide host trust.
            let fixture_worker = request.backend == "adb"
                && request.agent.is_some()
                && adapter.trust == ashnazg::android::BackendTrust::Legacy
                && adapter.scope == ashnazg::android::Scope::Device;
            if fixture_worker {
                if request.host_id.is_some()
                    || request.build_source_sha.is_some()
                    || request
                        .backend_version
                        .as_ref()
                        .is_some_and(|v| Some(v) != adapter.backend_version.as_ref())
                    || request.mode.as_deref().is_some_and(|v| v != "relaunch")
                {
                    reasons.push("unsupported_fixture_identity");
                }
            } else if !executing {
                reasons.push("explicit_fixture_backend_required");
            } else {
                reasons.push("live_execution_gate_required");
                if !adapter.qualified {
                    reasons.push("backend_not_promoted");
                }
                if request.host_id.is_none() {
                    reasons.push("host_identity_required");
                }
                if request.build_source_sha.is_none() {
                    reasons.push("build_identity_required");
                }
                if request.backend_version.is_none() {
                    reasons.push("backend_version_required");
                }
                if request.mode.is_none() {
                    reasons.push("execution_mode_required");
                }
            }
            reasons.extend(adapter.reason);
        }
        Err(_) => reasons.push("unsupported_backend"),
    };
    if request.app.package != app.package || request.app.sha256 != app.sha256 {
        reasons.push("app_identity_mismatch");
    }
    if request.api < 34 || app.min_sdk.is_some_and(|min| min > request.api) {
        reasons.push("incompatible_api");
    }
    if !app.abis.is_empty() && !app.abis.contains(&request.abi) {
        reasons.push("missing_abi");
    }
    if request
        .requires
        .iter()
        .any(|cap| !SUPPORTED.contains(&cap.as_str()))
    {
        reasons.push("unsupported_capability");
    }
    match request.backend.as_str() {
        "android-vm" => {
            if !app.within_native_limit {
                reasons.push("native_size_limit");
            }
        }
        "adb" | "auto" => {
            if !app.within_native_limit {
                reasons.push("suite_size_limit");
            }
            if app.package != "dev.ashnazg.fixture" {
                reasons.push("suite_requires_dedicated_fixture");
            }
        }
        _ => {}
    }
    reasons
}

pub fn run(args: RunArgs) -> Result<()> {
    let path = args
        .plan
        .as_deref()
        .or(args.execute.as_deref())
        .context("missing request")?;
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    ensure!(file.metadata()?.is_file(), "not a regular request");
    let mut data = Vec::new();
    file.take(65537).read_to_end(&mut data)?;
    ensure!(data.len() <= 65536, "request too large");
    let mut req: Request =
        serde_json::from_slice(&data).map_err(|_| anyhow::anyhow!("invalid request schema"))?;
    ensure!(
        req.schema == 1
            && !req.requires.is_empty()
            && req.requires.len() <= 32
            && matches!(
                req.abi.as_str(),
                "x86" | "x86_64" | "arm64-v8a" | "armeabi-v7a"
            ),
        "invalid workload"
    );
    let parent = path.parent().context("missing request directory")?;
    req.app.path = parent.join(&req.app.path);
    let app = apk_doctor::diagnose(&req.app.path)?;
    let mut blocked = reasons(&req, &app, args.execute.is_some());
    if args.hold_ready && args.execute.is_some() && req.workload_sha256.is_none() {
        blocked.push("held_launch_requires_workload_sha256");
    }
    if let Some(agent) = &mut req.agent {
        agent.path = parent.join(&agent.path);
        let report = apk_doctor::diagnose(&agent.path)?;
        if !report.within_native_limit {
            blocked.push("agent_size_limit");
        }
        if report.min_sdk.is_some_and(|min| min > req.api)
            || (!report.abis.is_empty() && !report.abis.contains(&req.abi))
        {
            blocked.push("agent_incompatible");
        }
        if report.sha256 != agent.sha256
            || report.package != agent.package
            || agent.package != "dev.ashnazg.agent"
        {
            blocked.push("agent_identity_mismatch");
        }
    } else {
        blocked.push("agent_required");
    }
    if let Some(dir) = &mut req.suite {
        *dir = parent.join(&*dir);
        if !dir.is_dir() || dir.is_symlink() {
            blocked.push("invalid_suite");
        }
    } else {
        blocked.push("suite_required");
    }
    let response = json!({"schema":1,"execution":"offline",
        "eligible_for_launch":false,"backend":null,"reasons":blocked,"app":app,
        "adapter":descriptor(&req.backend).ok(),"endpoints":null,"requires_live_preflight":true});
    if !blocked.is_empty() {
        println!("{response}");
        std::process::exit(2);
    }
    let agent = req.agent.context("missing agent")?;
    crate::suite::launch(json!({
        "suite":req.suite,"workers":1,"strategy":"split","serials":[args.serial],
        "output":args.output,"agent":agent.path,"fixture":req.app.path,"platform":"android",
        "execute":args.execute.is_some(),"inspection":response, "capabilities":SUPPORTED,
        "hold_ready":args.hold_ready,"workload_sha256":req.workload_sha256,
        "inputs":{"backend":"adb","mode":"relaunch","fixture":app.sha256,
        "agent":agent.sha256,"api":req.api,"abi":req.abi,
        "profile":format!("android-{}-{}",req.api,req.abi)}
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn legacy_plan_shape_remains_readable_without_gate_fields() {
        let request: Request = serde_json::from_value(json!({
            "schema": 1,
            "app": {"path": "fixture.apk", "sha256": "a", "package": "dev.ashnazg.fixture"},
            "agent": null,
            "backend": "adb",
            "abi": "x86_64",
            "api": 35,
            "requires": ["ui.tree"],
            "suite": "suite"
        }))
        .expect("old plans must keep decoding");
        assert_eq!(request.backend, "adb");
        assert!(request.host_id.is_none());
        assert!(request.backend_version.is_none());
    }

    #[test]
    fn only_paired_explicit_adb_requests_reach_the_fixture_worker() {
        let mut request: Request = serde_json::from_value(json!({
            "schema": 1,
            "app": {"path": "fixture.apk", "sha256": "a", "package": "dev.ashnazg.fixture"},
            "backend": "adb",
            "abi": "x86_64",
            "api": 35,
            "requires": ["ui.tree"],
            "suite": "suite"
        }))
        .expect("old plans must keep decoding");
        let app = ApkDoctorReport {
            schema_version: 1,
            execution: "offline",
            sha256: "a".into(),
            bytes: 1,
            package: "dev.ashnazg.fixture".into(),
            version_name: None,
            version_code: None,
            min_sdk: Some(1),
            target_sdk: Some(35),
            launchers: vec![],
            abis: vec!["x86_64".into()],
            native_libs: vec![],
            native_limit_bytes: 128 * 1024 * 1024,
            within_native_limit: true,
            debuggable: None,
            required_features: vec![],
            warnings: vec![],
        };
        let blocked = reasons(&request, &app, true);
        assert!(blocked.contains(&"live_execution_gate_required"));
        assert!(blocked.contains(&"host_identity_required"));
        assert!(blocked.contains(&"backend_version_required"));
        request.agent = Some(Artifact {
            path: "agent.apk".into(),
            package: "dev.ashnazg.agent".into(),
            sha256: "b".into(),
        });
        assert!(reasons(&request, &app, true).is_empty());
        request.host_id = Some("other-host".into());
        assert!(reasons(&request, &app, true).contains(&"unsupported_fixture_identity"));
        request.host_id = None;
        for backend in ["auto", "redroid", "google-apksim", "aglose-apksim"] {
            request.backend = backend.to_owned();
            assert!(reasons(&request, &app, false).contains(&"explicit_fixture_backend_required"));
            assert!(reasons(&request, &app, true).contains(&"live_execution_gate_required"));
        }
    }
}
