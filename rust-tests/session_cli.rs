#![cfg(unix)]

use std::fs;
use std::path::Path;
use std::process::Command;
use std::thread;
use std::time::Duration;

use serde_json::Value;
use std::os::unix::fs::PermissionsExt;

/// macOS places its temporary directory behind the `/var` symlink, and the
/// authority rejects aliased paths.
fn tempdir() -> tempfile::TempDir {
    let parent = fs::canonicalize(std::env::temp_dir()).unwrap();
    tempfile::tempdir_in(parent).unwrap()
}

fn run_cli(state: &Path, args: &[&str]) -> std::process::Output {
    Command::new(env!("CARGO_BIN_EXE_ashnazg"))
        .env_clear()
        .env("ASHNAZG_STATE_ROOT", state.join("state"))
        .env("PATH", std::env::var_os("PATH").unwrap_or_default())
        .current_dir(state)
        .args(args)
        .output()
        .unwrap()
}

fn fixture() -> tempfile::TempDir {
    let root = tempdir();
    fs::create_dir(root.path().join("worktree")).unwrap();
    root
}

fn start(root: &Path, owner: &str) -> (Value, std::path::PathBuf) {
    let proof = root.join(format!("{owner}.proof"));
    let output = run_cli(
        root,
        &[
            "session",
            "start",
            "--worktree",
            root.join("worktree").to_str().unwrap(),
            "--owner-id",
            owner,
            "--backend",
            "redroid",
            "--mode",
            "fresh",
            "--client-kind",
            "cli",
            "--ttl-seconds",
            "300",
            "--proof-out",
            proof.to_str().unwrap(),
        ],
    );
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    (serde_json::from_slice(&output.stdout).unwrap(), proof)
}

#[test]
fn session_cli_handles_safe_status_proofs_and_stale_mutation() {
    let root = fixture();
    let (handle, proof) = start(root.path(), "agent-a");
    assert_eq!(handle["generation"], 1);
    assert!(handle.get("proof").is_none());
    assert_eq!(
        fs::metadata(&proof).unwrap().permissions().mode() & 0o777,
        0o600
    );

    let status = run_cli(
        root.path(),
        &[
            "session",
            "status",
            "--session-id",
            handle["session_id"].as_str().unwrap(),
        ],
    );
    assert!(status.status.success());
    let view: Value = serde_json::from_slice(&status.stdout).unwrap();
    assert_eq!(view["owner_id"], "agent-a");

    let asserted = run_cli(
        root.path(),
        &[
            "session",
            "assert",
            "--session-id",
            handle["session_id"].as_str().unwrap(),
            "--generation",
            "1",
            "--owner-id",
            "agent-a",
            "--proof-file",
            proof.to_str().unwrap(),
            "--operation",
            "input",
        ],
    );
    assert!(asserted.status.success());

    let stale = run_cli(
        root.path(),
        &[
            "session",
            "drain",
            "--session-id",
            handle["session_id"].as_str().unwrap(),
            "--generation",
            "99",
            "--owner-id",
            "agent-a",
            "--proof-file",
            proof.to_str().unwrap(),
        ],
    );
    assert!(!stale.status.success());
    assert!(String::from_utf8_lossy(&stale.stderr).contains("stale_generation"));
}

#[test]
fn session_cli_rejects_public_labels_without_a_private_proof() {
    let root = fixture();
    let (handle, _proof) = start(root.path(), "agent-a");
    let output = run_cli(
        root.path(),
        &[
            "session",
            "drain",
            "--session-id",
            handle["session_id"].as_str().unwrap(),
            "--generation",
            "1",
            "--owner-id",
            "agent-a",
        ],
    );
    assert!(!output.status.success());
    assert!(String::from_utf8_lossy(&output.stderr).contains("proof-file"));
}

#[test]
fn session_cli_owner_binding_allows_recovery_after_owner_exit() {
    let root = fixture();
    let proof = root.path().join("old.proof");
    let output = Command::new("sh")
        .arg("-c")
        .arg(
            "exec \"$1\" session start --worktree \"$2\" --owner-id old --backend redroid \
             --mode fresh --client-kind cli --ttl-seconds 1 --owner-pid $$ --proof-out \"$3\"",
        )
        .arg("ashnazg-owner")
        .arg(env!("CARGO_BIN_EXE_ashnazg"))
        .arg(root.path().join("worktree"))
        .arg(&proof)
        .env_clear()
        .env("ASHNAZG_STATE_ROOT", root.path().join("state"))
        .env("PATH", std::env::var_os("PATH").unwrap_or_default())
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let handle: Value = serde_json::from_slice(&output.stdout).unwrap();
    thread::sleep(Duration::from_millis(1_200));

    let new_proof = root.path().join("new.proof");
    let owner_pid = std::process::id().to_string();
    let recovered = run_cli(
        root.path(),
        &[
            "session",
            "recover",
            "--session-id",
            handle["session_id"].as_str().unwrap(),
            "--owner-id",
            "new",
            "--owner-pid",
            &owner_pid,
            "--proof-out",
            // A bare name is a valid destination in the current directory.
            "new.proof",
        ],
    );
    assert!(
        recovered.status.success(),
        "{}",
        String::from_utf8_lossy(&recovered.stderr)
    );
    let recovered: Value = serde_json::from_slice(&recovered.stdout).unwrap();
    assert_eq!(recovered["generation"], 2);
    assert_eq!(fs::read(&new_proof).unwrap().len(), 32);

    let old = run_cli(
        root.path(),
        &[
            "session",
            "assert",
            "--session-id",
            handle["session_id"].as_str().unwrap(),
            "--generation",
            "1",
            "--owner-id",
            "old",
            "--proof-file",
            proof.to_str().unwrap(),
            "--operation",
            "input",
        ],
    );
    assert!(!old.status.success());
    assert!(String::from_utf8_lossy(&old.stderr).contains("stale_generation"));
}

#[test]
fn session_cli_cleanup_is_targeted_and_stale_cleanup_preserves_sentinel() {
    let root = fixture();
    let (handle, proof) = start(root.path(), "agent-a");
    let session_root = root
        .path()
        .join("state/sessions")
        .join(handle["session_id"].as_str().unwrap());
    let credential = session_root.join("credentials/agent.json");
    let sentinel = session_root.join("credentials/foreign-sentinel");
    fs::write(&credential, b"synthetic credential").unwrap();
    fs::write(&sentinel, b"must survive").unwrap();
    fs::set_permissions(&credential, fs::Permissions::from_mode(0o600)).unwrap();
    fs::set_permissions(&sentinel, fs::Permissions::from_mode(0o600)).unwrap();

    let cleanup = run_cli(
        root.path(),
        &[
            "session",
            "cleanup",
            "--session-id",
            handle["session_id"].as_str().unwrap(),
            "--generation",
            "1",
            "--owner-id",
            "agent-a",
            "--proof-file",
            proof.to_str().unwrap(),
            "--target",
            "credentials",
        ],
    );
    assert!(
        cleanup.status.success(),
        "{}",
        String::from_utf8_lossy(&cleanup.stderr)
    );
    assert!(!credential.exists());
    assert_eq!(fs::read(&sentinel).unwrap(), b"must survive");

    let stale = run_cli(
        root.path(),
        &[
            "session",
            "cleanup",
            "--session-id",
            handle["session_id"].as_str().unwrap(),
            "--generation",
            "99",
            "--owner-id",
            "agent-a",
            "--proof-file",
            proof.to_str().unwrap(),
            "--target",
            "credentials",
        ],
    );
    assert!(!stale.status.success());
    assert!(String::from_utf8_lossy(&stale.stderr).contains("stale_generation"));
    assert_eq!(fs::read(&sentinel).unwrap(), b"must survive");
}

#[test]
fn session_cli_exposes_private_roots_and_bundle_pin_verify_commands() {
    let root = fixture();
    let (handle, proof) = start(root.path(), "agent-a");
    let fence = [
        "--session-id",
        handle["session_id"].as_str().unwrap(),
        "--generation",
        "1",
        "--owner-id",
        "agent-a",
        "--proof-file",
        proof.to_str().unwrap(),
    ];

    let mut roots_args = vec!["session", "roots"];
    roots_args.extend(fence);
    let roots = run_cli(root.path(), &roots_args);
    assert!(
        roots.status.success(),
        "{}",
        String::from_utf8_lossy(&roots.stderr)
    );
    let roots_json: Value = serde_json::from_slice(&roots.stdout).unwrap();
    for name in ["app", "metro", "mock", "reverse", "evidence"] {
        assert!(roots_json[name].as_str().unwrap().ends_with(name));
    }

    let digest = "a".repeat(64);
    let mut pin_args = vec!["session", "pin-bundle"];
    pin_args.extend(fence);
    pin_args.extend(["--bundle-id", "com.example.agent.dev", "--digest", &digest]);
    let pinned = run_cli(root.path(), &pin_args);
    assert!(
        pinned.status.success(),
        "{}",
        String::from_utf8_lossy(&pinned.stderr)
    );
    let pinned_json: Value = serde_json::from_slice(&pinned.stdout).unwrap();
    assert_eq!(
        pinned_json["app_identity"]["bundle_id"],
        "com.example.agent.dev"
    );
    assert_eq!(pinned_json["app_identity"]["digest"], digest);

    let mut verify_args = vec!["session", "verify-bundle"];
    verify_args.extend(fence);
    verify_args.extend([
        "--bundle-id",
        "com.example.agent.dev",
        "--observed-bundle-id",
        "com.example.agent.dev",
    ]);
    let verified = run_cli(root.path(), &verify_args);
    assert!(verified.status.success());

    let mut mismatch_args = vec!["session", "verify-bundle"];
    mismatch_args.extend(fence);
    mismatch_args.extend([
        "--bundle-id",
        "com.example.agent.dev",
        "--observed-bundle-id",
        "com.example.foreign.dev",
    ]);
    let mismatch = run_cli(root.path(), &mismatch_args);
    assert!(!mismatch.status.success());
    assert!(String::from_utf8_lossy(&mismatch.stderr).contains("bundle identity"));
}

#[test]
fn session_cli_starts_a_fixture_scope_and_persists_its_policy() {
    let root = fixture();
    let proof = root.path().join("scoped.proof");
    let output = run_cli(
        root.path(),
        &[
            "session",
            "start",
            "--worktree",
            root.path().join("worktree").to_str().unwrap(),
            "--owner-id",
            "agent-scoped",
            "--backend",
            "adb",
            "--mode",
            "fresh",
            "--client-kind",
            "cli",
            "--proof-out",
            proof.to_str().unwrap(),
            "--action-scope",
            "fixture",
            "--allow-package",
            "com.example.fixture",
            "--allow-operation",
            "tap",
        ],
    );
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let handle: Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(handle["action_scope"]["profile"], "fixture");
    assert_eq!(handle["action_scope"]["packages"][0], "com.example.fixture");
    assert_eq!(handle["action_scope"]["operations"][0], "tap");
    let path = root
        .path()
        .join("state/sessions")
        .join(handle["session_id"].as_str().unwrap())
        .join("lease.json");
    let record: Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
    assert_eq!(record["schema"], 2);
    assert_eq!(record["action_scope"], handle["action_scope"]);
}

#[test]
fn session_cli_rejects_invalid_scope_issuance() {
    let root = fixture();
    let proof = root.path().join("bad.proof");
    let worktree = root.path().join("worktree");
    for (backend, flags, expected) in [
        ("adb", vec![], "require --action-scope"),
        ("redroid", vec!["--action-scope", "fixture"], "adb backend"),
        (
            "adb",
            vec![
                "--action-scope",
                "attended",
                "--allow-operation",
                "long-press",
            ],
            "--owner-pid",
        ),
        (
            "adb",
            vec!["--action-scope", "read-only", "--allow-operation", "tap"],
            "operation unavailable",
        ),
        (
            "adb",
            vec!["--action-scope", "fixture", "--allow-operation", "install"],
            "invalid value",
        ),
    ] {
        let mut args = vec![
            "session",
            "start",
            "--worktree",
            worktree.to_str().unwrap(),
            "--owner-id",
            "agent-bad",
            "--backend",
            backend,
            "--mode",
            "fresh",
            "--client-kind",
            "cli",
            "--proof-out",
            proof.to_str().unwrap(),
            "--allow-package",
            "com.example.fixture",
        ];
        args.extend(flags);
        let output = run_cli(root.path(), &args);
        assert!(!output.status.success());
        let error = String::from_utf8_lossy(&output.stderr);
        assert!(error.contains(expected), "{error}");
        assert!(!proof.exists());
    }
}
