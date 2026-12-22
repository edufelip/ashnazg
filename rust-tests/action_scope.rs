use ashnazg::{
    GuestClient, HostConfig,
    android::{AndroidLifecycle, AndroidObservations, AndroidUi, AttachedGuest},
    session::{Backend, ClientKind, LeaseAuthority, SessionHandle, SessionMode, SessionRequest},
};
use serde_json::{Value, json};
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader},
    net::TcpListener,
};

use ashnazg::action_scope::{Action, ActionScope, Decision, Profile};

const APP: &str = "dev.example.fixture";
const OTHER: &str = "dev.example.notes";

#[test]
fn read_only_worked_example() {
    let scope = ActionScope::new(Profile::ReadOnly, vec![APP.into()], vec![]).unwrap();
    let mut reads = 0;
    let mut mutations = 0;
    let mut denied = 0;
    for action in [
        Action::Snapshot,
        Action::Tap,
        Action::Type,
        Action::DeepLink,
        Action::Install,
    ] {
        match scope.decide(action, APP) {
            Decision::Allow if action == Action::Snapshot => reads += 1,
            Decision::Allow => mutations += 1,
            Decision::ReadOnly => denied += 1,
            other => panic!("unexpected decision {other:?}"),
        }
    }
    assert_eq!((reads, mutations, denied), (1, 0, 4));
}

#[test]
fn fixture_grants_do_not_extend_to_other_apps_or_unknown_actions() {
    let scope = ActionScope::new(Profile::Fixture, vec![APP.into()], vec![Action::Tap]).unwrap();
    assert_eq!(scope.decide(Action::Tap, APP), Decision::Allow);
    assert_eq!(scope.decide(Action::Tap, OTHER), Decision::PackageDenied);
    assert_eq!(scope.decide(Action::Type, APP), Decision::OperationDenied);
    assert_eq!(scope.decide(Action::Unknown, APP), Decision::Unsupported);
    assert_eq!(scope.decide(Action::DeepLink, APP), Decision::Unsupported);
    assert_eq!(scope.decide(Action::Install, APP), Decision::Unsupported);
    assert_eq!(scope.decide(Action::Snapshot, ""), Decision::PackageDenied);
}

struct Sandbox {
    root: tempfile::TempDir,
    authority: LeaseAuthority,
}

impl Sandbox {
    fn new() -> Self {
        let root = tempfile::tempdir_in(std::env::temp_dir().canonicalize().unwrap()).unwrap();
        let authority = LeaseAuthority::for_test(root.path().join("state"));
        Self { root, authority }
    }

    fn issue(&self, owner: &str, scope: ActionScope) -> SessionHandle {
        self.authority
            .acquire_scoped(
                SessionRequest {
                    worktree: self.root.path().into(),
                    owner_id: owner.into(),
                    backend: Backend::Adb,
                    client_kind: ClientKind::Test,
                    mode: SessionMode::Fresh,
                    ttl_seconds: 300,
                },
                scope,
            )
            .unwrap()
    }

    fn attach(&self, lease: &SessionHandle, config: HostConfig) -> AttachedGuest {
        AttachedGuest::attach(config, self.authority.clone(), lease.fence.clone()).unwrap()
    }
}

fn fixture(app: &str) -> ActionScope {
    ActionScope::new(Profile::Fixture, vec![app.into()], vec![Action::Tap]).unwrap()
}

fn tap() -> Value {
    json!({"action":"tap","target":{"testId":"go"}})
}

#[derive(Default, Debug, PartialEq)]
struct Counts {
    probes: usize,
    snapshots: usize,
    mutations: usize,
}

// Read to EOF so any unexpected write, including an unscoped fallback, is counted.
async fn guest(
    probe: impl FnMut() -> Value + Send + 'static,
) -> (HostConfig, tokio::task::JoinHandle<Counts>) {
    recording_guest(probe, || {}).await
}

async fn recording_guest(
    mut probe: impl FnMut() -> Value + Send + 'static,
    on_mutation: impl Fn() + Send + 'static,
) -> (HostConfig, tokio::task::JoinHandle<Counts>) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let config = HostConfig {
        guest: GuestClient::new(listener.local_addr().unwrap(), "local-test".into()),
        adb: String::new(),
    };
    let task = tokio::spawn(async move {
        let (socket, _) = listener.accept().await.unwrap();
        let (reader, mut writer) = socket.into_split();
        let mut lines = BufReader::new(reader).lines();
        let mut counts = Counts::default();
        while let Some(line) = lines.next_line().await.unwrap() {
            let request: Value = serde_json::from_str(&line).unwrap();
            let result = match request["method"].as_str().unwrap() {
                "ping" => {
                    assert_eq!(request["params"], json!({}));
                    json!({"version":"0.1.0","apiLevel":34})
                }
                "scope_foreground" => {
                    counts.probes += 1;
                    probe()
                }
                "scoped_ui_snapshot" => {
                    counts.snapshots += 1;
                    json!({"snapshotId":1,"nodes":[]})
                }
                "scoped_ui_act" => {
                    counts.mutations += 1;
                    on_mutation();
                    assert_eq!(request["params"], json!({"package":APP,"params":tap()}));
                    json!({"dispatch":{"outcome":"accepted"}})
                }
                _ => panic!("unexpected legacy or fallback dispatch"),
            };
            let response = json!({"jsonrpc":"2.0","id":request["id"],"result":result});
            writer
                .write_all(format!("{response}\n").as_bytes())
                .await
                .unwrap();
        }
        counts
    });
    (config, task)
}

#[tokio::test]
async fn scoped_lifecycle_handshake_cannot_read_an_unlisted_app() {
    let home = Sandbox::new();
    let scope = ActionScope::new(Profile::ReadOnly, vec![APP.into()], vec![]).unwrap();
    let lease = home.issue("owner", scope);
    let (config, calls) = guest(|| json!({"scopeVersion":1,"package":OTHER})).await;
    let attached = home.attach(&lease, config);
    assert_eq!(attached.start().await.unwrap()["apiLevel"], 34);
    assert!(attached.snapshot(json!({})).await.is_err());
    home.authority.expire_for_test(&lease.fence).unwrap();
    assert!(attached.probe().await.is_err());
    drop(attached);
    assert_eq!(
        calls.await.unwrap(),
        Counts {
            probes: 1,
            ..Counts::default()
        }
    );
}

#[tokio::test]
async fn direct_guest_uses_the_issuing_lease_even_on_a_shared_transport() {
    let home = Sandbox::new();
    let (config, calls) = guest(|| json!({"scopeVersion":1,"package":APP})).await;
    let allowed = home.attach(&home.issue("first", fixture(APP)), config.clone());
    let other = home.attach(&home.issue("second", fixture(OTHER)), config);
    allowed.snapshot(json!({})).await.unwrap();
    allowed.act(tap()).await.unwrap();
    assert!(
        other
            .act(tap())
            .await
            .unwrap_err()
            .to_string()
            .contains("package_denied")
    );
    assert!(other.snapshot(json!({})).await.is_err());
    assert!(allowed.logs(json!({})).await.is_err());
    assert!(allowed.screenshot(json!({})).await.is_err());
    assert!(
        allowed
            .act(json!({"action":"deep_link","text":"other://profile"}))
            .await
            .is_err()
    );
    assert!(
        allowed
            .act(json!({"action":"tap","target":{"testId":"dev.example.other:id/private"}}))
            .await
            .is_err()
    );
    assert!(
        allowed
            .act(json!({"action":"tap","target":{"text":"go",
        "scope":{"row":{"testId":"dev.example.other:id/row"}}}}))
            .await
            .is_err()
    );
    drop((allowed, other));
    assert_eq!(
        calls.await.unwrap(),
        Counts {
            probes: 4,
            snapshots: 1,
            mutations: 1
        }
    );
}

#[tokio::test]
async fn rebind_between_foreground_check_and_input_sends_no_mutation() {
    let home = Sandbox::new();
    let lease = home.issue("first", fixture(APP));
    let fence = lease.fence.clone();
    let authority = home.authority.clone();
    let (config, calls) = guest(move || {
        authority.mark_owner_dead_for_test(&fence).unwrap();
        authority.expire_for_test(&fence).unwrap();
        let recovered = authority
            .recover_abandoned(&fence.session_id, "replacement")
            .unwrap();
        assert_eq!(recovered.action_scope, Some(fixture(APP)));
        json!({"scopeVersion":1,"package":APP})
    })
    .await;
    let attached = home.attach(&lease, config);
    assert!(
        attached
            .act(tap())
            .await
            .unwrap_err()
            .to_string()
            .contains("stale_generation")
    );
    assert!(attached.snapshot(json!({})).await.is_err());
    drop(attached);
    assert_eq!(
        calls.await.unwrap(),
        Counts {
            probes: 1,
            ..Counts::default()
        }
    );
}

#[tokio::test]
async fn rebind_in_flight_discards_success_and_never_retries() {
    let home = Sandbox::new();
    let lease = home.issue("first", fixture(APP));
    let fence = lease.fence.clone();
    let authority = home.authority.clone();
    let (config, calls) = recording_guest(
        || json!({"scopeVersion":1,"package":APP}),
        move || {
            authority.mark_owner_dead_for_test(&fence).unwrap();
            authority.expire_for_test(&fence).unwrap();
            authority
                .recover_abandoned(&fence.session_id, "replacement")
                .unwrap();
        },
    )
    .await;
    let attached = home.attach(&lease, config);
    let error = attached.act(tap()).await.unwrap_err();
    let ashnazg::GuestError::Remote { message, data, .. } = error.downcast().unwrap() else {
        panic!("expected a scoped guest failure");
    };
    assert_eq!(message, "stale_generation");
    assert_eq!(data, Some(json!({"dispatch":{"outcome":"unknown"}})));
    drop(attached);
    assert_eq!(
        calls.await.unwrap(),
        Counts {
            probes: 1,
            snapshots: 0,
            mutations: 1
        }
    );
}

#[tokio::test]
async fn missing_agent_support_refuses_before_a_scoped_action() {
    let home = Sandbox::new();
    let (config, calls) = guest(|| json!({"package":APP})).await;
    let attached = home.attach(&home.issue("fixture", fixture(APP)), config);
    let error = attached.act(tap()).await.unwrap_err().to_string();
    assert!(error.contains("foreground_unavailable"));
    assert!(!error.contains(APP));
    drop(attached);
    assert_eq!(
        calls.await.unwrap(),
        Counts {
            probes: 1,
            ..Counts::default()
        }
    );
}

#[tokio::test]
async fn attended_needs_a_live_owner_and_an_explicit_tap() {
    let home = Sandbox::new();
    let scope = ActionScope::new(Profile::Attended, vec![APP.into()], vec![Action::Tap]).unwrap();
    let lease = home.issue("owner", scope);
    let (config, calls) = guest(|| json!({"scopeVersion":1,"package":APP})).await;
    let attached = home.attach(&lease, config);
    attached.act(tap()).await.unwrap();
    home.authority
        .mark_owner_dead_for_test(&lease.fence)
        .unwrap();
    assert!(attached.act(tap()).await.is_err());
    drop(attached);
    assert_eq!(
        calls.await.unwrap(),
        Counts {
            probes: 1,
            snapshots: 0,
            mutations: 1
        }
    );
}

#[test]
fn profile_rules_and_identifiers_are_strict() {
    for (profile, action) in [
        (Profile::Attended, Action::Type),
        (Profile::Attended, Action::Clear),
        (Profile::ReadOnly, Action::Tap),
        (Profile::Fixture, Action::DeepLink),
        (Profile::Fixture, Action::Install),
        (Profile::Fixture, Action::Back),
        (Profile::Fixture, Action::Unknown),
    ] {
        assert!(ActionScope::new(profile, vec![APP.into()], vec![action]).is_err());
    }
    for apps in [
        vec![],
        vec![APP, APP],
        vec!["*"],
        vec!["dev.*"],
        vec!["dev..app"],
        vec!["/tmp/path"],
    ] {
        assert!(
            ActionScope::new(
                Profile::Fixture,
                apps.into_iter().map(String::from).collect(),
                vec![]
            )
            .is_err()
        );
    }
    assert!(ActionScope::new(Profile::Attended, vec![APP.into(), OTHER.into()], vec![]).is_err());
    for action in [Action::Tap, Action::LongPress, Action::Type, Action::Clear] {
        assert!(action.is_write());
        let scope = ActionScope::new(Profile::Fixture, vec![APP.into()], vec![action]).unwrap();
        assert_eq!(scope.decide(action, APP), Decision::Allow);
    }
}

#[cfg(target_os = "linux")]
#[tokio::test]
async fn attended_refuses_an_exited_owner_before_it_is_reaped() {
    let home = Sandbox::new();
    let mut owner = std::process::Command::new("sleep")
        .arg("30")
        .spawn()
        .unwrap();
    let lease = home
        .authority
        .acquire_scoped_for_pid(
            SessionRequest {
                worktree: home.root.path().into(),
                owner_id: "owner".into(),
                backend: Backend::Adb,
                client_kind: ClientKind::Test,
                mode: SessionMode::Fresh,
                ttl_seconds: 300,
            },
            ActionScope::new(Profile::Attended, vec![APP.into()], vec![Action::Tap]).unwrap(),
            owner.id(),
        )
        .unwrap();
    let (config, calls) = guest(|| json!({"scopeVersion":1,"package":APP})).await;
    let attached = home.attach(&lease, config);
    attached.snapshot(json!({})).await.unwrap();
    owner.kill().unwrap();
    // Wait for exit but leave the pid and start time visible in /proc.
    let mut info = std::mem::MaybeUninit::<libc::siginfo_t>::uninit();
    let status = unsafe {
        libc::waitid(
            libc::P_PID,
            owner.id(),
            info.as_mut_ptr(),
            libc::WEXITED | libc::WNOWAIT,
        )
    };
    let result = attached.act(tap()).await;
    owner.wait().unwrap();
    drop(attached);
    assert_eq!(status, 0);
    assert!(result.is_err());
    assert_eq!(
        calls.await.unwrap(),
        Counts {
            probes: 1,
            snapshots: 1,
            mutations: 0
        }
    );
}
