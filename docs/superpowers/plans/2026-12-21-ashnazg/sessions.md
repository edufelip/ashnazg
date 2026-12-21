# Sessions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give every mobile agent run one explicit, fenced lease that owns its worktree, backend, private roots, credentials, processes, ports, app identity and cleanup scope.

**Architecture:** Rust is the canonical lease authority. It writes private metadata under one owner-only state root and returns a non-secret handle containing an opaque `session_id`, a positive `generation`, `owner_id`, `backend`, `mode`, `expires_at` and actual bound endpoints. Swift, Linux and Python backends consume that handle and must check the fence before and after every operation.

**Tech Stack:** Rust 2024 with Tokio, Clap, serde, descriptor-relative filesystem checks and loopback `TcpListener`. Swift with Darwin sockets and Virtualization.framework. Python 3 with `fcntl`, process groups, cgroups where available and the existing x86Sim and Linux simulator adapters.

---

## Scope and file map

This plan is the sessions slice of the [main Ashnazg plan](../2026-12-21-ashnazg.md). It changes the lease contract and its adapters. Backend doctor behavior belongs to [android.md](android.md) and [ios.md](ios.md). Warm worker reuse belongs to [pool.md](pool.md). Operation controls belong to [controls.md](controls.md). Renewal timing belongs to [scheduler.md](scheduler.md). Receipts belong to [evidence.md](evidence.md). User-facing explanation belongs to [experience.md](experience.md).

| Path | Responsibility |
| --- | --- |
| `src/session.rs` | New canonical lease authority, private record format, run plan validation, endpoint publication, generation fencing, recovery and targeted cleanup |
| `src/lib.rs` | Export `session` for Rust backends and integration tests |
| `Cargo.toml` and `Cargo.lock` | Add the direct UUID dependency already present in the lockfile and register the session integration test |
| `src/main.rs` | Add `session` and `run --plan` commands and keep JSON on stdout with diagnostics on stderr |
| `rust-tests/session.rs` | Cross-platform authority and CLI contract tests using temporary roots and fake child processes |
| `src/native_session.rs` and `src/native_session/launch.rs` | Carry endpoint requests and validate the actual endpoints returned by the Swift helper |
| `platform/macos/Sources/AshnazgVM/Runtime.swift` | Bind loopback relays atomically, read the actual socket ports and publish those values in the receipt and credential |
| `platform/macos/Sources/AshnazgVM/AgentSession.swift` | Keep credentials private and reset only the current session credential |
| `platform/macos/Tests/AshnazgVMTests/NativeSessionTests.swift` | Test automatic ports, actual endpoint readback, credential reset and foreign sentinel preservation |
| `src/linux_sim.rs` | Pass the lease fence to the Linux simulator adapter and publish the descriptor's actual endpoints |
| `src/linux_sim/owner.py` and `src/linux_sim/unit.rs` | Bind process ownership to the lease and make drain and cleanup fence-aware |
| `research/ios-sim-linux/p2/run-sim.sh` | Use session roots, stop trusting a preflight port probe and persist actual viewer and inspector endpoints |
| `research/ios-sim-linux/p2/live-display/viewer.py` | Bind port zero atomically and print the kernel-selected endpoint |
| `research/ios-sim-linux/p2/test-run-sim-stop.sh` | Exercise endpoint publication and targeted cleanup with a foreign sentinel |
| `scripts/dev_session.py`, `scripts/redroid.py` and `scripts/harness.py` | Consume lease roots and actual ADB or agent forwarding endpoints without rebinding a foreign mapping |
| `scripts/dev_app.py` | Scope Metro, mock and ADB reverse data to the lease and remove only mappings created by that lease |
| `scripts/session_data.py` | Store session data under the lease root with the existing contract and identity checks |
| `fixtures/reactnative/metro.config.js` | Use the lease-specific Metro cache root when the fixture is used as a development server |
| `research/x86sim/session.py`, `research/x86sim/trial.py` and `research/x86sim/test_session.py` | Require a Rust fence for every operation and isolate app data, bundle identity and process cleanup |
| `research/x86sim/mock-auth.sh` | Use the lease's mock root and actual mock endpoint and leave no cross-session synthetic data |

## Shared setup for I02 and I01

Start I02 in wave 0. Move creation of `src/session.rs`, its export, the `rust-tests/session.rs` test target and the shared types below into that first change. Register `[[test]]` entries in `Cargo.toml` for `session` and, at I08, `session_cli` with the corresponding `rust-tests/` paths. Use the locked UUID version as a direct dependency with its v4 feature for the example generator, update the lockfile deliberately and check offline availability before the test commands. Test-only constructors and process fakes must never grant live access. Use I33 and I27 before finishing the I01 explanation in wave 2.

Treat the signatures below as an interface sketch. Implement the methods in their numbered steps. Keep a validated, private state root and lock inside the authority. The serialized public view flattens the fence fields and omits local credentials, private roots and raw process details.

## Canonical API used by downstream plans

`src/session.rs` is the only authority allowed to decide whether a lease is current. Backend code may retain a handle but may not infer ownership from a PID, a port, a marker, a process name or a credential file.

```rust
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct LeaseFence {
    pub session_id: String,
    pub generation: u64,
    pub owner_id: String,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct BoundEndpoint {
    pub name: String,
    pub address: String,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SessionHandle {
    pub fence: LeaseFence,
    pub backend: Backend,
    pub mode: SessionMode,
    pub client_kind: ClientKind,
    pub expires_at: u64,
    pub endpoints: Vec<BoundEndpoint>,
    pub root: PathBuf,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SessionRequest {
    pub worktree: PathBuf,
    pub owner_id: String,
    pub backend: Backend,
    pub mode: SessionMode,
    pub client_kind: ClientKind,
    pub ttl_seconds: u64,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum SessionMode {
    Fresh,
    Retained,
    Quickboot,
    Pool,
    Relaunch,
    Reuse,
    Interactive,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ClientKind {
    Mcp,
    Cli,
    Test,
}

pub struct RunPlan {
    pub schema: u8,
    pub app: AppSpec,
    pub owner: OwnerSpec,
    pub runtime: RuntimeSpec,
    pub mode: SessionMode,
    pub client_kind: ClientKind,
    pub endpoints: Vec<EndpointRequest>,
    pub reasons: Vec<String>,
}

pub struct LeaseAuthority { /* private state root and held lock */ }

impl LeaseAuthority {
    pub fn validate_run_plan(&self, plan: &RunPlan) -> anyhow::Result<PlanExplanation>;
    pub fn acquire(&self, request: SessionRequest) -> anyhow::Result<SessionHandle>;
    pub fn assert_current(&self, fence: &LeaseFence, operation: Operation)
        -> anyhow::Result<SessionHandle>;
    pub fn publish_endpoints(&self, fence: &LeaseFence, endpoints: Vec<BoundEndpoint>)
        -> anyhow::Result<SessionHandle>;
    pub fn renew(&self, fence: &LeaseFence, ttl_seconds: u64)
        -> anyhow::Result<SessionHandle>;
    pub fn drain(&self, fence: &LeaseFence) -> anyhow::Result<SessionHandle>;
    pub fn authorize_pool(&self, fence: &LeaseFence, worker_id: &str)
        -> anyhow::Result<SessionHandle>;
    pub fn recover_abandoned(&self, session_id: &str, new_owner_id: &str)
        -> anyhow::Result<SessionHandle>;
    pub fn cleanup_target(&self, fence: &LeaseFence, target: CleanupTarget)
        -> anyhow::Result<()>;
}
```

The private `LeaseRecord` has `schema`, `session_id`, `generation`, `owner_id`, `backend`, `mode`, `client_kind`, `expires_at`, `state`, `worktree`, `app_identity`, `runtime_identity`, `endpoints` and `owner_binding`. It never contains an RPC token, install token, HTTP bearer, password or mock credential. `session_id` is opaque even when its current implementation uses UUIDv4. `generation` rejects zero and increments on every ownership epoch change. Ordinary renewal keeps the generation and proves the same owner binding. A recovered lease gets a new generation before it is returned.

Every backend operation receives `LeaseFence`. An authenticated owner channel or an operation-specific private grant must also be present. The fence identifies the expected lease and is never a credential. Hold the authority in a long-lived supervisor during detached sessions. Record the supervisor binding and verify the requesting client separately so exiting a short-lived status CLI cannot orphan a backend. Keep monotonic deadlines in the supervisor and return a UTC `expires_at` in I65, derived from the persisted millisecond expiry. If ownership or clocks cannot be reconciled after restart, drain before recovery. `assert_current` reads the record under the authority lock, checks session ID, owner ID, positive generation, active state and unexpired time, then returns a snapshot. A mutating adapter calls it immediately before the side effect and again immediately after every awaited or child-process boundary. A stale delayed operation returns `LeaseError::StaleGeneration` and cannot clean up or publish endpoints.

The state layout is private and session-specific.

```text
<state-root>/sessions.lock                 mode 0600
<state-root>/sessions/<opaque-session-id>/ mode 0700
  lease.json                                mode 0600
  lease.lock                                mode 0600
  root/                                     mode 0700
  credentials/                              mode 0700
  metro/                                    mode 0700
  mock/                                     mode 0700
  reverse/                                  mode 0700
  evidence/                                 mode 0700
```

The implementation uses `O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC`, writes JSON to a private temporary file, calls `fsync`, renames within the held directory and calls directory `fsync`. It never resets an unknown directory and never follows a symlink. Credentials remain in the existing backend-specific private file and are not copied into `lease.json` or `SessionHandle`.

<a id="i01"></a>
### I01 Prelaunch explanation and fail before device

#### Task 1 Create the run plan contract and pure preflight

**Files:**
- Extend `src/session.rs` from I02
- Modify `src/lib.rs`
- Modify `Cargo.toml`
- Extend `rust-tests/session.rs` from I02

- [ ] **Step 1 Write the failing prelaunch test**

```rust
#[test]
fn invalid_run_plan_fails_before_backend_start() {
    let root = tempfile::tempdir().unwrap();
    let authority = LeaseAuthority::for_test(root.path());
    let plan = RunPlan {
        schema: 1,
        app: AppSpec {
            path: root.path().join("missing.app"),
            identity: "com.example.app.dev".into(),
            sha256: "a".repeat(64),
        },
        owner: OwnerSpec {
            worktree: root.path().into(),
            agent_id: "agent-a".into(),
        },
        runtime: RuntimeSpec {
            backend: Backend::AppleSim,
            version: "26.5".into(),
            api_level: 1,
            digest: "b".repeat(64),
        },
        mode: SessionMode::Interactive,
        client_kind: ClientKind::Cli,
        endpoints: vec![EndpointRequest::auto("viewer")],
        reasons: vec!["interactive development".into()],
    };

    let error = authority.validate_run_plan(&plan).unwrap_err();
    assert!(error.to_string().contains("app"));
    assert!(!root.path().join("sessions").exists());
}
```

- [ ] **Step 2 Run the focused test and verify it fails**

Run `cargo test --locked --offline --test session invalid_run_plan_fails_before_backend_start`.

Expected result is a compile failure because `RunPlan` and `LeaseAuthority::validate_run_plan` do not exist.

- [ ] **Step 3 Implement the pure preflight API**

```rust
pub fn validate_run_plan(&self, plan: &RunPlan) -> anyhow::Result<PlanExplanation> {
    ensure!(plan.schema == 1, "unsupported run plan schema");
    validate_owner_id(&plan.owner.agent_id)?;
    let worktree = canonical_private_worktree(&plan.owner.worktree)?;
    let app = inspect_app_identity(&plan.app.path, &plan.app.identity, &plan.app.sha256)?;
    ensure!(app.identity == plan.app.identity, "app identity differs from the plan");
    validate_runtime(&plan.runtime)?;
    validate_endpoint_requests(&plan.endpoints)?;
    ensure!(!plan.reasons.is_empty(), "run plan needs at least one reason");
    Ok(PlanExplanation {
        app,
        owner: plan.owner.clone(),
        runtime: plan.runtime.clone(),
        endpoints: plan.endpoints.clone(),
        reasons: plan.reasons.clone(),
        eligible_for_launch: true,
    })
}
```

Use the existing `apk_manifest` parser for Android package identity and `ios_app::AppManifest` for iOS bundle identity. Hash only the selected app before any backend process, device, simulator or container call. Reject a missing file, a symlink, an unexpected identity, a malformed runtime digest, an unsupported API contract, an endpoint outside loopback or an empty reason list.

- [ ] **Step 4 Run the focused test and verify it passes**

Run `cargo test --locked --offline --test session invalid_run_plan_fails_before_backend_start`.

Expected result is `test invalid_run_plan_fails_before_backend_start ... ok` and no `sessions` directory under the temporary root.

- [ ] **Step 5 Commit the pure contract**

Commit the pure validator and tests as `feat(session): add fenced run plan contract`.

If verification fails, roll back with a targeted revert of the recorded task revision. Re-run the focused test and expect the compile failure from Step 2.

#### Task 2 Make the explanation visible through `ashnazg run --plan`

**Files:**
- Modify `src/main.rs`
- Modify `src/session.rs`
- Modify `rust-tests/session.rs`

- [ ] **Step 1 Write the failing CLI test**

```rust
#[test]
fn run_plan_prints_identity_endpoints_and_reasons_without_starting_a_device() {
    let plan = write_valid_plan();
    let output = Command::new(env!("CARGO_BIN_EXE_ashnazg"))
        .args(["run", "--plan", plan.to_str().unwrap()])
        .output()
        .unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
    let explanation: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(explanation["app"]["identity"], "com.example.app.dev");
    assert_eq!(explanation["owner"]["agent_id"], "agent-a");
    assert_eq!(explanation["runtime"]["version"], "26.5");
    assert_eq!(explanation["endpoints"][0]["requested"], "auto");
    assert_eq!(explanation["reasons"][0], "interactive development");
    assert_eq!(explanation["eligible_for_launch"], true);
    assert!(!fixture_lease_or_launch_record_exists(&plan));
}
```

- [ ] **Step 2 Run the test and verify the command is absent**

Run `cargo test --locked --offline --test session run_plan_prints_identity_endpoints_and_reasons_without_starting_a_device`.

Expected result is a failure because Clap has no `run` command.

- [ ] **Step 3 Add the command and keep the device boundary after pure validation**

```rust
Some(CommandLine::Run { plan, execute }) => {
    let path = plan.as_ref().or(execute.as_ref()).context("missing run input")?;
    let input = ashnazg::session::RunPlan::from_json_file(path)?;
    let explanation = inspect_offline(&input)?;
    if plan.is_some() {
        println!("{}", serde_json::to_string_pretty(&explanation)?);
        return plan_exit(explanation.eligible_for_launch);
    }
    let authority = ashnazg::session::LeaseAuthority::from_user_state()?;
    let lease = authorize_and_acquire(&authority, &input, &explanation)?;
    run_backend_after_preflight(input, lease).await
}
```

Make `--plan PATH` and `--execute PATH` mutually exclusive and require exactly one. `inspect_offline` uses the pure validator and I33 without creating a state directory, issuing a grant or invoking any executable. Compute the reasons from observed facts. Treat input reasons as untrusted annotations. A well-formed blocked request returns the explanation with `eligible_for_launch: false` and exit 2. Test a corrupt APK, nonmatching ABI, blocked capability and an unwritable state root. Require zero backend calls, zero leases and exactly one JSON explanation even on a blocked request. On the explicit execute path revalidate the pinned input, local trust, resources and owner immediately before admission. Use the session guard to drain on any subsequent failure. Until the launch path is complete, reject `--execute`. Existing direct single-session commands retain their own entry points. The explanation contains no token or password. The successful output includes requested endpoint intent and uses `null` for actual endpoint fields until the backend publishes them.

- [ ] **Step 4 Run the CLI test and an invalid plan test**

Run `cargo test --locked --offline --test session run_plan`.

Expected result is two passing tests. A malformed app plan must have no backend log entry and no created device root.

- [ ] **Step 5 Commit the CLI prelaunch boundary**

Run `git add src/main.rs src/session.rs rust-tests/session.rs && git commit -m "feat(session): explain run plans before launch"`.

If verification fails, roll back with a targeted revert of the recorded task revision. Keep the prior lease contract commit intact when rolling back only this CLI task.

<a id="i02"></a>
### I02 Explicit session per worktree and agent

#### Task 3 Admit independent owners and reject only the duplicate pair

**Files:**
- Modify `src/session.rs`
- Modify `rust-tests/session.rs`
- Modify `src/main.rs`

- [ ] **Step 1 Write the ownership admission test**

```rust
#[test]
fn two_agents_can_share_a_worktree_but_one_pair_cannot() {
    let root = tempfile::tempdir().unwrap();
    let authority = LeaseAuthority::for_test(root.path());
    let request = |agent: &str| SessionRequest {
        worktree: root.path().join("worktree"),
        owner_id: agent.into(),
        backend: Backend::Redroid,
        mode: SessionMode::Fresh,
        client_kind: ClientKind::Mcp,
        ttl_seconds: 300,
    };
    std::fs::create_dir_all(root.path().join("worktree")).unwrap();

    let first = authority.acquire(request("agent-a")).unwrap();
    let second = authority.acquire(request("agent-b")).unwrap();
    assert_ne!(first.fence.session_id, second.fence.session_id);
    assert!(matches!(
        authority.acquire(request("agent-a")),
        Err(ref err) if matches!(err.downcast_ref::<LeaseError>(), Some(LeaseError::OwnerAlreadyActive))
    ));
}
```

- [ ] **Step 2 Run the test and verify duplicate admission is not implemented**

Run `cargo test --locked --offline --test session two_agents_can_share_a_worktree_but_one_pair_cannot`.

Expected result is a failure until the authority has an atomic owner index.

- [ ] **Step 3 Implement the private owner index**

```rust
pub fn acquire(&self, request: SessionRequest) -> anyhow::Result<SessionHandle> {
    let _lock = self.lock_exclusive()?;
    let worktree = canonical_private_worktree(&request.worktree)?;
    validate_owner_id(&request.owner_id)?;
    for record in self.read_records()? {
        if record.state != LeaseState::Released
            && record.worktree == worktree
            && record.owner_id == request.owner_id
        {
            bail!(LeaseError::OwnerAlreadyActive);
        }
    }
    let session_id = Uuid::new_v4().hyphenated().to_string();
    let record = LeaseRecord::new(session_id, worktree, request);
    self.create_private_session_root(&record)?;
    self.write_record_atomically(&record)?;
    Ok(record.handle())
}
```

The worktree is canonicalized without accepting a custom symlink alias. The pair `(canonical_worktree, owner_id)` is the admission key. A second agent in the same directory gets a distinct private session root. The handle does not contain a process token or backend credential. The CLI requires `--owner-id` and never silently derives an owner from the shell username.

- [ ] **Step 4 Verify the two-owner and duplicate cases**

Run `cargo test --locked --offline --test session two_agents_can_share_a_worktree_but_one_pair_cannot`.

Expected result is one passing test with two distinct opaque session IDs and one `OwnerAlreadyActive` error.

- [ ] **Step 5 Commit the admission rule**

Run `git add src/session.rs src/lib.rs Cargo.toml Cargo.lock rust-tests/session.rs && git commit -m "feat(session): isolate owners by worktree and agent"`.

If rollback is needed, use a targeted revert of the recorded task revision before further work. Verify that the duplicate admission test returns to the expected failure.

<a id="i03"></a>
### I03 Atomic ports and actual endpoint publication

#### Task 4 Bind and report actual macOS relay endpoints

**Files:**
- Modify `platform/macos/Sources/AshnazgVM/Runtime.swift`
- Modify `platform/macos/Sources/AshnazgVM/AgentSession.swift`
- Modify `platform/macos/Tests/AshnazgVMTests/NativeSessionTests.swift`
- Modify `src/native_session.rs`
- Modify `src/native_session/launch.rs`

- [ ] **Step 1 Add the failing Swift test for port zero**

```swift
func testRelayReportsKernelSelectedPort() throws {
    let relay = RelayServer(port: 0)
    let endpoint = try relay.start()
    defer { relay.close() }
    XCTAssertEqual(endpoint.host, "127.0.0.1")
    XCTAssertGreaterThan(endpoint.port, 1023)
    XCTAssertLessThanOrEqual(endpoint.port, 65535)
}
```

- [ ] **Step 2 Run the Swift test and verify the current fixed-port API fails**

Run `swift test --package-path platform/macos --filter NativeSessionTests.testRelayReportsKernelSelectedPort` on macOS.

Expected result is a compile failure because `RelayServer.start()` currently returns no endpoint and formats the requested port into the receipt.

- [ ] **Step 3 Make each relay bind once and return `getsockname`**

```swift
struct BoundEndpoint: Equatable {
    let host: String
    let port: Int
}

func start() throws -> BoundEndpoint {
    let fd = socket(AF_INET, SOCK_STREAM, 0)
    guard fd >= 0 else { throw AssetError.invalid("cannot create loopback listener") }
    listener = fd
    var address = sockaddr_in()
    address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
    address.sin_family = sa_family_t(AF_INET)
    address.sin_port = in_port_t(port).bigEndian
    address.sin_addr = in_addr(s_addr: in_addr_t(0x7f000001).bigEndian)
    let bound = withUnsafePointer(to: &address) {
        $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
            Darwin.bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
        }
    }
    guard bound == 0, Darwin.listen(fd, 16) == 0 else {
        Darwin.close(fd); listener = -1
        throw AssetError.invalid("cannot bind loopback listener")
    }
    var actual = sockaddr_in()
    var length = socklen_t(MemoryLayout<sockaddr_in>.size)
    let result = withUnsafeMutablePointer(to: &actual) {
        $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
            getsockname(fd, $0, &length)
        }
    }
    guard result == 0 else { close(); throw AssetError.invalid("cannot read bound endpoint") }
    let actualPort = Int(UInt16(bigEndian: actual.sin_port))
    guard (1024...65535).contains(actualPort) else {
        close(); throw AssetError.invalid("bound endpoint is outside the loopback range")
    }
    queue.async { self.acceptLoop(fd) }
    return BoundEndpoint(host: "127.0.0.1", port: actualPort)
}
```

Allow `0` as the automatic request and keep explicit ports in the same validation range. Bind the ADB, agent and install listeners before publishing readiness. If any bind fails, close every listener and stop the VM. Use returned endpoints in `RuntimeReceipt`, `AgentSessionCredentials` and the Rust `Receipt` parser. `src/native_session/launch.rs` validates actual distinct loopback endpoints rather than comparing the requested numbers.

- [ ] **Step 4 Run the Swift and Rust endpoint tests**

Run `swift test --package-path platform/macos --filter NativeSessionTests.testRelayReportsKernelSelectedPort` and `cargo test --locked --offline native_session::tests::receipt_uses_actual_endpoints`.

Expected result is one Swift pass and one Rust pass. The receipt must contain nonzero actual ports and must not contain a token.

- [ ] **Step 5 Commit the macOS endpoint contract**

Run `git add platform/macos/Sources/AshnazgVM/Runtime.swift platform/macos/Sources/AshnazgVM/AgentSession.swift platform/macos/Tests/AshnazgVMTests/NativeSessionTests.swift src/native_session.rs src/native_session/launch.rs && git commit -m "feat(session): publish actual macOS relay endpoints"`.

If rollback is needed, use a targeted revert of the recorded task revision. Do not keep a helper running while reverting this task.

#### Task 5 Bind Linux endpoints atomically and publish them through Rust

**Files:**
- Modify `src/session.rs`
- Modify `src/linux_sim.rs`
- Modify `research/ios-sim-linux/p2/run-sim.sh`
- Modify `research/ios-sim-linux/p2/live-display/viewer.py`
- Modify `research/ios-sim-linux/p2/test-run-sim-stop.sh`
- Modify `scripts/redroid.py`
- Modify `scripts/harness.py`

- [ ] **Step 1 Add failing Python and Rust endpoint tests**

```python
import unittest

class ViewerEndpointTests(unittest.TestCase):
    def test_viewer_port_zero_reports_bound_port(self):
        server = viewer.make_server("127.0.0.1", 0, self.shm, self.pipe)
        try:
            self.assertGreater(server.server_port, 1023)
            self.assertLessEqual(server.server_port, 65535)
        finally:
            server.server_close()
```

```rust
#[test]
fn published_endpoints_replace_requested_auto_ports() {
    let root = tempfile::tempdir().unwrap();
    let authority = LeaseAuthority::for_test(root.path());
    let lease = authority.acquire(test_request()).unwrap();
    let published = authority
        .publish_endpoints(
            &lease.fence,
            vec![BoundEndpoint { name: "viewer".into(), address: "127.0.0.1:43127".into() }],
        )
        .unwrap();
    assert_eq!(published.endpoints[0].address, "127.0.0.1:43127");
}
```

- [ ] **Step 2 Run the tests and verify the old preflight behavior is exposed**

Run `python3 -B -m unittest discover -s research/ios-sim-linux/p2/live-display -p 'test_live_display.py' -v` and `cargo test --locked --offline --test session published_endpoints_replace_requested_auto_ports`.

Expected result is a Python failure if the server reports the requested port instead of `server.server_port`, or a Rust failure if endpoint publication is not implemented.

- [ ] **Step 3 Remove check-then-bind races**

In `viewer.py`, construct `ThreadingHTTPServer((host, port), Handler)`, read `server.server_address`, and print the actual port. In `run-sim.sh`, pass `--port 0` for automatic selection, parse the ready line, assign the parsed value to `PORT`, and write it into `session.env` only after the viewer is listening. Never use `ss` as proof that a future bind will succeed.

In `scripts/redroid.py`, request a Docker published port with `127.0.0.1::5555`, wait for the owned container, read `docker port <owned-name> 5555/tcp`, and set the receipt serial to the returned `127.0.0.1:<actual>` endpoint. In `scripts/harness.py`, retain the existing `adb forward --no-rebind tcp:0 tcp:7777` path and make the returned port the only `agent_addr` value. In `src/linux_sim.rs`, read `PORT` and `INSPECTOR_PORT` from the owned descriptor and call `publish_endpoints` with those actual values.

The authority rejects duplicate endpoint names, non-loopback addresses and ports outside `1024..=65535`. The backend keeps listeners alive until the session is published. A bind failure closes only listeners held by that lease and leaves the requested endpoint field unchanged.

- [ ] **Step 4 Run the isolated adapter tests**

Run `python3 -B -m unittest discover -s research/ios-sim-linux/p2/live-display -p 'test_live_display.py' -v`, `bash research/ios-sim-linux/p2/test-run-sim-stop.sh`, and `cargo test --locked --offline --test cli_bootstrap linux_sim`.

Expected result is a passing Python viewer suite, a passing cleanup fixture, and a Linux simulator suite that records the actual port instead of the requested default. Keep ignored systemd tests separate for a host with a user manager, delegated cgroups and pidfd support.

- [ ] **Step 5 Commit atomic endpoint publication**

Run `git add src/session.rs src/linux_sim.rs research/ios-sim-linux/p2/run-sim.sh research/ios-sim-linux/p2/live-display/viewer.py research/ios-sim-linux/p2/live-display/test_live_display.py research/ios-sim-linux/p2/test-run-sim-stop.sh scripts/redroid.py scripts/harness.py && git commit -m "feat(session): allocate and publish Linux endpoints"`.

If rollback is needed, use a targeted revert of the recorded task revision. Re-run the viewer test and expect the old fixed-port behavior to fail before proceeding.

<a id="i04"></a>
### I04 Private roots, credential reset and sentinel isolation

#### Task 6 Make root and credential ownership explicit

**Files:**
- Modify `src/session.rs`
- Modify `src/session_credentials.rs`
- Modify `src/native_session.rs`
- Modify `platform/macos/Sources/AshnazgVM/AgentSession.swift`
- Modify `scripts/session_data.py`
- Modify `research/x86sim/session.py`
- Modify `rust-tests/session.rs`
- Modify `platform/macos/Tests/AshnazgVMTests/NativeSessionTests.swift`

- [ ] **Step 1 Write the private-root and sentinel test**

```rust
#[test]
fn targeted_cleanup_removes_owned_credential_but_preserves_foreign_sentinel() {
    let root = tempfile::tempdir().unwrap();
    let authority = LeaseAuthority::for_test(root.path());
    let lease = authority.acquire(test_request()).unwrap();
    let credential = lease.root.join("credentials/agent.json");
    std::fs::write(&credential, b"owned credential").unwrap();
    let mut sentinel = std::process::Command::new("sleep").arg("30").spawn().unwrap();

    authority.cleanup_target(&lease.fence, CleanupTarget::Credentials).unwrap();
    assert!(!credential.exists());
    assert!(sentinel.try_wait().unwrap().is_none());
    sentinel.kill().unwrap();
    sentinel.wait().unwrap();
}
```

- [ ] **Step 2 Run the test and verify cleanup is not yet fenced**

Run `cargo test --locked --offline --test session targeted_cleanup_removes_owned_credential_but_preserves_foreign_sentinel`.

Expected result is a failure until cleanup validates the lease and limits its target to the session credential directory.

- [ ] **Step 3 Implement private roots and reset semantics**

```rust
pub fn cleanup_target(&self, fence: &LeaseFence, target: CleanupTarget) -> anyhow::Result<()> {
    let lease = self.assert_current(fence, Operation::Cleanup)?;
    match target {
        CleanupTarget::Credentials => {
            remove_owned_entry(&lease.root.join("credentials/agent.json"))?;
        }
        CleanupTarget::AppData => {
            remove_owned_directory(&lease.root.join("root/app-data"))?;
        }
        CleanupTarget::ProcessGroup => {
            self.require_owned_process_binding(&lease)?;
            self.drain_owned_process_group(&lease)?;
        }
    }
    self.assert_current(fence, Operation::Cleanup)?;
    Ok(())
}
```

`remove_owned_entry` refuses a symlink, replacement inode or foreign owner and leaves the observed object in place on mismatch. `reset_credentials` calls the same function before a new helper credential is published. Swift `OwnedAgentCredential.removeOwned` keeps its existing inode check and is invoked only after Rust approves the same fence. Python `SessionData` creates `data`, `metro`, `mock` and `reverse` only below the lease root and refuses an existing contract with a different identity. No cleanup uses `killall`, `pkill`, a port scan or a process name. Process cleanup uses the recorded PID, process start identity and owned cgroup or process group, then rechecks the sentinel outside that binding.

- [ ] **Step 4 Run Rust, Swift and Python isolation tests**

Run `cargo test --locked --offline --test session targeted_cleanup_removes_owned_credential_but_preserves_foreign_sentinel`, `swift test --package-path platform/macos --filter NativeSessionTests.testOwnedCredentialResetPreservesReplacement`, and `python3 -B -m unittest discover -s research/x86sim -p 'test_session.py' -v`.

Expected result is a passing test in each suite. A replacement credential or an unrelated sentinel must remain untouched and must make cleanup fail closed.

- [ ] **Step 5 Commit private-root ownership**

Run `git add src/session.rs src/session_credentials.rs src/native_session.rs platform/macos/Sources/AshnazgVM/AgentSession.swift platform/macos/Tests/AshnazgVMTests/NativeSessionTests.swift scripts/session_data.py research/x86sim/session.py rust-tests/session.rs && git commit -m "feat(session): fence private roots and credentials"`.

If rollback is needed, use a targeted revert of the recorded task revision. Preserve any observed replacement credential when reverting and do not run cleanup against a live backend.

<a id="i05"></a>
### I05 Generation fencing for every operation

#### Task 7 Add the operation guard and stale delayed action test

**Files:**
- Modify `src/session.rs`
- Modify `src/main.rs`
- Modify `src/linux_sim.rs`
- Modify `src/x86sim.rs`
- Modify `research/x86sim/session.py`
- Modify `research/x86sim/test_session.py`
- Modify `rust-tests/session.rs`

- [ ] **Step 1 Write the stale delayed action test**

```rust
#[test]
fn delayed_action_cannot_run_after_generation_changes() {
    let root = tempfile::tempdir().unwrap();
    let authority = LeaseAuthority::for_test(root.path());
    let lease = authority.acquire(test_request()).unwrap();
    let operation = authority.begin_operation(&lease.fence, Operation::Input).unwrap();
    authority.expire_for_test(&lease.fence).unwrap();
    let replacement = authority.recover_abandoned(&lease.fence.session_id, "agent-b").unwrap();

    assert!(replacement.fence.generation > lease.fence.generation);
    assert!(matches!(operation.check(), Err(ref err) if matches!(err.downcast_ref::<LeaseError>(), Some(LeaseError::StaleGeneration))));
    assert!(matches!(
        authority.assert_current(&lease.fence, Operation::Input),
        Err(ref err) if matches!(err.downcast_ref::<LeaseError>(), Some(LeaseError::StaleGeneration))
    ));
}
```

- [ ] **Step 2 Run the test and verify there is no generation fence**

Run `cargo test --locked --offline --test session delayed_action_cannot_run_after_generation_changes`.

Expected result is a failure until stale handles are rejected after recovery.

- [ ] **Step 3 Implement pre and post side-effect checks**

```rust
pub fn begin_operation(
    &self,
    fence: &LeaseFence,
    operation: Operation,
) -> anyhow::Result<OperationGuard> {
    self.assert_current(fence, operation)?;
    Ok(OperationGuard { authority: self.clone(), fence: fence.clone(), operation })
}

impl OperationGuard {
    pub fn check(&self) -> anyhow::Result<SessionHandle> {
        self.authority.assert_current(&self.fence, self.operation)
    }
}
```

Derive `Copy` for the operation enum. Hold a per-lease dispatch permit from the final check through submission. Revocation blocks new permits and waits for admitted calls to end or be contained before returning the worker. Never hold the global registry lock across I/O. Simulate a pause between pre-check and submission, revoke the generation and verify zero late frames. Simulate a pause after submission and require an uncertain terminal result and no replay. Use the original owned channel for the Python child or pass a scoped proof by inherited descriptor. A standalone assertion on public labels cannot authorize a side effect.

Wrap every Rust backend action with `begin_operation` and call `check` immediately before the child spawn, ADB command, simulator command, input write, screenshot write, app install, app reset, endpoint publication and cleanup. `src/main.rs` requires fence arguments for `session renew`, `session drain`, `session cleanup` and `run --execute` attachments. `research/x86sim/session.py` calls the Rust binary with `session assert` before `start`, `install`, `launch`, `tap`, `swipe`, `type`, `key`, `openurl`, `screenshot`, `tree` and `stop`, then calls it again after each command returns.

```python
def fence_check(binary, fence, operation):
    result = subprocess.run(
        [binary, "session", "assert", "--session-id", fence.session_id,
         "--generation", str(fence.generation), "--owner-id", fence.owner_id,
         "--operation", operation],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, timeout=5, check=False)
    if result.returncode != 0:
        raise RuntimeError("stale or unavailable session")
```

The Python adapter never treats a successful child exit as proof that the lease stayed current. A delayed command that passes its first check but loses ownership while running fails its post-check and reports `stale_generation` without replaying or cleaning a replacement session.

- [ ] **Step 4 Run stale and operation coverage tests**

Run `cargo test --locked --offline --test session delayed_action_cannot_run_after_generation_changes`, `cargo test --locked --offline --test cli_bootstrap session_fence_rejects_stale_linux_sim_action`, and `python3 -B -m unittest discover -s research/x86sim -p 'test_session.py' -v`.

Expected result is a passing Rust stale-generation test, a passing fake Linux simulator test and a Python test showing that a delayed input is not replayed after the authority changes generation.

- [ ] **Step 5 Commit the generation fence**

Run `git add src/session.rs src/main.rs src/linux_sim.rs src/x86sim.rs rust-tests/session.rs research/x86sim/session.py research/x86sim/test_session.py && git commit -m "feat(session): fence delayed backend operations"`.

If rollback is needed, use a targeted revert of the recorded task revision. Do not run the rollback against a live simulator because the old adapters would not understand the new fence arguments.

<a id="i06"></a>
### I06 Metro, mock, reverse data and bundle identity isolation

#### Task 8 Bind development data to the lease and the declared app identity

**Files:**
- Modify `src/session.rs`
- Modify `scripts/dev_app.py`
- Modify `scripts/dev_session.py`
- Modify `scripts/redroid.py`
- Modify `scripts/session_data.py`
- Modify `fixtures/reactnative/metro.config.js`
- Modify `research/x86sim/mock-auth.sh`
- Modify `research/x86sim/session.py`
- Modify `research/x86sim/test_session.py`

- [ ] **Step 1 Write the isolation test**

```python
import unittest

class MockSessionIsolationTests(unittest.TestCase):
    def test_same_worktree_sessions_get_distinct_data_and_bundle_fences(self):
        first = self.authority.acquire(self.request("agent-a"))
        second = self.authority.acquire(self.request("agent-b"))
        first_roots = session_data.roots(first.root)
        second_roots = session_data.roots(second.root)
        self.assertNotEqual(first_roots.metro, second_roots.metro)
        self.assertNotEqual(first_roots.mock, second_roots.mock)
        self.assertNotEqual(first_roots.reverse, second_roots.reverse)
        with self.assertRaisesRegex(RuntimeError, "bundle identity"):
            session.assert_bundle_identity(
                first, expected="com.example.first.dev", observed="com.example.second.dev")
```

- [ ] **Step 2 Run the test and verify shared data is still possible**

Run `python3 -B -m unittest discover -s research/x86sim -p 'test_session.py' -v`.

Expected result is a failure until every server, cache, reverse manifest and app staging path is derived from the lease root.

- [ ] **Step 3 Implement the data roots and identity checks**

```python
def roots(lease_root: Path):
    base = lease_root.resolve(strict=True)
    names = {name: base / name for name in ("metro", "mock", "reverse", "app", "evidence")}
    for path in names.values():
        path.mkdir(mode=0o700, exist_ok=True)
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise StorageError("lease data root is not private")
    return types.SimpleNamespace(**names)

def assert_bundle_identity(lease, *, expected: str, observed: str):
    if expected != observed:
        raise RuntimeError("bundle identity differs from the session plan")
```

`scripts/dev_app.py` records the selected APK or app bundle digest, package or bundle ID, Metro endpoint and every reverse mapping in `reverse/mappings.json`. It reads existing `adb reverse --list` entries, uses `--no-rebind`, creates only absent mappings, and removes only the endpoint names recorded by this lease. `scripts/dev_session.py` and `scripts/redroid.py` pass the lease root into `SessionData` and reject a runtime or image identity that differs from the plan.

The React Native fixture uses a lease-specific Metro cache when set.

```javascript
const {getDefaultConfig, mergeConfig} = require('@react-native/metro-config');
const {FileStore} = require('metro-cache');
const config = getDefaultConfig(__dirname);
module.exports = mergeConfig(config, process.env.ASHNAZG_METRO_CACHE ? {
  cacheStores: [new FileStore({root: process.env.ASHNAZG_METRO_CACHE})],
} : {});
```

`research/x86sim/mock-auth.sh` stages the app and mock server below `mock/`, requests a listener port from the server with port zero, reads the server's actual ready endpoint, and stores only the endpoint and synthetic-data epoch in the lease receipt. The server and app bundle must carry the same `session_id` epoch. `research/x86sim/session.py` verifies the declared bundle ID before install and launch and refuses to operate if the installed bundle identity differs. No mock credential is placed in lease metadata or a CLI handle.

- [ ] **Step 4 Run development isolation tests**

Run `python3 -B -m unittest discover -s research/x86sim -p 'test_session.py' -v`, `python3 -B -m unittest discover -s tests -p 'test_dev_app.py' -v`, and `cargo test --locked --offline --test session run_plan_rejects_bundle_identity_mismatch`.

Expected result is passing tests for distinct Metro, mock and reverse roots, no-rebind reverse setup, bundle mismatch refusal and app identity validation before install.

- [ ] **Step 5 Commit development data isolation**

Run `git add src/session.rs scripts/dev_app.py scripts/dev_session.py scripts/redroid.py scripts/session_data.py fixtures/reactnative/metro.config.js research/x86sim/mock-auth.sh research/x86sim/session.py research/x86sim/test_session.py && git commit -m "feat(session): isolate development data and app identity"`.

If rollback is needed, use a targeted revert of the recorded task revision. Remove only the new lease-specific test roots after the rollback and retain any existing user data.

<a id="i07"></a>
### I07 Abandoned lease recovery

#### Task 9 Recover only an expired owner with a dead process binding

**Files:**
- Modify `src/session.rs`
- Modify `src/main.rs`
- Modify `src/linux_sim/owner.py`
- Modify `src/linux_sim/unit.rs`
- Modify `research/x86sim/session.py`
- Modify `research/x86sim/test_lifecycle.py`
- Modify `rust-tests/session.rs`

- [ ] **Step 1 Write active-owner and abandoned-owner tests**

```rust
#[test]
fn recovery_requires_expiry_and_dead_owner() {
    let root = tempfile::tempdir().unwrap();
    let authority = LeaseAuthority::for_test(root.path());
    let lease = authority.acquire(test_request()).unwrap();

    assert!(matches!(
        authority.recover_abandoned(&lease.fence.session_id, "agent-b"),
        Err(ref err) if matches!(err.downcast_ref::<LeaseError>(), Some(LeaseError::OwnerStillAlive))
    ));

    authority.expire_for_test(&lease.fence).unwrap();
    authority.mark_owner_dead_for_test(&lease.fence).unwrap();
    let recovered = authority.recover_abandoned(&lease.fence.session_id, "agent-b").unwrap();
    assert_eq!(recovered.fence.owner_id, "agent-b");
    assert!(recovered.fence.generation > lease.fence.generation);
}
```

- [ ] **Step 2 Run the recovery test and verify there is no safe adoption path**

Run `cargo test --locked --offline --test session recovery_requires_expiry_and_dead_owner`.

Expected result is a failure until recovery is a compare-and-swap under the authority lock.

- [ ] **Step 3 Implement recovery and backend drain checks**

```rust
pub fn recover_abandoned(&self, session_id: &str, new_owner_id: &str)
    -> anyhow::Result<SessionHandle> {
    let _lock = self.lock_exclusive()?;
    let mut record = self.read_record(session_id)?;
    ensure!(record.state != LeaseState::Released, "session is already released");
    ensure!(record.expires_at <= unix_now_ms(), "lease has not expired");
    ensure!(!owner_process_alive(&record.owner_binding)?, LeaseError::OwnerStillAlive);
    ensure!(backend_is_drained(&record)?, "owned backend is not drained");
    record.generation = record.generation.checked_add(1).context("generation overflow")?;
    ensure!(record.generation > 0, "generation must remain positive");
    record.owner_id = validate_owner_id(new_owner_id)?.to_owned();
    record.owner_binding = current_process_binding();
    record.expires_at = unix_now_ms() + 300_000;
    record.state = LeaseState::Active;
    self.write_record_atomically(&record)?;
    Ok(record.handle())
}
```

On Linux, `owner_binding` includes PID, `/proc/<pid>/stat` start time and the owned cgroup path. On macOS, it includes PID and process start time from `proc_pidinfo`. A reused PID never satisfies the binding. `linux_sim::unit` must report a drained cgroup before recovery. `owner.py` and `research/x86sim/session.py` must report an owned marker plus process identity and never adopt a path based only on a name. If drain or identity proof fails, recovery leaves the record and all data in place.

- [ ] **Step 4 Run recovery and lifecycle tests**

Run `cargo test --locked --offline --test session recovery_requires_expiry_and_dead_owner`, `python3 -B -m unittest discover -s research/x86sim -p 'test_lifecycle.py' -v`, and `cargo test --locked --offline --test cli_bootstrap linux_sim`.

Expected result is a passing dead-owner recovery test, a passing Python lifecycle fixture and a Linux simulator recovery suite that refuses an active owner and an unverified leftover.

- [ ] **Step 5 Commit abandoned lease recovery**

Run `git add src/session.rs src/main.rs src/linux_sim/owner.py src/linux_sim/unit.rs research/x86sim/session.py research/x86sim/test_lifecycle.py rust-tests/session.rs && git commit -m "feat(session): recover only proven abandoned leases"`.

If rollback is needed, use a targeted revert of the recorded task revision. If recovery was tested with a fake owner, reap that child before reverting. Do not delete a retained lease root as part of rollback.

<a id="i08"></a>
### I08 CLI owner, status, renew, drain and targeted cleanup

#### Task 10 Add the explicit session command surface

**Files:**
- Modify `src/main.rs`
- Modify `src/session.rs`
- Modify `src/linux_sim.rs`
- Modify `src/x86sim.rs`
- Create `rust-tests/session_cli.rs`
- Modify `Cargo.toml`

- [ ] **Step 1 Write the CLI contract test**

```rust
#[test]
fn session_cli_reports_status_and_rejects_stale_mutation() {
    let state = tempfile::tempdir().unwrap();
    let started = run_cli([
        "session", "start", "--worktree", state.path().to_str().unwrap(),
        "--owner-id", "agent-a", "--backend", "redroid", "--mode", "fresh",
        "--client-kind", "mcp", "--ttl-seconds", "300",
    ]);
    assert!(started.status.success());
    let handle: serde_json::Value = serde_json::from_slice(&started.stdout).unwrap();
    assert_eq!(handle["generation"], 1);
    assert_eq!(handle["mode"], "fresh");
    assert_eq!(handle["client_kind"], "mcp");
    assert!(handle.get("rpc_token").is_none());

    let status = run_cli([
        "session", "status", "--session-id", handle["session_id"].as_str().unwrap(),
    ]);
    assert!(status.status.success());
    let view: serde_json::Value = serde_json::from_slice(&status.stdout).unwrap();
    assert_eq!(view["owner_id"], "agent-a");
    assert_eq!(view["backend"], "redroid");

    let drain = run_cli([
        "session", "drain", "--session-id", handle["session_id"].as_str().unwrap(),
        "--generation", "99", "--owner-id", "agent-a",
    ]);
    assert!(!drain.status.success());
    assert!(String::from_utf8_lossy(&drain.stderr).contains("stale_generation"));
}
```

- [ ] **Step 2 Run the CLI test and verify the new verbs are absent**

Run `cargo test --locked --offline --test session_cli session_cli_reports_status_and_rejects_stale_mutation`.

Expected result is a Clap failure until the `session` command tree exists.

- [ ] **Step 3 Implement the exact command shape**

```text
ashnazg session start --worktree PATH --owner-id ID --backend BACKEND --mode fresh|retained|quickboot|pool|relaunch|reuse|interactive --client-kind mcp|cli|test --ttl-seconds N
ashnazg session status --session-id ID
ashnazg session renew --session-id ID --generation N --owner-id ID --ttl-seconds N
ashnazg session drain --session-id ID --generation N --owner-id ID
ashnazg session recover --session-id ID --owner-id ID
ashnazg session cleanup --session-id ID --generation N --owner-id ID --target credentials|app-data|process-group
ashnazg session assert --session-id ID --generation N --owner-id ID --operation NAME
ashnazg run --plan PATH
ashnazg run --execute PATH
```

`BACKEND` is a registered I65 engine ID. Use a temporary supervisor with an authenticated test client and an injected inert driver for the CLI tests. `session start` prints a safe projection of `SessionHandle` with `session_id`, `generation`, `owner_id`, `backend`, `mode`, `client_kind`, `expires_at` and endpoints. `status` returns only the I65 allowlist. `renew` requires the current fence and same owner binding. `drain` changes the state so new operations fail while existing operations finish under their own post-check. `cleanup` accepts a closed enum rather than an arbitrary path and calls the backend adapter only after `assert_current`. There is no `cleanup --all`, no implicit reset and no process-name cleanup.

`pool` mode is reserved for the warm worker plan. The pool calls `LeaseAuthority::authorize_pool` with the worker ID before checkout and before return. That method checks the same fence, pool mode, worker identity and active state. A worker never changes `owner_id` or generation by itself.

The `run --plan` path terminates at the offline explanation. Only `run --execute` admits a worker and publishes bound endpoints. On failure, drain its owned resources and join the cleanup before exit.

- [ ] **Step 4 Run the full CLI and library checks**

Run `cargo test --locked --offline --test session_cli`, `cargo test --locked --offline --test session`, `cargo test --locked --offline --test cli_bootstrap`, `cargo fmt --all -- --check`, `cargo clippy --all-targets --locked --offline -- -D warnings`, and `git diff --check`.

Expected result is all session and existing lifecycle tests passing, formatting clean, Clippy clean and no whitespace errors. The test suite must use temporary fake backends only. It must not boot a device, start a VM, contact an app server or access a live credential.

- [ ] **Step 5 Commit the command surface**

Run `git add src/main.rs src/session.rs src/linux_sim.rs src/x86sim.rs rust-tests/session_cli.rs Cargo.toml Cargo.lock && git commit -m "feat(session): add explicit lease lifecycle CLI"`.

If rollback is needed, use a targeted revert of the recorded task revision. Before rollback, run `ashnazg session drain` on every fixture lease and verify `status` reports no active child. Never use rollback as a reason to remove a user-selected state root.

## Delivery order and dependencies

Start with the I02 authority, then finish I01 offline routing once I27 and I33 are available. Implement I03 before backend startup work because the endpoint fields in the handle must be actual bound addresses. Implement I04 before any reset or cleanup path. Implement I05 before exposing delayed operations. Implement I06 after the fence is stable because Metro, mock, reverse mappings and app bundles need the same session epoch. Implement I07 after process bindings and drain are available. Implement I08 last so the CLI cannot expose a partial lifecycle.

The offline doctor has no lease. A live Android backend in [android.md](android.md) must call `assert_current`, bind or report its actual ADB and agent endpoints, and return its runtime and API identity. The warm worker pool in [pool.md](pool.md) must retain one `SessionHandle` per worker and call `authorize_pool` before checkout and return. [controls.md](controls.md) must use `OperationGuard` for input, install, screenshot, log and shutdown. [scheduler.md](scheduler.md) must renew before expiry and drain on cancellation. [evidence.md](evidence.md) must record session ID, generation, owner ID, backend, mode, client kind, endpoint names and safe identities without secrets. [experience.md](experience.md) must render the I01 explanation and safe status output. [ios.md](ios.md) must consume the Swift and Linux endpoint publication contract described in I03.

No live devices, VMs, simulators, app servers, network downloads or credential files are part of this implementation slice. Acceptance against real backends belongs to the evidence plan after these fixture and adapter tests pass.
