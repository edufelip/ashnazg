//! `ashnazg install` against a scripted adb: which commands run, how often, and
//! what is reported when one of them fails.
#![cfg(unix)]

use std::{fs, os::unix::fs::PermissionsExt, process::Command};

const LAUNCHED: [&str; 4] = [
    "install -r",
    "shell cmd package query-activities",
    "shell cmd package resolve-activity",
    "shell am start -W",
];

/// Runs one install and launch. `install` and `launch` are the shell commands
/// that the scripted adb runs for those two steps.
fn install(install: &str, launch: &str) -> (bool, String, Vec<String>) {
    let root = tempfile::tempdir().unwrap();
    let (adb, apk, log) = (
        root.path().join("adb"),
        root.path().join("app.apk"),
        root.path().join("log"),
    );
    fs::write(&apk, b"apk").unwrap();
    fs::write(
        &adb,
        format!(
            "#!/bin/sh\nshift 2\necho \"$*\" >> \"$ADB_LOG\"\ncase \"$*\" in\n\
             install*) {install} ;;\n\
             *-activit*) echo com.example.app/.MainActivity ;;\n\
             *'am start'*) {launch} ;;\nesac\n"
        ),
    )
    .unwrap();
    fs::set_permissions(&adb, fs::Permissions::from_mode(0o755)).unwrap();
    let output = Command::new(env!("CARGO_BIN_EXE_ashnazg"))
        .arg("install")
        .arg(&apk)
        .args(["--launch", "com.example.app"])
        .env("ANDROID_SERIAL", "emulator-5554")
        .env("ASHNAZG_ADB", &adb)
        .env("ADB_LOG", &log)
        .output()
        .unwrap();
    let calls = fs::read_to_string(&log)
        .unwrap()
        .lines()
        .map(str::to_owned)
        .collect();
    let text = [output.stdout, output.stderr].concat();
    (
        output.status.success(),
        String::from_utf8(text).unwrap(),
        calls,
    )
}

fn assert_calls(calls: &[String], expected: &[&str]) {
    assert_eq!(calls.len(), expected.len(), "{calls:?}");
    for (call, expected) in calls.iter().zip(expected) {
        assert!(call.starts_with(expected), "{calls:?}");
    }
}

#[test]
fn a_slow_install_finishes_before_the_launch_and_each_command_runs_once() {
    let (ok, text, calls) = install("sleep 1; echo installed >> \"$ADB_LOG\"", "echo Status: ok");
    assert!(ok, "{text}");
    assert!(text.contains("\"installed\":true"), "{text}");
    assert_eq!(calls[1], "installed");
    let commands: Vec<_> = calls.into_iter().filter(|c| c != "installed").collect();
    assert_calls(&commands, &LAUNCHED);
}

#[test]
fn a_failed_install_is_reported_once_and_never_launches() {
    for (script, expected) in [
        ("exit 1", "adb install exited with status exit status: 1"),
        // adb itself dying is a failure too.
        ("kill -9 $$", "adb install exited with status signal: 9"),
    ] {
        let (ok, text, calls) = install(script, "echo Status: ok");
        assert!(!ok);
        assert!(text.contains(expected), "{text}");
        assert_calls(&calls, &LAUNCHED[..1]);
    }
}

#[test]
fn a_failed_launch_is_reported_and_not_retried() {
    for (script, expected) in [
        (
            "echo \"adb: device 'emulator-5554' not found\" >&2; exit 1",
            "adb launch failed: adb: device 'emulator-5554' not found",
        ),
        (
            "echo 'Error: Activity not started'",
            "adb launch failed: Error: Activity not started",
        ),
    ] {
        let (ok, text, calls) = install("exit 0", script);
        assert!(!ok);
        assert!(text.contains(expected), "{text}");
        assert_calls(&calls, &LAUNCHED);
    }
}
