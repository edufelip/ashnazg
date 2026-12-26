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
        "ios",
        "diagnose",
        "checkpoint",
        "fork",
        "explore",
        "replay",
        "benchmark",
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
