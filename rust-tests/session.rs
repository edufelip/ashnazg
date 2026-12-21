use std::fs;
use std::path::Path;

use ashnazg::session::{
    Backend, BoundEndpoint, CleanupTarget, ClientKind, DisposalEvidence, LeaseAuthority,
    LeaseError, LeaseState, Operation, SessionMode, SessionRequest,
};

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

fn authority() -> (tempfile::TempDir, LeaseAuthority) {
    let root = tempfile::tempdir().unwrap();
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
    let root = tempfile::tempdir().unwrap();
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

    let root = tempfile::tempdir().unwrap();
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
