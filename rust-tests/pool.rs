use ashnazg::pool::{PoolArgs, PoolCommand, PoolMode};
use clap::Parser;

#[derive(Debug, Parser)]
struct Cli {
    #[command(flatten)]
    pool: PoolArgs,
}

#[test]
fn status_is_read_only_and_does_not_require_binder_bootstrap() {
    let parsed =
        Cli::try_parse_from(["pool", "--state-dir", "/tmp/ashnazg-pool", "status"]).unwrap();
    assert!(matches!(parsed.pool.command, PoolCommand::Status));

    let parsed = Cli::try_parse_from([
        "pool",
        "--state-dir",
        "/tmp/ashnazg-pool",
        "--binder-bootstrap",
        "/bin/true",
        "status",
    ])
    .unwrap();
    assert!(matches!(parsed.pool.command, PoolCommand::Status));
}

#[test]
fn mutating_commands_carry_a_fenced_lease_and_mode() {
    let parsed = Cli::try_parse_from([
        "pool",
        "--state-dir",
        "/tmp/ashnazg-pool",
        "--binder-bootstrap",
        "/bin/true",
        "acquire",
        "--session-id",
        "0123456789abcdef0123456789abcdef",
        "--owner-id",
        "agent-a",
        "--generation",
        "7",
        "--proof-file",
        "/tmp/ashnazg-proof",
        "--mode",
        "clean",
    ])
    .unwrap();
    match parsed.pool.command {
        PoolCommand::Acquire(request) => {
            assert_eq!(request.lease.generation, 7);
            assert_eq!(request.mode, PoolMode::Clean);
        }
        _ => panic!("expected acquire command"),
    }
}

#[test]
fn lease_proof_alias_and_recovery_consent_are_parsed() {
    let parsed = Cli::try_parse_from([
        "pool",
        "--state-dir",
        "/tmp/ashnazg-pool",
        "--binder-bootstrap",
        "/bin/true",
        "recover",
        "--session-id",
        "0123456789abcdef0123456789abcdef",
        "--owner-id",
        "agent-a",
        "--generation",
        "7",
        "--lease-proof",
        "/tmp/ashnazg-proof",
        "--slot-id",
        "slot-00",
        "--consent",
        "operator_recovery",
    ])
    .unwrap();
    match parsed.pool.command {
        PoolCommand::Recover(request) => {
            assert_eq!(
                request.lease.proof_file.to_string_lossy(),
                "/tmp/ashnazg-proof"
            );
            assert_eq!(request.slot_id, "slot-00");
            assert_eq!(request.consent, "operator_recovery");
        }
        _ => panic!("expected recover command"),
    }
}

#[test]
fn maintenance_commands_are_typed_and_profile_is_pinned() {
    let common = [
        "pool",
        "--state-dir",
        "/tmp/ashnazg-pool",
        "--binder-bootstrap",
        "/bin/true",
        "template",
        "--session-id",
        "0123456789abcdef0123456789abcdef",
        "--owner-id",
        "agent-a",
        "--generation",
        "7",
        "--proof-file",
        "/tmp/ashnazg-proof",
        "--source-sha",
        "0123456789abcdef0123456789abcdef01234567",
        "--app-sha",
        "abcdefabcdefabcdefabcdefabcdefabcdefabcdefabcdefabcdefabcdefabcd",
    ];
    let parsed = Cli::try_parse_from(common).unwrap();
    assert!(matches!(parsed.pool.command, PoolCommand::Template(_)));

    let parsed = Cli::try_parse_from([
        "pool",
        "--state-dir",
        "/tmp/ashnazg-pool",
        "--binder-bootstrap",
        "/bin/true",
        "repair",
        "--session-id",
        "0123456789abcdef0123456789abcdef",
        "--owner-id",
        "agent-a",
        "--generation",
        "7",
        "--proof-file",
        "/tmp/ashnazg-proof",
        "--slot-id",
        "slot-00",
    ])
    .unwrap();
    assert!(matches!(parsed.pool.command, PoolCommand::Repair(_)));

    let parsed = Cli::try_parse_from([
        "pool",
        "--state-dir",
        "/tmp/ashnazg-pool",
        "--binder-bootstrap",
        "/bin/true",
        "shrink",
        "--session-id",
        "0123456789abcdef0123456789abcdef",
        "--owner-id",
        "agent-a",
        "--generation",
        "7",
        "--proof-file",
        "/tmp/ashnazg-proof",
        "--min-ready",
        "1",
    ])
    .unwrap();
    assert!(matches!(parsed.pool.command, PoolCommand::Shrink(_)));

    assert!(
        Cli::try_parse_from([
            "pool",
            "--state-dir",
            "/tmp/ashnazg-pool",
            "--profile",
            "default",
            "status",
        ])
        .is_err()
    );
}
