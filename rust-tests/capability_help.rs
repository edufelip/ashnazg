use std::fs;
use std::path::Path;
use std::process::Command;
use std::sync::atomic::{AtomicUsize, Ordering};

use ashnazg::capability_help::{
    BinaryIdentity, CapabilityRequest, HostPlatform, Maturity, QualificationStatus,
    QualifyingReceipt, dispatch_checked, evaluate, format_long_help, load_manifest_file,
    load_receipts_file, parse_help_commands,
};
use serde_json::Value;

const PINNED_V031_HELP: &str = r#"Host control CLI and MCP server for Ashnazg Android agent

Usage: ashnazg [COMMAND]

Commands:
  mcp      Run the MCP server. Defaults to stdio; --http starts authenticated Streamable HTTP.
  rpc      Perform one guest JSON-RPC call.
  install  Install an APK through adb on the explicit ANDROID_SERIAL device.
  up       Start the native macOS Apple Silicon Linux VM and loopback ADB relay.
  help     Print this message or the help of the given subcommand(s)

Options:
  -h, --help     Print help
  -V, --version  Print version
"#;

const SAMPLE_SHA: &str = "509a74a329529f764f8fef955f45c04eed3e02cc";
const SAMPLE_MANIFEST_SHA: &str =
    "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";

fn run_cli_clean(cwd: &Path, home: &Path, args: &[&str]) -> std::process::Output {
    Command::new(env!("CARGO_BIN_EXE_ashnazg"))
        .env_clear()
        .env("HOME", home)
        .env("PATH", "")
        .current_dir(cwd)
        .args(args)
        .output()
        .unwrap()
}

#[test]
fn worked_example_v031_lists_mcp_and_marks_test_unavailable_without_suggesting_it() {
    let request = CapabilityRequest {
        binary: BinaryIdentity {
            package_version: "0.3.1".into(),
            release: Some("v0.3.1".into()),
            runtime_source_sha: Some(SAMPLE_SHA.into()),
            manifest_sha256: Some(SAMPLE_MANIFEST_SHA.into()),
        },
        host: HostPlatform::new("linux", "x86_64"),
        commands: vec!["mcp".into()],
        receipts: vec![],
        query: Some("test".into()),
    };

    let report = evaluate(&request).unwrap();
    let mcp = report
        .commands
        .iter()
        .find(|row| row.path == "mcp")
        .expect("mcp row present");
    assert!(mcp.compiled);
    assert!(mcp.available);
    assert_eq!(mcp.release.as_deref(), Some("v0.3.1"));
    assert_eq!(mcp.maturity, Maturity::Released);

    let query = report.query.expect("query result present");
    assert_eq!(query.query, "test");
    assert!(!query.available);
    assert!(query.suggested_commands.is_empty());
    assert!(!query.row.compiled);
    assert_eq!(query.row.reason.as_deref(), Some("not_compiled_in_binary"));
}

#[test]
fn removing_host_match_changes_only_qualification_not_other_row_fields() {
    let receipt = QualifyingReceipt {
        command_path: "mcp".into(),
        source_sha: SAMPLE_SHA.into(),
        manifest_sha256: Some(SAMPLE_MANIFEST_SHA.into()),
        host: HostPlatform::new("macos", "aarch64"),
        passed: true,
        evidence_ref: "docs/evidence/public-runtime-0.3.1/receipt.json".into(),
    };

    let matched = evaluate(&CapabilityRequest {
        binary: BinaryIdentity {
            package_version: "0.3.1".into(),
            release: Some("v0.3.1".into()),
            runtime_source_sha: Some(SAMPLE_SHA.into()),
            manifest_sha256: Some(SAMPLE_MANIFEST_SHA.into()),
        },
        host: HostPlatform::new("macos", "aarch64"),
        commands: vec!["mcp".into()],
        receipts: vec![receipt.clone()],
        query: None,
    })
    .unwrap();

    let other_host = evaluate(&CapabilityRequest {
        binary: BinaryIdentity {
            package_version: "0.3.1".into(),
            release: Some("v0.3.1".into()),
            runtime_source_sha: Some(SAMPLE_SHA.into()),
            manifest_sha256: Some(SAMPLE_MANIFEST_SHA.into()),
        },
        host: HostPlatform::new("linux", "x86_64"),
        commands: vec!["mcp".into()],
        receipts: vec![receipt],
        query: None,
    })
    .unwrap();

    let row_matched = &matched.commands[0];
    let row_other = &other_host.commands[0];

    assert_eq!(row_matched.path, row_other.path);
    assert_eq!(row_matched.compiled, row_other.compiled);
    assert_eq!(row_matched.release, row_other.release);
    assert_eq!(row_matched.maturity, row_other.maturity);

    assert_eq!(row_matched.qualification, QualificationStatus::Qualified);
    assert_eq!(
        row_matched.evidence_ref.as_deref(),
        Some("docs/evidence/public-runtime-0.3.1/receipt.json")
    );
    assert_eq!(row_matched.reason, None);

    assert_eq!(row_other.qualification, QualificationStatus::Unqualified);
    assert_eq!(row_other.evidence_ref, None);
    assert_eq!(row_other.reason.as_deref(), Some("receipt_host_mismatch"));
}

#[test]
fn receipt_from_different_source_sha_or_manifest_cannot_qualify() {
    let other_sha = "1111111111111111111111111111111111111111";
    let other_manifest = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";

    for (receipt_sha, receipt_manifest, expected_reason) in [
        (
            other_sha,
            Some(SAMPLE_MANIFEST_SHA),
            "receipt_source_sha_mismatch",
        ),
        (
            SAMPLE_SHA,
            Some(other_manifest),
            "receipt_manifest_mismatch",
        ),
    ] {
        let report = evaluate(&CapabilityRequest {
            binary: BinaryIdentity {
                package_version: "0.3.2".into(),
                release: Some("v0.3.2".into()),
                runtime_source_sha: Some(SAMPLE_SHA.into()),
                manifest_sha256: Some(SAMPLE_MANIFEST_SHA.into()),
            },
            host: HostPlatform::new("linux", "x86_64"),
            commands: vec!["mcp".into()],
            receipts: vec![QualifyingReceipt {
                command_path: "mcp".into(),
                source_sha: receipt_sha.into(),
                manifest_sha256: receipt_manifest.map(str::to_owned),
                host: HostPlatform::new("linux", "x86_64"),
                passed: true,
                evidence_ref: "docs/evidence/test/receipt.json".into(),
            }],
            query: None,
        })
        .unwrap();

        let row = &report.commands[0];
        assert_eq!(row.qualification, QualificationStatus::Unqualified);
        assert_eq!(row.evidence_ref, None);
        assert_eq!(row.reason.as_deref(), Some(expected_reason));
    }

    // Missing manifest on both binary and receipt stays unknown — never qualifies.
    let no_manifest = evaluate(&CapabilityRequest {
        binary: BinaryIdentity {
            package_version: "0.3.2".into(),
            release: Some("v0.3.2".into()),
            runtime_source_sha: Some(SAMPLE_SHA.into()),
            manifest_sha256: None,
        },
        host: HostPlatform::new("linux", "x86_64"),
        commands: vec!["mcp".into()],
        receipts: vec![QualifyingReceipt {
            command_path: "mcp".into(),
            source_sha: SAMPLE_SHA.into(),
            manifest_sha256: None,
            host: HostPlatform::new("linux", "x86_64"),
            passed: true,
            evidence_ref: "docs/evidence/test/receipt.json".into(),
        }],
        query: None,
    })
    .unwrap();
    assert_eq!(
        no_manifest.commands[0].qualification,
        QualificationStatus::Unknown
    );
    assert_eq!(no_manifest.commands[0].evidence_ref, None);
    assert_eq!(
        no_manifest.commands[0].reason.as_deref(),
        Some("missing_manifest_evidence")
    );

    // Unstamped source build cannot qualify via runtime_source_sha even if a receipt exists.
    let unstamped = evaluate(&CapabilityRequest {
        binary: BinaryIdentity {
            package_version: "0.3.2".into(),
            release: None,
            runtime_source_sha: None,
            manifest_sha256: None,
        },
        host: HostPlatform::new("linux", "x86_64"),
        commands: vec!["mcp".into()],
        receipts: vec![QualifyingReceipt {
            command_path: "mcp".into(),
            source_sha: SAMPLE_SHA.into(),
            manifest_sha256: None,
            host: HostPlatform::new("linux", "x86_64"),
            passed: true,
            evidence_ref: "docs/evidence/test/receipt.json".into(),
        }],
        query: None,
    })
    .unwrap();
    assert_eq!(
        unstamped.commands[0].qualification,
        QualificationStatus::Unknown
    );
    assert_eq!(unstamped.commands[0].evidence_ref, None);
    assert_eq!(
        unstamped.commands[0].reason.as_deref(),
        Some("unstamped_source_build")
    );
}

#[test]
fn pinned_v031_transcript_never_suggests_source_only_test_and_makes_zero_backend_calls() {
    let transcript_commands = parse_help_commands(PINNED_V031_HELP);
    assert_eq!(transcript_commands, vec!["install", "mcp", "rpc", "up"]);

    let backend_calls = AtomicUsize::new(0);
    let request = CapabilityRequest {
        binary: BinaryIdentity {
            package_version: "0.3.1".into(),
            release: Some("v0.3.1".into()),
            runtime_source_sha: Some(SAMPLE_SHA.into()),
            manifest_sha256: None,
        },
        host: HostPlatform::new("linux", "x86_64"),
        commands: transcript_commands,
        receipts: vec![],
        query: Some("test".into()),
    };
    let report = evaluate(&request).unwrap();
    let query = report.query.as_ref().unwrap();
    if query.available {
        backend_calls.fetch_add(1, Ordering::SeqCst);
    }
    assert!(!query.available);
    assert!(query.suggested_commands.is_empty());
    assert_eq!(backend_calls.load(Ordering::SeqCst), 0);

    // On linux/x86_64, `up` is compiled in the v0.3.1 transcript but requires macOS/aarch64.
    let up_row = report.commands.iter().find(|r| r.path == "up").unwrap();
    assert!(up_row.compiled);
    assert!(!up_row.available);
    assert_eq!(up_row.maturity, Maturity::Experimental);
    assert_eq!(up_row.reason.as_deref(), Some("unsupported_host_platform"));
    assert!(!format_long_help(&report).contains("test ["));
}

#[test]
fn commands_packaged_in_v040_are_not_labelled_source_only() {
    let report = |commands: &[&str]| {
        evaluate(&CapabilityRequest {
            binary: BinaryIdentity {
                package_version: "0.4.0".into(),
                release: Some("v0.4.0".into()),
                runtime_source_sha: Some(SAMPLE_SHA.into()),
                manifest_sha256: Some(SAMPLE_MANIFEST_SHA.into()),
            },
            host: HostPlatform::new("linux", "x86_64"),
            commands: commands.iter().map(|name| (*name).to_owned()).collect(),
            receipts: vec![],
            query: None,
        })
        .unwrap()
    };

    for row in report(&[
        "apk-doctor",
        "capabilities",
        "capacity",
        "explore-step",
        "install",
        "mcp",
        "rpc",
        "run",
        "session start",
        "test",
        "verify",
        "workflow",
    ])
    .commands
    {
        assert_eq!(row.maturity, Maturity::Released, "{}", row.path);
        // Shipping a command is not evidence that it qualified on this host.
        assert_eq!(row.qualification, QualificationStatus::Unknown);
    }
    for row in report(&["linux-sim", "pool", "up", "x86sim"]).commands {
        assert_eq!(row.maturity, Maturity::Experimental, "{}", row.path);
    }
    // A command added after this release must not inherit the released label.
    let later = report(&["added-later"]);
    assert_eq!(later.commands[0].maturity, Maturity::SourceOnly);
}

#[test]
fn commands_missing_from_the_binary_are_never_labelled_released() {
    for (version, query) in [
        ("0.3.1", "test"),
        ("0.3.1", "workflow"),
        ("0.4.0", "session bogus"),
    ] {
        let report = evaluate(&CapabilityRequest {
            binary: BinaryIdentity {
                package_version: version.into(),
                release: Some(format!("v{version}")),
                runtime_source_sha: Some(SAMPLE_SHA.into()),
                manifest_sha256: None,
            },
            host: HostPlatform::new("linux", "x86_64"),
            commands: vec!["mcp".into(), "session start".into()],
            receipts: vec![],
            query: Some(query.into()),
        })
        .unwrap();
        let row = &report.query.unwrap().row;
        assert!(!row.compiled);
        assert_eq!(row.maturity, Maturity::SourceOnly, "{query}");
    }
}

#[test]
fn cli_inventory_matches_help_and_is_project_independent_across_empty_homes() {
    let empty_home_a = tempfile::tempdir().unwrap();
    let empty_home_b = tempfile::tempdir().unwrap();
    let empty_dir = tempfile::tempdir().unwrap();
    let fixture_a = tempfile::tempdir().unwrap();
    let fixture_b = tempfile::tempdir().unwrap();

    fs::write(fixture_a.path().join("package.json"), r#"{"name":"alpha"}"#).unwrap();
    fs::write(
        fixture_b.path().join("Cargo.toml"),
        "[package]\nname=\"beta\"\n",
    )
    .unwrap();

    let help_out = run_cli_clean(empty_dir.path(), empty_home_a.path(), &["--help"]);
    assert!(help_out.status.success());
    let help_text = String::from_utf8(help_out.stdout).unwrap();
    let help_commands = parse_help_commands(&help_text);
    assert!(help_commands.contains(&"capabilities".to_string()));
    assert!(help_commands.contains(&"mcp".to_string()));
    assert!(help_commands.contains(&"test".to_string()));
    // Long help reuses the capability summary formatter.
    assert!(help_text.contains("Command capability summary"));

    let out_empty = run_cli_clean(
        empty_dir.path(),
        empty_home_a.path(),
        &["capabilities", "--json"],
    );
    assert!(
        out_empty.status.success(),
        "{}",
        String::from_utf8_lossy(&out_empty.stderr)
    );
    let out_a = run_cli_clean(
        fixture_a.path(),
        empty_home_a.path(),
        &["capabilities", "--json"],
    );
    let out_b = run_cli_clean(
        fixture_b.path(),
        empty_home_b.path(),
        &["capabilities", "--json"],
    );
    assert!(out_a.status.success());
    assert!(out_b.status.success());

    let json_empty: Value = serde_json::from_slice(&out_empty.stdout).unwrap();
    let json_a: Value = serde_json::from_slice(&out_a.stdout).unwrap();
    let json_b: Value = serde_json::from_slice(&out_b.stdout).unwrap();

    // Project independence: identical inventory across empty dir and two unrelated fixture roots.
    assert_eq!(json_empty, json_a);
    assert_eq!(json_empty, json_b);
    assert_eq!(json_empty["schema"], 1);
    assert_eq!(json_empty["backend_calls"], 0);
    assert_eq!(json_empty["live_execution"], "not_performed");

    // Top-level commands emitted by `capabilities --json` match actual `--help`.
    let mut top_level: Vec<String> = json_empty["commands"]
        .as_array()
        .unwrap()
        .iter()
        .map(|row| row["path"].as_str().unwrap().to_string())
        .filter(|path| !path.contains(' '))
        .collect();
    top_level.sort();
    assert_eq!(top_level, help_commands);

    // No files, sockets, downloads, or state created inside the empty homes.
    assert_eq!(fs::read_dir(empty_home_a.path()).unwrap().count(), 0);
    assert_eq!(fs::read_dir(empty_home_b.path()).unwrap().count(), 0);

    // Querying an unavailable command through the public CLI returns available=false and zero backend calls.
    let missing_query = run_cli_clean(
        empty_dir.path(),
        empty_home_a.path(),
        &["capabilities", "--json", "--query", "nonexistent"],
    );
    assert!(missing_query.status.success());
    let query_json: Value = serde_json::from_slice(&missing_query.stdout).unwrap();
    assert_eq!(query_json["query"]["available"], false);
    assert_eq!(
        query_json["query"]["suggested_commands"],
        serde_json::json!([])
    );
    assert_eq!(query_json["backend_calls"], 0);
}

#[test]
fn dispatch_checked_never_calls_backend_for_unavailable_or_unsupported_commands() {
    let calls = AtomicUsize::new(0);
    let unavailable = CapabilityRequest {
        binary: BinaryIdentity {
            package_version: "0.3.1".into(),
            release: Some("v0.3.1".into()),
            runtime_source_sha: Some(SAMPLE_SHA.into()),
            manifest_sha256: None,
        },
        host: HostPlatform::new("linux", "x86_64"),
        commands: vec!["mcp".into(), "up".into()],
        receipts: vec![],
        query: Some("test".into()),
    };
    let (report, out) = dispatch_checked(&unavailable, |_| {
        calls.fetch_add(1, Ordering::SeqCst);
        Ok("ran")
    })
    .unwrap();
    assert!(!report.query.unwrap().available);
    assert_eq!(out, None);
    assert_eq!(calls.load(Ordering::SeqCst), 0);

    // Compiled but unsupported on linux/x86_64 (`up` requires macos/aarch64).
    let unsupported = CapabilityRequest {
        query: Some("up".into()),
        ..unavailable.clone()
    };
    let (report, out) = dispatch_checked(&unsupported, |_| {
        calls.fetch_add(1, Ordering::SeqCst);
        Ok("ran")
    })
    .unwrap();
    assert!(!report.query.unwrap().available);
    assert_eq!(out, None);
    assert_eq!(calls.load(Ordering::SeqCst), 0);

    // Available command invokes backend once and updates report accounting.
    let available = CapabilityRequest {
        query: Some("mcp".into()),
        ..unavailable
    };
    let (report, out) = dispatch_checked(&available, |row| {
        calls.fetch_add(1, Ordering::SeqCst);
        Ok(row.path.clone())
    })
    .unwrap();
    assert!(report.query.unwrap().available);
    assert_eq!(out.as_deref(), Some("mcp"));
    assert_eq!(calls.load(Ordering::SeqCst), 1);
    assert_eq!(report.backend_calls, 1);
    assert_eq!(report.live_execution, "dispatched");
}

#[test]
fn wrapped_help_descriptions_and_conflicting_or_cross_host_failed_receipts_are_handled_safely() {
    let wrapped_help = r#"Host control CLI

Usage: ashnazg [COMMAND]

Commands:
  mcp      Run the MCP server. Defaults to stdio; --http starts
           authenticated Streamable HTTP on loopback.
  install  Install an APK through adb on the explicit
           device serial.
  help     Print this message or the help of the given subcommand(s)
"#;
    assert_eq!(parse_help_commands(wrapped_help), vec!["install", "mcp"]);

    // Conflicting passing and failing exact-match receipts must fail closed.
    let conflicting = evaluate(&CapabilityRequest {
        binary: BinaryIdentity {
            package_version: "0.3.2".into(),
            release: Some("v0.3.2".into()),
            runtime_source_sha: Some(SAMPLE_SHA.into()),
            manifest_sha256: Some(SAMPLE_MANIFEST_SHA.into()),
        },
        host: HostPlatform::new("linux", "x86_64"),
        commands: vec!["mcp".into()],
        receipts: vec![
            QualifyingReceipt {
                command_path: "mcp".into(),
                source_sha: SAMPLE_SHA.into(),
                manifest_sha256: Some(SAMPLE_MANIFEST_SHA.into()),
                host: HostPlatform::new("linux", "x86_64"),
                passed: true,
                evidence_ref: "docs/evidence/a-pass/receipt.json".into(),
            },
            QualifyingReceipt {
                command_path: "mcp".into(),
                source_sha: SAMPLE_SHA.into(),
                manifest_sha256: Some(SAMPLE_MANIFEST_SHA.into()),
                host: HostPlatform::new("linux", "x86_64"),
                passed: false,
                evidence_ref: "docs/evidence/b-fail/receipt.json".into(),
            },
        ],
        query: None,
    })
    .unwrap();
    assert_eq!(
        conflicting.commands[0].qualification,
        QualificationStatus::Unqualified
    );
    assert_eq!(conflicting.commands[0].evidence_ref, None);
    assert_eq!(
        conflicting.commands[0].reason.as_deref(),
        Some("qualifying_run_failed")
    );

    // Failed receipt from another host reports receipt_host_mismatch, not source_sha mismatch.
    let cross_host_fail = evaluate(&CapabilityRequest {
        binary: BinaryIdentity {
            package_version: "0.3.2".into(),
            release: Some("v0.3.2".into()),
            runtime_source_sha: Some(SAMPLE_SHA.into()),
            manifest_sha256: Some(SAMPLE_MANIFEST_SHA.into()),
        },
        host: HostPlatform::new("linux", "x86_64"),
        commands: vec!["mcp".into()],
        receipts: vec![QualifyingReceipt {
            command_path: "mcp".into(),
            source_sha: SAMPLE_SHA.into(),
            manifest_sha256: Some(SAMPLE_MANIFEST_SHA.into()),
            host: HostPlatform::new("macos", "aarch64"),
            passed: false,
            evidence_ref: "docs/evidence/macos-fail/receipt.json".into(),
        }],
        query: None,
    })
    .unwrap();
    assert_eq!(
        cross_host_fail.commands[0].reason.as_deref(),
        Some("receipt_host_mismatch")
    );
}

#[test]
fn failed_receipt_and_unsafe_receipt_files_are_rejected_cleanly() {
    let failed = evaluate(&CapabilityRequest {
        binary: BinaryIdentity {
            package_version: "0.3.2".into(),
            release: Some("v0.3.2".into()),
            runtime_source_sha: Some(SAMPLE_SHA.into()),
            manifest_sha256: Some(SAMPLE_MANIFEST_SHA.into()),
        },
        host: HostPlatform::new("linux", "x86_64"),
        commands: vec!["mcp".into()],
        receipts: vec![QualifyingReceipt {
            command_path: "mcp".into(),
            source_sha: SAMPLE_SHA.into(),
            manifest_sha256: Some(SAMPLE_MANIFEST_SHA.into()),
            host: HostPlatform::new("linux", "x86_64"),
            passed: false,
            evidence_ref: "docs/evidence/failed/receipt.json".into(),
        }],
        query: None,
    })
    .unwrap();
    assert_eq!(
        failed.commands[0].qualification,
        QualificationStatus::Unqualified
    );
    assert_eq!(
        failed.commands[0].reason.as_deref(),
        Some("qualifying_run_failed")
    );

    let dir = tempfile::tempdir().unwrap();
    let bad_ref = dir.path().join("bad-ref.json");
    fs::write(
        &bad_ref,
        serde_json::json!({
            "schema": 1,
            "receipts": [{
                "command_path": "mcp",
                "source_sha": SAMPLE_SHA,
                "host": {"os": "linux", "arch": "x86_64"},
                "passed": true,
                "evidence_ref": "../escape/receipt.json"
            }]
        })
        .to_string(),
    )
    .unwrap();
    assert!(load_receipts_file(&bad_ref).is_err());

    let secret_ref = dir.path().join("secret-ref.json");
    fs::write(
        &secret_ref,
        serde_json::json!({
            "schema": 1,
            "receipts": [{
                "command_path": "mcp",
                "source_sha": SAMPLE_SHA,
                "host": {"os": "linux", "arch": "x86_64"},
                "passed": true,
                "evidence_ref": "docs/token=abc/receipt.json"
            }]
        })
        .to_string(),
    )
    .unwrap();
    assert!(load_receipts_file(&secret_ref).is_err());

    let valid_path = dir.path().join("valid.json");
    fs::write(
        &valid_path,
        serde_json::json!({
            "schema": 1,
            "receipts": [{
                "command_path": "mcp",
                "source_sha": SAMPLE_SHA,
                "manifest_sha256": SAMPLE_MANIFEST_SHA,
                "host": {"os": "linux", "arch": "x86_64"},
                "passed": true,
                "evidence_ref": "docs/evidence/public-runtime-0.3.1/receipt.json"
            }]
        })
        .to_string(),
    )
    .unwrap();
    let loaded = load_receipts_file(&valid_path).unwrap();
    assert_eq!(loaded.len(), 1);

    // A receipts file attempting to self-attest `release` or `manifest_sha256` is rejected.
    let spoof_path = dir.path().join("spoof.json");
    fs::write(
        &spoof_path,
        serde_json::json!({
            "schema": 1,
            "release": "v0.3.2",
            "manifest_sha256": SAMPLE_MANIFEST_SHA,
            "receipts": []
        })
        .to_string(),
    )
    .unwrap();
    assert!(load_receipts_file(&spoof_path).is_err());

    // Manifest binding requires matching stamped runtime_source_sha; unstamped builds are rejected.
    let manifest_path = dir.path().join("manifest.json");
    fs::write(
        &manifest_path,
        serde_json::json!({
            "version": "v0.3.2",
            "source_sha": SAMPLE_SHA
        })
        .to_string(),
    )
    .unwrap();
    let bound = load_manifest_file(&manifest_path, Some(SAMPLE_SHA)).unwrap();
    assert_eq!(bound.release.as_deref(), Some("v0.3.2"));
    assert_eq!(bound.manifest_sha256.len(), 64);
    assert!(load_manifest_file(&manifest_path, None).is_err());
    assert!(
        load_manifest_file(
            &manifest_path,
            Some("1111111111111111111111111111111111111111")
        )
        .is_err()
    );

    let home = tempfile::tempdir().unwrap();
    let cli_out = run_cli_clean(
        dir.path(),
        home.path(),
        &[
            "capabilities",
            "--json",
            "--receipts",
            valid_path.to_str().unwrap(),
        ],
    );
    assert!(
        cli_out.status.success(),
        "{}",
        String::from_utf8_lossy(&cli_out.stderr)
    );
    let cli_json: Value = serde_json::from_slice(&cli_out.stdout).unwrap();
    assert_eq!(cli_json["binary"]["release"], Value::Null);

    #[cfg(unix)]
    {
        use std::os::unix::fs::symlink;
        let sym_path = dir.path().join("link.json");
        symlink(&valid_path, &sym_path).unwrap();
        assert!(load_receipts_file(&sym_path).is_err());

        // Symlinked ancestor directory (such as macOS /var -> /private/var) still works for regular files.
        let real_sub = dir.path().join("real_sub");
        fs::create_dir(&real_sub).unwrap();
        let nested_receipts = real_sub.join("receipts.json");
        fs::copy(&valid_path, &nested_receipts).unwrap();
        let link_sub = dir.path().join("link_sub");
        symlink(&real_sub, &link_sub).unwrap();
        assert_eq!(
            load_receipts_file(&link_sub.join("receipts.json"))
                .unwrap()
                .len(),
            1
        );
    }
}
