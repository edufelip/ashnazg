//! The binary must carry its own workflow code even in an untrusted checkout.
use std::{fs, process::Command};

#[test]
fn workflow_commands_are_self_contained() {
    let root = tempfile::tempdir().unwrap();
    let package = root.path().join("scripts");
    fs::create_dir(&package).unwrap();
    fs::write(
        package.join("__init__.py"),
        "raise RuntimeError('shadowed')",
    )
    .unwrap();
    for verb in [
        "init",
        "watch",
        "test",
        "warm",
        "spawn",
        "fleet",
        "route",
        "diagnose",
        "checkpoint",
        "fork",
        "explore",
        "replay",
        "benchmark",
        "devicepack",
        "backend",
        "repair",
        "regression",
        "locate",
        "console",
        "hybrid",
        "visual",
        "grid",
    ] {
        let output = Command::new(env!("CARGO_BIN_EXE_ashnazg"))
            .args(["workflow", verb, "--help"])
            .env("PYTHONPATH", root.path())
            .current_dir(root.path())
            .output()
            .unwrap();
        assert!(
            output.status.success() && !output.stdout.is_empty(),
            "{verb}: {}",
            String::from_utf8_lossy(&output.stderr)
        );
    }
}

#[test]
fn bundled_lab_runs_examples_without_importing_from_the_checkout() {
    let root = tempfile::tempdir().unwrap();
    fs::write(
        root.path().join("scripts.py"),
        "raise RuntimeError('shadowed')",
    )
    .unwrap();
    let examples = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("examples/workflows");
    let run = |args: &[&str], expected: i32| {
        let output = Command::new(env!("CARGO_BIN_EXE_ashnazg"))
            .arg("workflow")
            .args(args.iter().map(|arg| {
                if arg.ends_with(".json") {
                    examples.join(arg)
                } else {
                    std::path::PathBuf::from(arg)
                }
            }))
            .env("PYTHONPATH", root.path())
            .current_dir(root.path())
            .output()
            .unwrap();
        assert_eq!(
            output.status.code(),
            Some(expected),
            "{args:?}: {}",
            String::from_utf8_lossy(&output.stderr)
        );
        serde_json::from_slice::<serde_json::Value>(&output.stdout).unwrap()
    };

    assert_eq!(run(&["devicepack", "list"], 0)["task_count"], 100);
    assert_eq!(
        run(&["repair", "controls-repair.json"], 0)["status"],
        "auto_recovered"
    );
    assert_eq!(
        run(&["repair", "controls-ambiguous.json"], 1)["status"],
        "review"
    );
    assert_eq!(
        run(
            &[
                "locate",
                "controls-locate-snapshot.json",
                "--index",
                "controls-source-index.json"
            ],
            0
        )["status"],
        "located"
    );
    assert_eq!(
        run(&["backend", "--input", "backend-replay.json"], 0)["status"],
        "passed"
    );
    assert_eq!(
        run(
            &[
                "hybrid",
                "hybrid-checkout.json",
                "--fixture",
                "hybrid-checkout-fixture.json"
            ],
            0
        )["mode"],
        "fixture"
    );
    assert_eq!(
        run(
            &[
                "console",
                "--fixture",
                "console-session.json",
                "--html",
                "report.html"
            ],
            0
        )["status"],
        "ready"
    );
    assert!(root.path().join("report.html").is_file());
}

#[test]
fn offline_plans_use_the_platform_backend() {
    let root = tempfile::tempdir().unwrap();
    fs::write(
        root.path().join("flow.json"),
        r#"{"schema":1,"case_id":"fixture.counter","requires":["ui.tree"],
            "steps":[{"id":"frame","op":"assert_visible","target":{"testId":"frame_marker"}}]}"#,
    )
    .unwrap();
    for (platform, backend) in [("android", "adb"), ("ios", "apple-sim")] {
        let output = Command::new(env!("CARGO_BIN_EXE_ashnazg"))
            .args(["test", ".", "--plan", "--platform", platform])
            .current_dir(root.path())
            .output()
            .unwrap();
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
        let plan: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
        assert_eq!(plan["inputs"]["backend"], backend);
        assert_eq!(plan["platform"], platform);
    }
}
