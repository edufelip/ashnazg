use std::fs;
use std::path::Path;

use ashnazg::action_scope::{ActionScope, Profile};
use ashnazg::session::{
    Backend, BoundEndpoint, CleanupTarget, ClientKind, DisposalEvidence, LeaseAuthority,
    LeaseError, LeaseState, Operation, SessionMode, SessionRequest,
};

/// macOS places its temporary directory behind the `/var` symlink, and the
/// authority rejects aliased paths.
fn tempdir() -> tempfile::TempDir {
    let parent = fs::canonicalize(std::env::temp_dir()).unwrap();
    tempfile::tempdir_in(parent).unwrap()
}

fn request(root: &Path, owner_id: &str) -> SessionRequest {
    SessionRequest {
        worktree: root.join("worktree"),
        owner_id: owner_id.to_owned(),
        backend: Backend::Redroid,
        mode: SessionMode::Fresh,
        client_kind: ClientKind::Test,
        ttl_seconds: 300,
    }
}

fn scoped_request(root: &Path, owner_id: &str) -> SessionRequest {
    SessionRequest {
        backend: Backend::Adb,
        ..request(root, owner_id)
    }
}

fn read_only_scope() -> ActionScope {
    ActionScope::new(
        Profile::ReadOnly,
        vec!["com.example.fixture".to_owned()],
        vec![],
    )
    .unwrap()
}

fn authority() -> (tempfile::TempDir, LeaseAuthority) {
    let root = tempdir();
    fs::create_dir(root.path().join("worktree")).unwrap();
    let authority = LeaseAuthority::for_test(root.path().join("state"));
    (root, authority)
}

fn stale_error(error: &anyhow::Error) -> bool {
    matches!(
        error.downcast_ref::<LeaseError>(),
        Some(LeaseError::StaleGeneration)
    )
}

#[test]
fn two_agents_can_share_a_worktree_but_one_pair_cannot() {
    let (root, authority) = authority();
    let first = authority.acquire(request(root.path(), "agent-a")).unwrap();
    let second = authority.acquire(request(root.path(), "agent-b")).unwrap();
    assert_ne!(first.fence.session_id, second.fence.session_id);
    let error = authority
        .acquire(request(root.path(), "agent-a"))
        .unwrap_err();
    assert!(matches!(
        error.downcast_ref::<LeaseError>(),
        Some(LeaseError::OwnerAlreadyActive)
    ));
}

#[test]
fn session_has_private_roots_and_safe_handle_contains_no_proof() {
    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    for child in [
        "credentials",
        "metro",
        "mock",
        "reverse",
        "evidence",
        "root",
    ] {
        assert!(lease.root.join(child).is_dir(), "missing {child}");
    }
    let encoded = serde_json::to_string(&lease).unwrap();
    assert!(!encoded.contains("proof"));
    assert!(!encoded.contains("token"));
    assert!(!lease.root.join("proof").exists());
    assert!(lease.root.join("lease.json").is_file());
    assert!(lease.root.join("lease.lock").is_file());
    assert!(lease.root.join("operations.lock").is_file());
}

#[test]
fn scoped_lease_persists_policy_and_uses_a_separate_record_schema() {
    let (root, authority) = authority();
    let lease = authority
        .acquire_scoped(scoped_request(root.path(), "agent-a"), read_only_scope())
        .unwrap();
    assert_eq!(lease.action_scope, Some(read_only_scope()));
    let encoded = serde_json::to_string(&lease).unwrap();
    assert!(encoded.contains("action_scope"));
    assert!(!encoded.contains("proof"));
    let record: serde_json::Value =
        serde_json::from_slice(&fs::read(lease.root.join("lease.json")).unwrap()).unwrap();
    assert_eq!(record["schema"], 2);
    assert_eq!(record["action_scope"]["profile"], "read_only");

    let renewed = authority.renew(&lease.fence, 300).unwrap();
    assert_eq!(renewed.action_scope, lease.action_scope);
}

#[test]
fn scoped_assertions_and_corrupt_records_cannot_bypass_dispatch() {
    let (root, authority) = authority();
    let lease = authority
        .acquire_scoped(scoped_request(root.path(), "agent-a"), read_only_scope())
        .unwrap();
    for action in [
        Operation::Install,
        Operation::Launch,
        Operation::Tree,
        Operation::Screenshot,
        Operation::Input,
    ] {
        assert!(authority.assert_current(&lease.fence, action).is_err());
    }
    let path = lease.root.join("lease.json");
    let record: serde_json::Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    for (schema, scope) in [
        (1, record["action_scope"].clone()),
        (2, serde_json::Value::Null),
        (
            2,
            serde_json::json!({"profile":"read_only","packages":["com.example.app"],"operations":["tap"]}),
        ),
    ] {
        let mut broken = record.clone();
        broken["schema"] = schema.into();
        broken["action_scope"] = scope;
        fs::write(&path, serde_json::to_vec(&broken).unwrap()).unwrap();
        assert!(
            authority
                .assert_current(&lease.fence, Operation::Start)
                .is_err()
        );
    }
}

#[test]
fn scoped_lease_rejects_non_adb_and_nonfresh_fixture_requests() {
    let (root, authority) = authority();
    let mut request = scoped_request(root.path(), "agent-a");
    request.backend = Backend::Redroid;
    assert!(
        authority
            .acquire_scoped(request, read_only_scope())
            .is_err()
    );

    let mut request = scoped_request(root.path(), "agent-b");
    request.mode = SessionMode::Retained;
    let fixture = ActionScope::new(
        Profile::Fixture,
        vec!["com.example.fixture".to_owned()],
        vec![],
    )
    .unwrap();
    assert!(authority.acquire_scoped(request, fixture).is_err());
}

#[test]
fn scoped_bundle_pin_rejects_a_package_outside_the_policy() {
    let (root, authority) = authority();
    let lease = authority
        .acquire_scoped(scoped_request(root.path(), "agent-a"), read_only_scope())
        .unwrap();
    let error = authority
        .bind_bundle_identity(&lease.fence, "com.example.other", &"a".repeat(64))
        .unwrap_err();
    assert!(error.to_string().contains("outside the action scope"));
    assert!(lease.action_scope.is_some());
}

#[test]
fn published_endpoints_replace_requested_auto_ports() {
    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    let published = authority
        .publish_endpoints(
            &lease.fence,
            vec![BoundEndpoint {
                name: "viewer".into(),
                address: "127.0.0.1:43127".into(),
            }],
        )
        .unwrap();
    assert_eq!(published.endpoints[0].address, "127.0.0.1:43127");
}

#[test]
fn public_labels_without_private_proof_cannot_authorize_an_operation() {
    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    let error = authority
        .authenticate(
            &lease.fence.session_id,
            lease.fence.generation,
            &lease.fence.owner_id,
            &[0; 32],
        )
        .unwrap_err();
    assert!(matches!(
        error.downcast_ref::<LeaseError>(),
        Some(LeaseError::InvalidProof)
    ));
}

#[test]
fn draining_rejects_new_operations_but_allows_an_admitted_guard_to_finish() {
    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    let operation = authority
        .begin_operation(&lease.fence, Operation::Input)
        .unwrap();
    drop(operation);
    authority.drain(&lease.fence).unwrap();
    let error = authority
        .begin_operation(&lease.fence, Operation::Input)
        .unwrap_err();
    assert!(matches!(
        error.downcast_ref::<LeaseError>(),
        Some(LeaseError::Draining)
    ));
}

#[test]
fn drain_waits_for_old_kernel_permit_without_holding_registry_lock() {
    use std::sync::mpsc;
    use std::thread;
    use std::time::Duration;

    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    let guard = authority
        .begin_operation(&lease.fence, Operation::Input)
        .unwrap();
    let drainer_authority = authority.clone();
    let drainer_fence = lease.fence.clone();
    let (started_tx, started_rx) = mpsc::channel();
    let (drain_tx, drain_rx) = mpsc::channel();
    let drainer = thread::spawn(move || {
        started_tx.send(()).unwrap();
        drain_tx
            .send(drainer_authority.drain(&drainer_fence))
            .unwrap();
    });
    started_rx.recv_timeout(Duration::from_secs(1)).unwrap();
    thread::sleep(Duration::from_millis(50));

    let status_authority = authority.clone();
    let status_session = lease.fence.session_id.clone();
    let (status_tx, status_rx) = mpsc::channel();
    thread::spawn(move || {
        status_tx
            .send(status_authority.status(&status_session).is_ok())
            .unwrap();
    });
    assert!(
        status_rx.recv_timeout(Duration::from_secs(1)).unwrap(),
        "status must not wait behind a drainer's kernel permit"
    );
    assert_eq!(
        authority.status(&lease.fence.session_id).unwrap().state,
        LeaseState::Draining
    );
    assert!(
        drain_rx.recv_timeout(Duration::from_millis(100)).is_err(),
        "drain must wait for the admitted operation permit"
    );

    drop(guard);
    assert!(
        drain_rx
            .recv_timeout(Duration::from_secs(1))
            .unwrap()
            .is_ok()
    );
    drainer.join().unwrap();
}

#[test]
fn targeted_cleanup_removes_owned_credential_but_preserves_foreign_sentinel() {
    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    let credential = lease.root.join("credentials/agent.json");
    fs::write(&credential, b"owned credential").unwrap();
    let sentinel = lease.root.join("credentials/sentinel");
    fs::write(&sentinel, b"foreign sentinel").unwrap();
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&credential, fs::Permissions::from_mode(0o600)).unwrap();
        fs::set_permissions(&sentinel, fs::Permissions::from_mode(0o600)).unwrap();
    }
    let mut child = std::process::Command::new("sleep")
        .arg("30")
        .spawn()
        .unwrap();

    authority
        .cleanup_target(&lease.fence, CleanupTarget::Credentials)
        .unwrap();
    assert!(!credential.exists());
    assert_eq!(fs::read(&sentinel).unwrap(), b"foreign sentinel");
    assert!(child.try_wait().unwrap().is_none());
    child.kill().unwrap();
    child.wait().unwrap();
}

#[cfg(unix)]
#[test]
fn cleanup_preserves_a_replaced_credential_and_rejects_symlink() {
    use std::os::unix::fs::symlink;

    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    let credential = lease.root.join("credentials/agent.json");
    let external = root.path().join("foreign-credential");
    fs::write(&external, b"foreign").unwrap();
    symlink(&external, &credential).unwrap();

    let error = authority
        .cleanup_target(&lease.fence, CleanupTarget::Credentials)
        .unwrap_err();
    assert!(!error.to_string().is_empty());
    assert!(credential.symlink_metadata().is_ok());
    assert_eq!(fs::read(&external).unwrap(), b"foreign");
}

#[cfg(unix)]
#[test]
fn cleanup_removes_nested_app_data_without_touching_sibling_sentinel() {
    use std::os::unix::fs::PermissionsExt;

    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    let app_data = lease.root.join("root/app-data");
    fs::create_dir(&app_data).unwrap();
    fs::set_permissions(&app_data, fs::Permissions::from_mode(0o700)).unwrap();
    let nested = app_data.join("nested");
    fs::create_dir(&nested).unwrap();
    fs::set_permissions(&nested, fs::Permissions::from_mode(0o700)).unwrap();
    let file = nested.join("state");
    fs::write(&file, b"owned").unwrap();
    fs::set_permissions(&file, fs::Permissions::from_mode(0o600)).unwrap();
    let sentinel = lease.root.join("root/sentinel");
    fs::write(&sentinel, b"keep").unwrap();
    fs::set_permissions(&sentinel, fs::Permissions::from_mode(0o600)).unwrap();

    authority
        .cleanup_target(&lease.fence, CleanupTarget::AppData)
        .unwrap();
    assert!(!app_data.exists());
    assert_eq!(fs::read(&sentinel).unwrap(), b"keep");
}

#[test]
fn stale_owner_or_generation_cannot_renew_or_drain() {
    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    let mut stale = lease.fence.clone();
    stale.generation += 1;
    for result in [
        authority.renew(&stale, 300).map(|_| ()),
        authority.drain(&stale).map(|_| ()),
    ] {
        let error = result.unwrap_err();
        assert!(matches!(
            error.downcast_ref::<LeaseError>(),
            Some(LeaseError::StaleGeneration)
        ));
    }
}

#[test]
fn delayed_operation_guard_is_revoked_after_recovery() {
    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    let operation = authority
        .begin_operation(&lease.fence, Operation::Input)
        .unwrap();
    authority.expire_for_test(&lease.fence).unwrap();
    authority.mark_owner_dead_for_test(&lease.fence).unwrap();
    let replacement = authority
        .recover_abandoned(&lease.fence.session_id, "agent-b")
        .unwrap();

    assert!(replacement.fence.generation > lease.fence.generation);
    let error = operation.check().unwrap_err();
    assert!(stale_error(&error));
    let error = authority
        .assert_current(&lease.fence, Operation::Input)
        .unwrap_err();
    assert!(stale_error(&error));
}

#[test]
fn endpoint_publication_rejects_non_loopback_duplicate_and_privileged_ports() {
    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    for endpoints in [
        vec![BoundEndpoint {
            name: "viewer".into(),
            address: "0.0.0.0:43127".into(),
        }],
        vec![BoundEndpoint {
            name: "viewer".into(),
            address: "127.0.0.1:80".into(),
        }],
        vec![
            BoundEndpoint {
                name: "viewer".into(),
                address: "127.0.0.1:43127".into(),
            },
            BoundEndpoint {
                name: "viewer".into(),
                address: "127.0.0.1:43128".into(),
            },
        ],
    ] {
        assert!(
            authority
                .publish_endpoints(&lease.fence, endpoints)
                .is_err()
        );
    }
}

#[test]
fn worktree_symlink_alias_is_rejected() {
    let root = tempdir();
    fs::create_dir(root.path().join("real")).unwrap();
    #[cfg(unix)]
    std::os::unix::fs::symlink(root.path().join("real"), root.path().join("alias")).unwrap();
    #[cfg(not(unix))]
    return;
    let authority = LeaseAuthority::for_test(root.path().join("state"));
    let error = authority
        .acquire(SessionRequest {
            worktree: root.path().join("alias"),
            owner_id: "agent-a".into(),
            backend: Backend::Redroid,
            mode: SessionMode::Fresh,
            client_kind: ClientKind::Test,
            ttl_seconds: 300,
        })
        .unwrap_err();
    assert!(error.to_string().contains("symlink") || error.to_string().contains("canonical"));
}

#[test]
fn release_requires_an_actual_drain_and_verified_backend_disposal() {
    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    assert!(authority.release(&lease.fence).is_err());
    authority.mark_attached(&lease.fence).unwrap();
    assert!(authority.confirm_drained(&lease.fence).is_err());
    authority.drain(&lease.fence).unwrap();
    assert!(authority.release(&lease.fence).is_err());
    authority.confirm_drained(&lease.fence).unwrap();
    authority.release(&lease.fence).unwrap();
    assert!(
        authority
            .assert_current(&lease.fence, Operation::Input)
            .is_err()
    );
}

#[test]
fn simultaneous_endpoint_allocation_is_disjoint_until_drain() {
    use std::net::{TcpListener, TcpStream};
    let (root, authority) = authority();
    let held: Vec<_> = (0..4)
        .map(|i| {
            let lease = authority
                .acquire(request(root.path(), &format!("agent-{i}")))
                .unwrap();
            let endpoints = authority
                .reserve_endpoints(&lease.fence, &["metro", "mock"])
                .unwrap();
            (lease, endpoints)
        })
        .collect();
    let mut addresses = std::collections::HashSet::new();
    for (lease, endpoints) in &held {
        let snapshot = authority.status(&lease.fence.session_id).unwrap();
        assert_eq!(snapshot.endpoints.len(), 2);
        for item in &snapshot.endpoints {
            assert!(addresses.insert(item.address.clone()));
            assert!(TcpListener::bind(&item.address).is_err());
            let peer = TcpStream::connect(&item.address).unwrap();
            endpoints.get(&item.name).unwrap().accept().unwrap();
            drop(peer);
        }
    }
}

#[test]
fn four_owners_hold_distinct_ports_and_targeted_drain_keeps_siblings_live() {
    use std::collections::HashSet;
    use std::io::{Read, Write};
    use std::net::TcpStream;
    use std::time::Duration;
    let (root, authority) = authority();
    let start = std::sync::Barrier::new(4);
    let mut sessions = std::thread::scope(|scope| {
        let mut handles = Vec::new();
        for n in 0..4 {
            let authority = authority.clone();
            let path = root.path();
            let start = &start;
            handles.push(scope.spawn(move || {
                start.wait();
                let session = authority
                    .acquire(request(path, &format!("agent-{n}")))
                    .unwrap();
                let listeners = authority
                    .reserve_endpoints(&session.fence, &["viewer", "metro", "mock"])
                    .unwrap();
                (session, listeners)
            }));
        }
        handles
            .into_iter()
            .map(|thread| thread.join().unwrap())
            .collect::<Vec<_>>()
    });
    let mut ports = HashSet::new();
    for (lease, sockets) in &sessions {
        let handle = authority
            .assert_current(&lease.fence, Operation::Assert)
            .unwrap();
        assert_eq!(handle.endpoints.len(), 3);
        for endpoint in &handle.endpoints {
            let addr = sockets[&endpoint.name].local_addr().unwrap();
            assert_eq!(addr.to_string(), endpoint.address);
            assert!(addr.ip().is_loopback() && ports.insert(addr.port()));
        }
    }
    assert_eq!(ports.len(), 12);
    let (stopped, sockets) = sessions.remove(0);
    authority.drain(&stopped.fence).unwrap();
    drop(sockets);
    authority.confirm_drained(&stopped.fence).unwrap();
    authority.release(&stopped.fence).unwrap();
    assert!(
        authority
            .begin_operation(&stopped.fence, Operation::Input)
            .is_err()
    );
    for (index, (live, sockets)) in sessions.into_iter().enumerate() {
        let renewed = authority.renew(&live.fence, 300).unwrap();
        assert_eq!(renewed.endpoints.len(), 3);
        for listener in sockets.values() {
            let addr = listener.local_addr().unwrap();
            let mut peer = TcpStream::connect_timeout(&addr, Duration::from_secs(2)).unwrap();
            peer.write_all(&[index as u8]).unwrap();
            let (mut connection, _) = listener.accept().unwrap();
            connection
                .set_read_timeout(Some(Duration::from_secs(2)))
                .unwrap();
            let mut marker = [0; 1];
            connection.read_exact(&mut marker).unwrap();
            assert_eq!(marker[0] as usize, index);
        }
        authority.drain(&live.fence).unwrap();
        drop(sockets);
        authority.confirm_drained(&live.fence).unwrap();
        authority.release(&live.fence).unwrap();
    }
}

#[test]
fn same_worktree_sessions_get_isolated_development_roots_and_bundle_epochs() {
    let (root, authority) = authority();
    let first = authority.acquire(request(root.path(), "branch-a")).unwrap();
    let second = authority.acquire(request(root.path(), "branch-b")).unwrap();

    let first_roots = authority.session_data_roots(&first.fence).unwrap();
    let second_roots = authority.session_data_roots(&second.fence).unwrap();
    assert_ne!(first_roots.app, second_roots.app);
    assert_ne!(first_roots.metro, second_roots.metro);
    assert_ne!(first_roots.mock, second_roots.mock);
    assert_ne!(first_roots.reverse, second_roots.reverse);
    assert_ne!(first_roots.evidence, second_roots.evidence);

    fs::write(first_roots.metro.join("branch.marker"), b"branch-a").unwrap();
    fs::write(second_roots.metro.join("branch.marker"), b"branch-b").unwrap();
    fs::write(first_roots.mock.join("epoch.marker"), b"mock-a").unwrap();
    fs::write(second_roots.mock.join("epoch.marker"), b"mock-b").unwrap();
    fs::write(first_roots.reverse.join("mappings.json"), b"[]").unwrap();
    fs::write(second_roots.reverse.join("mappings.json"), b"[]").unwrap();

    authority
        .bind_bundle_identity(&first.fence, "com.example.branch_a.dev", &"a".repeat(64))
        .unwrap();
    authority
        .bind_bundle_identity(&second.fence, "com.example.branch_b.dev", &"b".repeat(64))
        .unwrap();
    authority
        .assert_bundle_identity(
            &first.fence,
            "com.example.branch_a.dev",
            "com.example.branch_a.dev",
        )
        .unwrap();
    let mismatch = authority
        .assert_bundle_identity(
            &first.fence,
            "com.example.branch_a.dev",
            "com.example.branch_b.dev",
        )
        .unwrap_err();
    assert!(mismatch.to_string().contains("bundle identity"));

    assert_eq!(
        fs::read(first_roots.metro.join("branch.marker")).unwrap(),
        b"branch-a"
    );
    assert_eq!(
        fs::read(second_roots.metro.join("branch.marker")).unwrap(),
        b"branch-b"
    );
    assert_eq!(
        fs::read(first_roots.mock.join("epoch.marker")).unwrap(),
        b"mock-a"
    );
    assert_eq!(
        fs::read(second_roots.mock.join("epoch.marker")).unwrap(),
        b"mock-b"
    );
    let lease_json = fs::read_to_string(first.root.join("lease.json")).unwrap();
    assert!(lease_json.contains("com.example.branch_a.dev"));
    assert!(!lease_json.contains("token") && !lease_json.contains("credential"));
}

#[test]
fn replaced_bundle_marker_fails_closed_without_changing_the_lease_identity() {
    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "branch-a")).unwrap();
    authority
        .bind_bundle_identity(&lease.fence, "com.example.branch_a.dev", &"a".repeat(64))
        .unwrap();
    let marker = lease.root.join("app/identity.json");
    fs::write(
        &marker,
        format!(
            "{{\"bundle_id\":\"com.example.foreign.dev\",\"digest\":\"{}\"}}",
            "f".repeat(64)
        ),
    )
    .unwrap();
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&marker, fs::Permissions::from_mode(0o600)).unwrap();
    }
    let error = authority
        .assert_bundle_identity(
            &lease.fence,
            "com.example.branch_a.dev",
            "com.example.branch_a.dev",
        )
        .unwrap_err();
    assert!(error.to_string().contains("bundle identity"));
    let record = fs::read_to_string(lease.root.join("lease.json")).unwrap();
    assert!(record.contains("com.example.branch_a.dev"));
    assert!(!record.contains("com.example.foreign.dev"));
}

#[test]
fn reset_credentials_is_pinned_and_preserves_a_foreign_sentinel() {
    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    let credential = lease.root.join("credentials/agent.json");
    let sentinel = lease.root.join("credentials/sentinel");
    fs::write(&credential, b"synthetic-owned-credential").unwrap();
    fs::write(&sentinel, b"foreign-sentinel").unwrap();
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&credential, fs::Permissions::from_mode(0o600)).unwrap();
        fs::set_permissions(&sentinel, fs::Permissions::from_mode(0o600)).unwrap();
    }

    let after = authority.reset_credentials(&lease.fence).unwrap();
    assert_eq!(after.state, LeaseState::Active);
    assert!(!credential.exists());
    assert_eq!(fs::read(&sentinel).unwrap(), b"foreign-sentinel");
    authority
        .assert_current(&lease.fence, Operation::Input)
        .unwrap();
}

#[cfg(unix)]
#[test]
fn stale_delayed_action_cannot_write_to_a_reused_loopback_endpoint() {
    use std::io::Write;
    use std::net::{TcpListener, TcpStream};
    use std::process::Command;
    use std::sync::mpsc;
    use std::time::Duration;

    let (root, authority) = authority();
    let mut owner = Command::new("sleep").arg("30").spawn().unwrap();
    let old = authority
        .acquire_for_pid(request(root.path(), "old-owner"), owner.id())
        .unwrap();
    let mut listeners = authority.reserve_endpoints(&old.fence, &["agent"]).unwrap();
    let old_listener = listeners.remove("agent").unwrap();
    let endpoint = old_listener.local_addr().unwrap();

    let delayed_authority = authority.clone();
    let delayed_fence = old.fence.clone();
    let (ready_tx, ready_rx) = mpsc::channel();
    let (release_tx, release_rx) = mpsc::channel();
    let (result_tx, result_rx) = mpsc::channel();
    let delayed = std::thread::spawn(move || {
        let pre = delayed_authority
            .assert_current(&delayed_fence, Operation::Input)
            .is_ok();
        ready_tx.send(pre).unwrap();
        release_rx.recv_timeout(Duration::from_secs(2)).unwrap();
        let post = delayed_authority.assert_current(&delayed_fence, Operation::Input);
        if let Err(error) = post {
            result_tx.send(stale_error(&error)).unwrap();
        } else {
            // This branch is the side effect under test. It must not execute
            // once the old generation has been replaced.
            let mut stream = TcpStream::connect(endpoint).unwrap();
            stream.write_all(b"late-frame").unwrap();
            result_tx.send(false).unwrap();
        }
    });
    assert!(ready_rx.recv_timeout(Duration::from_secs(1)).unwrap());

    owner.kill().unwrap();
    owner.wait().unwrap();
    authority.drain(&old.fence).unwrap();
    drop(old_listener);
    authority.confirm_drained(&old.fence).unwrap();
    authority.expire_for_test(&old.fence).unwrap();
    let replacement = authority
        .recover_abandoned(&old.fence.session_id, "new-owner")
        .unwrap();
    assert!(replacement.fence.generation > old.fence.generation);

    let replacement_listener = TcpListener::bind(endpoint).unwrap();
    authority
        .publish_endpoints(
            &replacement.fence,
            vec![BoundEndpoint {
                name: "agent".into(),
                address: endpoint.to_string(),
            }],
        )
        .unwrap();
    release_tx.send(()).unwrap();
    assert!(result_rx.recv_timeout(Duration::from_secs(1)).unwrap());
    replacement_listener
        .set_nonblocking(true)
        .expect("set nonblocking");
    match replacement_listener.accept() {
        Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {}
        Ok(_) => panic!("stale delayed action emitted a late frame"),
        Err(error) => panic!("unexpected listener error: {error}"),
    }
    delayed.join().unwrap();

    authority.drain(&replacement.fence).unwrap();
    drop(replacement_listener);
    authority.confirm_drained(&replacement.fence).unwrap();
    authority.release(&replacement.fence).unwrap();
    assert!(
        authority
            .publish_endpoints(
                &old.fence,
                vec![BoundEndpoint {
                    name: "agent".into(),
                    address: endpoint.to_string(),
                }],
            )
            .unwrap_err()
            .to_string()
            .contains("stale_generation")
    );
}

#[cfg(unix)]
#[test]
fn dead_owner_recovery_does_not_touch_a_reused_pid_sentinel_or_foreign_marker() {
    use std::process::Command;

    let (root, authority) = authority();
    let mut owner = Command::new("sleep").arg("30").spawn().unwrap();
    let old = authority
        .acquire_for_pid(request(root.path(), "old-owner"), owner.id())
        .unwrap();
    let foreign_marker = root.path().join("foreign-sentinel");
    fs::write(&foreign_marker, b"must-survive").unwrap();
    let mut sentinel = Command::new("sleep").arg("30").spawn().unwrap();
    owner.kill().unwrap();
    owner.wait().unwrap();

    authority.expire_for_test(&old.fence).unwrap();
    authority.mark_owner_dead_for_test(&old.fence).unwrap();
    let replacement = authority
        .recover_abandoned(&old.fence.session_id, "new-owner")
        .unwrap();
    assert_eq!(replacement.fence.owner_id, "new-owner");
    assert!(replacement.fence.generation > old.fence.generation);
    assert_eq!(fs::read(&foreign_marker).unwrap(), b"must-survive");
    assert!(sentinel.try_wait().unwrap().is_none());

    let old_credential = old.root.join("credentials/agent.json");
    fs::write(&old_credential, b"old-generation-marker").unwrap();
    let error = authority
        .cleanup_target(&old.fence, CleanupTarget::Credentials)
        .unwrap_err();
    assert!(stale_error(&error));
    assert_eq!(fs::read(&old_credential).unwrap(), b"old-generation-marker");

    sentinel.kill().unwrap();
    sentinel.wait().unwrap();
    authority.drain(&replacement.fence).unwrap();
    authority.confirm_drained(&replacement.fence).unwrap();
    authority.release(&replacement.fence).unwrap();
}

#[cfg(unix)]
#[test]
fn state_root_parent_symlink_is_rejected_without_creating_outside_state() {
    use std::os::unix::fs::symlink;

    let root = tempdir();
    fs::create_dir(root.path().join("worktree")).unwrap();
    let real = root.path().join("real-state");
    fs::create_dir(&real).unwrap();
    let alias = root.path().join("state-alias");
    symlink(&real, &alias).unwrap();
    let authority = LeaseAuthority::for_test(alias.join("nested"));
    let error = authority
        .acquire(request(root.path(), "agent-a"))
        .unwrap_err();
    assert!(error.to_string().contains("symlink"));
    assert!(!real.join("nested").exists());
}

#[cfg(unix)]
#[test]
fn dead_holder_reconciliation_requires_complete_independent_disposal_evidence() {
    use std::process::Command;

    let (root, authority) = authority();
    let mut owner = Command::new("sleep").arg("30").spawn().unwrap();
    let lease = authority
        .acquire_for_pid(request(root.path(), "dead-owner"), owner.id())
        .unwrap();
    authority.mark_attached(&lease.fence).unwrap();
    let (owner_pid, owner_start_time) = authority.owner_binding(&lease.fence).unwrap();
    owner.kill().unwrap();
    owner.wait().unwrap();

    let evidence = DisposalEvidence {
        schema: 1,
        reservation_id: "reservation-dead".into(),
        session_id: lease.fence.session_id.clone(),
        generation: lease.fence.generation,
        owner_id: lease.fence.owner_id.clone(),
        owner_pid,
        owner_start_time,
        verified_by: "independent-reconciler".into(),
        backend_disposed: true,
        endpoints_closed: true,
        credentials_reset: true,
        process_group_empty: true,
    };
    let released = authority.reconcile_abandoned(&evidence).unwrap();
    assert_eq!(released.state, LeaseState::Released);
    assert!(released.endpoints.is_empty());
    // A supervisor may crash after authority reconciliation but before its
    // admission-ledger transaction. The exact evidence is idempotent and can
    // safely finish that targeted ledger cleanup on retry.
    let retried = authority.reconcile_abandoned(&evidence).unwrap();
    assert_eq!(retried.state, LeaseState::Released);
    assert_eq!(
        authority.status(&lease.fence.session_id).unwrap().state,
        LeaseState::Released
    );
}

#[cfg(unix)]
#[test]
fn live_holder_reconciliation_is_refused_without_mutating_the_lease() {
    use std::process::Command;

    let (root, authority) = authority();
    let mut owner = Command::new("sleep").arg("30").spawn().unwrap();
    let lease = authority
        .acquire_for_pid(request(root.path(), "live-owner"), owner.id())
        .unwrap();
    let (owner_pid, owner_start_time) = authority.owner_binding(&lease.fence).unwrap();
    let evidence = DisposalEvidence {
        schema: 1,
        reservation_id: "reservation-live".into(),
        session_id: lease.fence.session_id.clone(),
        generation: lease.fence.generation,
        owner_id: lease.fence.owner_id.clone(),
        owner_pid,
        owner_start_time,
        verified_by: "independent-reconciler".into(),
        backend_disposed: true,
        endpoints_closed: true,
        credentials_reset: true,
        process_group_empty: true,
    };
    let error = authority.reconcile_abandoned(&evidence).unwrap_err();
    assert!(error.to_string().contains("live, reused, or unavailable"));
    assert_eq!(
        authority.status(&lease.fence.session_id).unwrap().state,
        LeaseState::Active
    );
    owner.kill().unwrap();
    owner.wait().unwrap();
    authority.drain(&lease.fence).unwrap();
    authority.confirm_drained(&lease.fence).unwrap();
    authority.release(&lease.fence).unwrap();
}

fn lease_error_is(error: &anyhow::Error, expected: &str) -> bool {
    error
        .downcast_ref::<LeaseError>()
        .is_some_and(|error| error.to_string() == expected)
}

#[test]
fn an_expired_holder_can_still_tear_down_and_free_its_endpoint() {
    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    let endpoint = || {
        vec![BoundEndpoint {
            name: "adb".into(),
            address: "127.0.0.1:43127".into(),
        }]
    };
    authority
        .publish_endpoints(&lease.fence, endpoint())
        .unwrap();
    authority.expire_for_test(&lease.fence).unwrap();

    for refused in [
        authority.renew(&lease.fence, 300).unwrap_err(),
        authority
            .begin_operation(&lease.fence, Operation::Input)
            .unwrap_err(),
    ] {
        assert!(lease_error_is(&refused, "expired"), "{refused}");
    }
    let teardown = authority.begin_teardown(&lease.fence).unwrap();
    teardown.check().unwrap();
    drop(teardown);
    // Draining twice must not lock the holder out of the release.
    authority.drain(&lease.fence).unwrap();
    authority.drain(&lease.fence).unwrap();
    authority
        .begin_teardown(&lease.fence)
        .unwrap()
        .check()
        .unwrap();
    assert!(lease_error_is(
        &authority.release(&lease.fence).unwrap_err(),
        "backend_not_drained"
    ));
    authority.confirm_drained(&lease.fence).unwrap();
    authority.release(&lease.fence).unwrap();

    let next = authority.acquire(request(root.path(), "agent-b")).unwrap();
    authority
        .publish_endpoints(&next.fence, endpoint())
        .unwrap();
}

#[test]
fn a_recovered_lease_rejects_teardown_by_its_previous_holder() {
    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    authority.expire_for_test(&lease.fence).unwrap();
    authority.mark_owner_dead_for_test(&lease.fence).unwrap();
    authority
        .recover_abandoned(&lease.fence.session_id, "agent-b")
        .unwrap();
    assert!(stale_error(&authority.drain(&lease.fence).unwrap_err()));
    assert!(stale_error(
        &authority.begin_teardown(&lease.fence).unwrap_err()
    ));
}

#[test]
fn cleanup_that_waited_through_a_recovery_leaves_the_new_generation_alone() {
    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    let data = lease.root.join("root/app-data");
    fs::create_dir_all(&data).unwrap();
    let admitted = authority
        .begin_operation(&lease.fence, Operation::Input)
        .unwrap();
    authority.expire_for_test(&lease.fence).unwrap();
    authority.mark_owner_dead_for_test(&lease.fence).unwrap();

    let (cleaner, fence) = (authority.clone(), lease.fence.clone());
    let cleanup =
        std::thread::spawn(move || cleaner.cleanup_target(&fence, CleanupTarget::AppData));
    // Draining is written just before the cleanup starts waiting for `admitted`.
    while authority.list().unwrap()[0].state != ashnazg::session::LeaseState::Draining {
        std::thread::yield_now();
    }
    authority
        .recover_abandoned(&lease.fence.session_id, "agent-b")
        .unwrap();
    drop(admitted);
    assert!(stale_error(&cleanup.join().unwrap().unwrap_err()));
    assert!(data.is_dir());
}

#[test]
fn a_detached_lease_frees_its_endpoint_and_can_be_released_or_reused() {
    let (root, authority) = authority();
    let endpoint = || {
        vec![BoundEndpoint {
            name: "adb".into(),
            address: "127.0.0.1:43127".into(),
        }]
    };
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    authority.mark_attached(&lease.fence).unwrap();
    authority
        .publish_endpoints(&lease.fence, endpoint())
        .unwrap();
    let published = |authority: &LeaseAuthority| {
        !authority
            .assert_teardown(&lease.fence)
            .unwrap()
            .endpoints
            .is_empty()
    };
    let adb = Some("127.0.0.1:43127");
    // Another resource was freed: this lease still has its own endpoint.
    let other = Some("127.0.0.1:43128");
    assert!(
        !authority
            .mark_detached(&lease.fence, other, || Ok(vec![]))
            .unwrap()
    );
    assert!(published(&authority));
    // The lease took the freed resource again before this ran.
    let retaken = || Ok(vec!["127.0.0.1:43127".to_owned()]);
    assert!(!authority.mark_detached(&lease.fence, adb, retaken).unwrap());
    assert!(published(&authority));
    // Its endpoint is freed for others even while it holds something else.
    let elsewhere = || Ok(vec!["127.0.0.1:43129".to_owned()]);
    assert!(
        !authority
            .mark_detached(&lease.fence, adb, elsewhere)
            .unwrap()
    );
    assert!(!published(&authority));
    assert!(
        authority
            .mark_detached(&lease.fence, None, || Ok(vec![]))
            .unwrap()
    );
    // Still active: the holder may attach again.
    authority.mark_attached(&lease.fence).unwrap();
    authority
        .publish_endpoints(&lease.fence, endpoint())
        .unwrap();
    authority.expire_for_test(&lease.fence).unwrap();
    assert!(
        authority
            .mark_detached(&lease.fence, adb, || Ok(vec![]))
            .unwrap()
    );
    authority.drain(&lease.fence).unwrap();
    authority.release(&lease.fence).unwrap();
}

#[test]
fn detaching_judges_the_backend_only_after_a_running_attach_finished() {
    use std::sync::atomic::{AtomicBool, Ordering};
    let (root, authority) = authority();
    let lease = authority.acquire(request(root.path(), "agent-a")).unwrap();
    let attaching = authority
        .begin_operation(&lease.fence, Operation::Start)
        .unwrap();
    authority.mark_attached(&lease.fence).unwrap();
    let attached = std::sync::Arc::new(AtomicBool::new(false));
    let seen = attached.clone();
    let (detacher, fence) = (authority.clone(), lease.fence.clone());
    let detach = std::thread::spawn(move || {
        detacher.mark_detached(&fence, None, || {
            Ok(if seen.load(Ordering::SeqCst) {
                vec!["127.0.0.1:43127".to_owned()]
            } else {
                vec![]
            })
        })
    });
    std::thread::sleep(std::time::Duration::from_millis(100));
    attached.store(true, Ordering::SeqCst);
    drop(attaching);
    assert!(!detach.join().unwrap().unwrap());
    authority.drain(&lease.fence).unwrap();
    assert!(lease_error_is(
        &authority.release(&lease.fence).unwrap_err(),
        "backend_not_drained"
    ));
}

#[test]
fn an_interrupted_acquire_does_not_block_other_sessions() {
    use std::os::unix::fs::PermissionsExt;
    let (root, authority) = authority();
    let first = authority.acquire(request(root.path(), "agent-a")).unwrap();
    let partial = root
        .path()
        .join("state/sessions/0123456789abcdef0123456789abcdef");
    fs::create_dir(&partial).unwrap();
    fs::set_permissions(&partial, fs::Permissions::from_mode(0o700)).unwrap();

    assert_eq!(authority.list().unwrap().len(), 1);
    authority.acquire(request(root.path(), "agent-b")).unwrap();
    authority
        .publish_endpoints(
            &first.fence,
            vec![BoundEndpoint {
                name: "adb".into(),
                address: "127.0.0.1:43127".into(),
            }],
        )
        .unwrap();
}

#[test]
fn recovery_does_not_wait_for_an_operation_that_needs_the_registry() {
    let (root, authority) = authority();
    let mut short = request(root.path(), "agent-a");
    short.ttl_seconds = 1;
    let lease = authority.acquire(short).unwrap();
    let operation = authority
        .begin_operation(&lease.fence, Operation::Install)
        .unwrap();
    authority.mark_owner_dead_for_test(&lease.fence).unwrap();
    std::thread::sleep(std::time::Duration::from_millis(1100));

    let (send, receive) = std::sync::mpsc::channel();
    let recovering = authority.clone();
    let id = lease.fence.session_id.clone();
    std::thread::spawn(move || {
        let _ = send.send(recovering.recover_abandoned(&id, "agent-b"));
    });
    let error = receive
        .recv_timeout(std::time::Duration::from_secs(5))
        .expect("recovery blocked the registry")
        .unwrap_err();
    assert!(lease_error_is(&error, "operation_in_progress"), "{error}");
    assert!(lease_error_is(&operation.check().unwrap_err(), "expired"));
    drop(operation);
    authority
        .recover_abandoned(&lease.fence.session_id, "agent-b")
        .unwrap();
}
