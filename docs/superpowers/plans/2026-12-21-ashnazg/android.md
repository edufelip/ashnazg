# Ashnazg Android Improvements Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a capability-gated Android backend and an evidence ladder for I25 through I40 without weakening the existing MCP, CLI, APK, or fixture safety contracts.

**Architecture:** A typed Android backend owns four narrow interfaces for lifecycle, installation, UI, and observations. A router selects a backend from an explicit execution gate and a versioned capability descriptor. The Google Android CLI apksim adapter is a trusted local app-scoped driver that uses `control.sock` and `dump-views` and never installs a guest APK. Python tools create offline APK, bundle, service, AVD, fixture, and compatibility receipts around the same interface.

**Tech Stack:** Rust 2024 with Tokio, serde, RMCP, and existing bounded APK parsers. Python 3 standard library and unittest for offline tools. Java 17, Gradle 8.11.1, Android Gradle Plugin 8.9.1, Android SDK 35, adb, and pinned open-source apksim sources.

---

[Program](../2026-12-21-ashnazg.md) · [Integration order](backlog.md)

**Start with I33 and I26.** The numbered chapters group related mechanisms. Land `src/android/mod.rs`, the export from `src/lib.rs` and the doctor test target in I33, then extend the module for I26. Register each additional `rust-tests/*.rs` target by name and path in `Cargo.toml` in the change that adds it. Finish I27 and I28 before considering I25. The host engine trial is optional. A missing engine must leave the rest of the program runnable.

## Scope and ownership

This plan owns the Android backend, Android-only tools, fixtures, tests, and Android compatibility records. It does not edit the sibling plans or their owned files.

The session authority in `sessions.md` supplies an opaque lease with `session_id` as a string, `generation` as a `u64`, `owner_id`, `backend`, `mode`, and `expires_at`. This plan consumes that lease through a narrow reference and does not redefine it. `ashnazg run --plan` and actual launch remain in the parent plan. Guest action policy remains in `controls.md`. Evidence receipt aggregation remains in `evidence.md`. iOS remains in `ios.md`.

No task in this plan runs a device, changes a host AVD, fetches a repository, or starts a real app while the plan is being implemented. Device and network commands below are acceptance commands for an approved execution phase. Every real run requires an identified session, a private output directory and the I28 gate. Select a specific serial for ADB. Use a separate named instance for host APKSim.

## Backend interface shape

This shape must appear in the first implementation change so MCP and CLI do not grow separate Android semantics.

```rust
pub type AndroidFuture<'a, T> = std::pin::Pin<Box<
    dyn std::future::Future<Output = Result<T, AndroidError>> + Send + 'a,
>>;

#[derive(Clone, Debug, Eq, PartialEq, serde::Serialize)]
pub struct BackendDescriptor {
    pub backend_id: String,
    pub host_id: String,
    pub build_source_sha: String,
    pub backend_version: String,
    pub mode: BackendMode,
    pub capabilities: BackendCapabilities,
}

pub trait AndroidLifecycle: Send + Sync {
    fn probe<'a>(&'a self, request: ProbeRequest) -> AndroidFuture<'a, ProbeResult>;
    fn start<'a>(&'a self, lease: &'a SessionLease, request: StartRequest)
        -> AndroidFuture<'a, StartedAndroid>;
    fn stop<'a>(&'a self, session: StartedAndroid) -> AndroidFuture<'a, StopReceipt>;
}

pub trait AndroidInstaller: Send + Sync {
    fn capacity<'a>(&'a self, session: &'a StartedAndroid)
        -> AndroidFuture<'a, InstallCapacity>;
    fn install<'a>(&'a self, session: &'a StartedAndroid, request: InstallRequest)
        -> AndroidFuture<'a, InstallReceipt>;
}

pub trait AndroidUi: Send + Sync {
    fn snapshot<'a>(&'a self, session: &'a StartedAndroid, request: SnapshotRequest)
        -> AndroidFuture<'a, UiSnapshot>;
    fn act<'a>(&'a self, session: &'a StartedAndroid, request: UiActRequest)
        -> AndroidFuture<'a, UiActResult>;
    fn screenshot<'a>(&'a self, session: &'a StartedAndroid, request: ScreenshotRequest)
        -> AndroidFuture<'a, ScreenshotReceipt>;
}

pub trait AndroidObservations: Send + Sync {
    fn logs<'a>(&'a self, session: &'a StartedAndroid, request: LogsRequest)
        -> AndroidFuture<'a, LogBatch>;
    fn receipt<'a>(&'a self, session: &'a StartedAndroid)
        -> AndroidFuture<'a, BackendReceipt>;
}

pub trait AndroidBackend: Send + Sync {
    fn descriptor(&self) -> &BackendDescriptor;
    fn lifecycle(&self) -> &dyn AndroidLifecycle;
    fn installer(&self) -> &dyn AndroidInstaller;
    fn ui(&self) -> &dyn AndroidUi;
    fn observations(&self) -> &dyn AndroidObservations;
}
```

Use `SessionHandle` from I02 as the opaque `SessionLease` here. Preserve the private owner channel separately. `StartedAndroid` contains the opaque lease reference, the descriptor identity, and the backend's private handle. `AndroidBackend` implementations must not expose a raw socket, process ID, token, ADB command, or guest APK path through these interfaces. The existing `GuestClient` adapter and `HostConfig` remain available as the compatibility backend until the router is qualified. The execution gate is trusted only when the session authority returns a local attestation for that backend and owner. An offline plan file supplies intent and a plan digest only. It never proves local trust.

## Shared delivery rules

- Use `cargo test --locked`, `cargo fmt --check`, and `cargo clippy --all-targets --locked -- -D warnings` for Rust changes.
- Use `python3 -B -m unittest discover -s tests -p 'test_android_*.py' -v` for Android Python tools.
- Use `make android-quality` and `make framework-fixtures` only during the approved build phase.
- A failed real run is retained as `status: failed` or `status: blocked`. It is never converted to zero latency, an empty observation, or a successful compatibility row.
- Rollback means recording the task commit SHA, reverting only that recorded SHA with a targeted revert of the verified task revision, and retaining its failed receipt and source hash for diagnosis. Do not reset the branch or delete evidence.

<a id="i25"></a>
## Task 1 I25

### Add the trusted local Google Android CLI apksim driver

**Files:**
- Create `src/android/mod.rs`
- Create `src/android/apksim.rs`
- Create `src/android/apksim_probe.rs`
- Create `rust-tests/apksim.rs`
- Modify `src/lib.rs` to register `pub mod android`
- Create `docs/android-apksim.md`

- [ ] **Step 1: Write the failing app-scope and command-contract tests**

```rust
#[test]
fn socket_is_private_and_scoped_to_one_package() {
    let home = tempfile::tempdir().unwrap();
    let instance = "com.example.meer-synthetic01".to_owned();
    let config = ApksimConfig::new(home.path(), "com.example.meer", &instance, PathBuf::from("android"))
        .unwrap();
    assert_eq!(config.socket_path(), home.path().join(".apksim/run").join(&instance).join("control.sock"));
    assert!(config.socket_path().starts_with(home.path()));
    assert!(config.socket_path().to_string_lossy().contains(&instance));
}

#[test]
fn invocation_requests_dump_views_for_the_selected_app() {
    let invocation = ApksimInvocation::dump_views(
        PathBuf::from("android"),
        "com.example.meer".into(),
        "com.example.meer-test-01".into(),
        PathBuf::from("/tmp/home/.apksim/run/com.example.meer-test-01/control.sock"),
    );
    assert_eq!(invocation.package, "com.example.meer");
    assert_eq!(invocation.operation, ApksimOperation::DumpViews);
    assert!(invocation.socket.ends_with("control.sock"));
}
```

Run `cargo test --locked --test apksim socket_is_private_and_scoped_to_one_package -- --exact`. Expected result before implementation is a compile failure because `ashnazg::android` and `ApksimConfig` do not exist.

- [ ] **Step 2: Implement the app-scoped process and socket model**

```rust
pub struct ApksimConfig {
    home: PathBuf,
    package: String,
    instance: String,
    executable: PathBuf,
}

impl ApksimConfig {
    pub fn new(home: &Path, package: &str, instance: &str, executable: PathBuf) -> anyhow::Result<Self> {
        if package.is_empty() || package.split('.').any(|part| part.is_empty()) {
            anyhow::bail!("invalid app package");
        }
        if instance.is_empty() || !instance.starts_with(package) || instance.contains('/') {
            anyhow::bail!("invalid apksim instance");
        }
        let home = home.to_path_buf();
        std::fs::create_dir_all(home.join(".apksim/run").join(instance))?;
        Ok(Self { home, package: package.to_owned(), instance: instance.to_owned(), executable })
    }

    pub fn socket_path(&self) -> PathBuf {
        self.home.join(".apksim/run").join(&self.instance).join("control.sock")
    }
}

pub struct ApksimInvocation {
    pub executable: PathBuf,
    pub package: String,
    pub instance: String,
    pub socket: PathBuf,
    pub operation: ApksimOperation,
}

impl ApksimInvocation {
    pub fn dump_views(executable: PathBuf, package: String, instance: String, socket: PathBuf) -> Self {
        Self { executable, package, instance, socket, operation: ApksimOperation::DumpViews }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ApksimOperation { DumpViews }
```

The adapter must create the socket parent with mode `0700`, accept only the socket returned by the pinned CLI, and set the socket file mode to `0600` before the first request. The view-dump operation receives one package identity and one instance-scoped socket. Only the separately authorized launch operation may receive the pinned application APK. Never install the Ashnazg guest agent in an app-only engine.

- [ ] **Step 3: Pin and probe the Callstack source before starting a session**

Pin `callstack/agent-device` at commit `47229b56a1f1746c5a3a29f462f2d549e6f81fa` in `docs/android-apksim.md`. This is the Google Android CLI surface `android apksim --` with `ANDROID_CLI_APKSIM=1`, not the independent aglose project. The adapter must pass one explicit unique `--instance` that contains the selected package and run identity. The observed socket is `<private HOME>/.apksim/run/<instance>/control.sock`. Check the locally approved executable path and provenance before invoking it. Then probe the version and advertised capabilities. Confirm instance scoping from the CLI and verify `dump-views` against the actual instance protocol. Treat the version and help strings below as synthetic fixtures. A missing CLI help keyword by itself is inconclusive when a command belongs to the socket protocol. The source audit records the exact argv spelling in the document and freezes it in `ApksimInvocation::argv()`.

```rust
#[test]
fn probe_rejects_version_or_command_surface_drift() {
    let ok = ProbeOutput { version: "android apksim 0.1.0".into(), help: "--instance dump-views control.sock".into() };
    assert!(validate_probe(&ok, "android apksim 0.1.0").is_ok());
    let wrong = ProbeOutput { version: "android apksim 0.2.0".into(), help: ok.help.clone() };
    assert!(validate_probe(&wrong, "android apksim 0.1.0").is_err());
    let missing = ProbeOutput { version: ok.version, help: "--instance".into() };
    assert!(validate_probe(&missing, "android apksim 0.1.0").is_err());
}
```

Run `cargo test --locked --test apksim probe_rejects_version_or_command_surface_drift -- --exact`. Expected result is PASS after the probe validator exists. A candidate probe to verify against the installed CLI is `ANDROID_CLI_APKSIM=1 android apksim -- --version && ANDROID_CLI_APKSIM=1 android apksim -- --help`, but it is deferred to the approved execution phase.

- [ ] **Step 4: Add the `dump-views` transport and fail closed on guest APK behavior**

The transport reads bounded JSON from the instance-scoped socket and maps it to `UiSnapshot`. It rejects an absent socket, a socket outside `<private HOME>/.apksim/run/<instance>`, an unbounded frame, malformed JSON, and a response whose package differs from the selected package. A fake view-dump runner test records argv and asserts that no argument ends in `.apk`, no argument contains `adb install`, and no environment value contains a guest token. The driver uses the CLI's app-scoped instance rather than a guest APK or a standalone `apksim` executable.

```rust
#[test]
fn trusted_driver_never_constructs_guest_apk_install_commands() {
    let invocation = ApksimInvocation::dump_views(
        PathBuf::from("android"), "com.example.meer".into(), "com.example.meer-test-01".into(),
        PathBuf::from("/tmp/home/.apksim/run/com.example.meer-test-01/control.sock"),
    );
    let argv = invocation.argv();
    assert!(argv.iter().all(|arg| !arg.ends_with(".apk")));
    assert!(argv.windows(2).all(|pair| pair != ["adb", "install"]));
}
```

- [ ] **Step 5: Test the complete instance lifecycle before enabling the driver**

Resolve the installed CLI launch, tap, screenshot and stop operations from its version-specific help and the pinned reference. Add a fake instance with a temporary HOME and captured invocation records. Require exactly one pinned app argument at launch, no separate guest agent, a unique instance name, a bounded readiness wait and verified owner cleanup on cancellation. Run the counter flow through tree → dispatch once → fresh tree → fresh frame. Validate the counter’s semantic and pixel values against the full Android reference. Repeat with a second instance of the same package, then stop one. Verify the other remains responsive. Missing pixels, socket drift or a nonfunctional input path must leave eligibility disabled. An unsupported CLI cannot be repaired by silently substituting the JVM backend.

- [ ] **Step 6: Verify and commit the driver**

Run `cargo fmt --check`, `cargo test --locked --test apksim`, and `cargo clippy --all-targets --locked -- -D warnings`. Expected result is a green offline unit suite with no device process started. Commit with `feat(android): add app-scoped apksim driver`. If the pinned binary fails its probe in acceptance, record the mismatch and revert the recorded task SHA with a targeted revert. Do not substitute another backend or install a guest APK.

<a id="i26"></a>
## Task 2 I26

### Split lifecycle, installation, UI, and observation interfaces

**Files:**
- Create `src/android/backend.rs`
- Create `src/android/lifecycle.rs`
- Create `src/android/install.rs`
- Create `src/android/ui.rs`
- Create `src/android/observations.rs`
- Modify `src/mcp.rs`
- Modify `src/main.rs`
- Modify `src/lib.rs`
- Create `rust-tests/android_backend.rs`
- Modify `Cargo.toml` to register every new `rust-tests/*.rs` target explicitly

- [ ] **Step 1: Write a fake-backend contract test before moving routing**

```rust
#[tokio::test]
async fn mcp_and_cli_adapters_use_the_same_backend_operations() {
    let backend = FakeBackend::new("fake", BackendMode::ExternalGuest);
    let session = backend.start_for_test().await.unwrap();
    let snapshot = backend.ui().snapshot(&session, SnapshotRequest::default()).await.unwrap();
    let cli_snapshot = backend.cli_snapshot(&session).await.unwrap();
    assert_eq!(snapshot.snapshot_id, cli_snapshot.snapshot_id);
    assert_eq!(backend.calls(), ["probe", "start", "snapshot", "snapshot"]);
}
```

Run `cargo test --locked --test android_backend mcp_and_cli_adapters_use_the_same_backend_operations -- --exact`. Expected result is a compile failure because the split modules and fake backend do not exist.

- [ ] **Step 2: Define the four typed interfaces and shared request types**

Put the types from the interface section in `src/android/backend.rs`. Define `SnapshotRequest`, `UiActRequest`, `ScreenshotRequest`, `LogsRequest`, `InstallRequest`, `ProbeRequest`, `StartRequest`, `StartedAndroid`, and typed receipts in the focused modules. Every request carries a `CancellationToken` or a child token created by the caller. `AndroidUi::act` must reuse `validate_ui_act` before dispatch. `AndroidInstaller` must reuse the existing bounded file validation in `src/native_install.rs` when its backend uses the native upload path.

```rust
pub struct AndroidBackendSet {
    pub lifecycle: std::sync::Arc<dyn AndroidLifecycle>,
    pub installer: std::sync::Arc<dyn AndroidInstaller>,
    pub ui: std::sync::Arc<dyn AndroidUi>,
    pub observations: std::sync::Arc<dyn AndroidObservations>,
    pub descriptor: BackendDescriptor,
}

impl AndroidBackendSet {
    pub fn descriptor(&self) -> &BackendDescriptor { &self.descriptor }
}
```

- [ ] **Step 3: Wrap the existing external backend without changing its wire schema**

Implement `ExternalGuestBackend` with `GuestClient` for UI and observations and the existing `app_install` path for installation. Keep the current five MCP tool names, typed schemas, error sanitization, serial request behavior, and screenshot signature checks. The CLI `rpc` and `install` commands call the same trait methods instead of reaching into `HostConfig` directly.

```rust
impl AndroidUi for ExternalGuestUi {
    fn snapshot<'a>(&'a self, session: &'a StartedAndroid, request: SnapshotRequest)
        -> AndroidFuture<'a, UiSnapshot> {
        Box::pin(async move {
            session.guest.call("ui_snapshot", serde_json::json!({
                "includeInvisible": request.include_invisible,
            })).await.map(UiSnapshot::from_value).map_err(AndroidError::from)
        })
    }
}
```

- [ ] **Step 4: Route MCP and CLI through one backend set**

Replace the direct `NativeProvider` and `HostConfig` operation branches in `src/mcp.rs` with an `AndroidBackendSet` provider. Keep native startup and lifecycle ownership in the existing session owner seam. `main.rs` builds the same backend set for `rpc`, `install`, and MCP. No JSON field may be added to the public tool schemas in this task.

- [ ] **Step 5: Verify and commit the seam**

Register each new target with explicit `[[test]]` entries before running the suite

```toml
[[test]]
name = "android_backend"
path = "rust-tests/android_backend.rs"

[[test]]
name = "android_routing"
path = "rust-tests/android_routing.rs"
```

Repeat the same explicit form for `apksim`, `apk_doctor`, and `android_install_capacity`. Run `cargo fmt --check`, `cargo test --locked --test android_backend --test contract`, and `cargo clippy --all-targets --locked -- -D warnings`. Expected result is the existing MCP contract plus the fake-backend test passing. Commit with `refactor(android): split backend interfaces`. If the old external contract changes, record the task SHA, revert it with a targeted revert of the verified task revision, and restore the direct adapter until the typed conversion preserves every existing field.

<a id="i27"></a>
<a id="i28"></a>
## Task 3 I27 and I28

### Add capability descriptors, deterministic routing, and an explicit execution gate

**Files:**
- Create `src/android/routing.rs`
- Create `src/android/gate.rs`
- Modify `src/android/backend.rs`
- Modify `src/main.rs`
- Modify `src/mcp.rs`
- Create `rust-tests/android_routing.rs`
- Create `docs/android-routing.md`

- [ ] **Step 1: Write the routing matrix and gate tests**

```rust
#[test]
fn routing_requires_host_build_version_mode_and_capability_match() {
    let registry = Registry::from([external(), trusted_apksim()]);
    let gate = ExecutionGate::attested(Attestation::local("google-apksim", "owner-1", "session-1"), "meer", "google-apksim", ActionKind::Snapshot);
    assert_eq!(registry.route(&gate, &host("google-apksim"), ActionKind::Snapshot).unwrap().backend_id(), "google-apksim");
    assert!(registry.route(&gate, &host("wrong"), ActionKind::Snapshot).is_err());
    assert!(registry.route(&gate, &host("google-apksim"), ActionKind::Install).is_err());
}

#[test]
fn missing_or_expired_gate_never_starts_a_process() {
    let gate = ExecutionGate::expired(Attestation::local("google-apksim", "owner-1", "session-1"), "meer", "google-apksim");
    assert!(gate.authorize(ActionKind::Install, "meer", "google-apksim").is_err());
    assert!(gate.authorize(ActionKind::Snapshot, "meer", "google-apksim").is_err());
}
```

Run `cargo test --locked --test android_routing`. Expected result before implementation is a compile failure. The router must not use `ASHNAZG_TOKEN`, an ambient boolean, or a default backend as an execution approval.

- [ ] **Step 2: Implement the descriptor and route matrix**

```rust
#[derive(Clone, Debug, Eq, PartialEq, serde::Serialize)]
pub struct BackendCapabilities {
    pub lifecycle: bool,
    pub install: bool,
    pub ui_snapshot: bool,
    pub ui_act: bool,
    pub screenshot: bool,
    pub logs: bool,
    pub max_apk_bytes: u64,
}

pub fn route(registry: &Registry, gate: &ExecutionGate, requested: &RouteRequest)
    -> Result<BackendHandle, RouteError> {
    gate.authorize(requested.action, &requested.package, &requested.backend_id)?;
    let candidate = registry.exact(&requested.backend_id)?;
    candidate.descriptor().require_host(&requested.host_id)?;
    candidate.descriptor().require_build(&requested.build_source_sha)?;
    candidate.descriptor().require_mode(requested.mode)?;
    candidate.descriptor().require_capability(requested.action)?;
    Ok(candidate)
}
```

The descriptor records host identity, build source SHA, backend version, mode, and every capability. A version or host mismatch is a hard error. An unknown engine version is marked `experimental` and every unsupported operation returns the engine, capability, and reason. It is never silently routed as a supported backend. There is no fallback after a process or installation starts.

- [ ] **Step 3: Implement the explicit gate boundary**

`ExecutionGate` is constructed from a session-authority local attestation plus the parent plan digest. The attestation binds owner ID, opaque session ID, backend ID, local process/socket identity, and a `std::time::Instant` expiry. The offline plan digest is an audit field and never creates trust. Read-only offline doctor and bundle inspection do not need a gate. Device probes, process launch, installation, UI mutation, and log collection for a live session do need it. A gate mismatch returns a fixed error that contains no token, path, or raw plan text. Remote sessions and untrusted artifacts fail before process creation.

```rust
pub fn authorize(&self, action: ActionKind, package: &str, backend_id: &str)
    -> Result<(), GateError> {
    if self.expires_at <= std::time::Instant::now() { return Err(GateError::Expired); }
    if self.package != package || self.backend_id != backend_id || !self.actions.contains(&action) {
        return Err(GateError::ScopeMismatch);
    }
    Ok(())
}
```

- [ ] **Step 4: Expose routing metadata without exposing secrets**

Add a `backend_descriptor` observation to private receipts, not to the public five-tool schema. Redact socket paths, tokens, ADB command lines, and signed URLs. Preserve the existing public error mapping in `mcp.rs`.

- [ ] **Step 5: Verify and commit the routing boundary**

Run `cargo fmt --check`, `cargo test --locked --test android_routing --test android_backend --test contract`, and `cargo clippy --all-targets --locked -- -D warnings`. Expected result is a green matrix with no fake process start when the gate is absent. Commit with `feat(android): gate capability based backend routing`. If any command can launch without a valid gate, record the task SHA, revert it with a targeted revert of the verified task revision, and remove that command path before continuing.

<a id="i29"></a>
## Task 4 I29

### Isolate the aglose apksim JVM experiment

**Files:**
- Create `research/apksim-aglose/README.md`
- Create `research/apksim-aglose/experiment.json`
- Create `scripts/aglose_apksim_experiment.py`
- Create `tests/test_android_aglose_apksim.py`

- [ ] **Step 1: Define the experiment receipt and fake-runner tests**

```python
class AgloseExperimentTests(unittest.TestCase):
    def test_receipt_marks_aglose_as_experiment_only(self):
        with tempfile.TemporaryDirectory() as directory:
            receipt = run_experiment(Path(directory), runner=lambda command: (0, "aglose-apksim 0.1\n"))
        self.assertEqual(receipt["status"], "passed")
        self.assertEqual(receipt["backend"], "aglose-apksim")
        self.assertFalse(receipt["production_route"])
        self.assertEqual(receipt["source_commit"], "ecef6887e70aec5956236e31c6fa78b61a5208f5")
```

Run `python3 -B -m unittest discover -s tests -p 'test_android_aglose_apksim.py' -v`. Expected result before implementation is an import failure.

- [ ] **Step 2: Pin the JVM source and keep it out of production routing**

Pin `aglose/apksim` at `ecef6887e70aec5956236e31c6fa78b61a5208f5` in `research/apksim-aglose/README.md`. Require explicit host execution approval for the selected local artifact and source under I28. The experiment wrapper accepts a source directory and a fixture APK, runs the pinned Gradle/JVM entry point, records version output, command exit, elapsed time, and the returned view tree, and writes only to its private experiment directory. It must never register with `Registry`, mutate `BackendCapabilities`, or be selected by `ExecutionGate`.

```python
def experiment_descriptor() -> dict[str, object]:
    return {
        "backend": "aglose-apksim",
        "source_commit": "ecef6887e70aec5956236e31c6fa78b61a5208f5",
        "production_route": False,
        "purpose": "research",
    }
```

- [ ] **Step 3: Verify the same fixture input without claiming parity**

Run the same pinned Native fixture workload and the same host identity used by I25 through the experiment if the pinned source builds. Record the host CPU, OS, JVM, Android API, fixture APK hash, and source commit in both receipts. Record a blocked receipt when the JVM, Android SDK, or source build is unavailable. Start by comparing schema and package selection. If the mock counter can run, apply the I25 assertion sequence and E2 evidence checks. Time only matched independent trials under E3, including startup and teardown. A missing assertion or unsupported operation blocks comparison. Never project a fixture result onto a full product. The experiment remains independent even when its output looks similar.

- [ ] **Step 4: Verify and commit the isolated experiment**

Run `python3 -B -m unittest discover -s tests -p 'test_android_aglose_apksim.py' -v` and `git diff --check`. Commit with `research(android): isolate aglose apksim trial`. If the experiment changes production routing or writes outside its output directory, record the task SHA, revert it with a targeted revert of the verified task revision, and leave the experiment blocked.

<a id="i30"></a>
## Task 5 I30

### Establish a strong read-only AVD Quick Boot baseline

**Files:**
- Create `scripts/avd_baseline.py`
- Create `tests/test_android_avd_baseline.py`
- Create `docs/android-avd-baseline.md`

- [ ] **Step 1: Write offline parsing tests**

```python
class AvdBaselineTests(unittest.TestCase):
    def test_baseline_receipt_distinguishes_cold_and_quick_boot(self):
        cold = parse_emulator_log("boot completed\nmode cold\n")
        quick = parse_emulator_log("boot completed\nmode quick_boot\n")
        self.assertEqual(cold["boot_mode"], "cold")
        self.assertEqual(quick["boot_mode"], "quick_boot")
        self.assertFalse(cold["source_mutated"])
        self.assertFalse(quick["source_mutated"])
```

Run `python3 -B -m unittest discover -s tests -p 'test_android_avd_baseline.py' -v`. Expected result before implementation is an import failure.

- [ ] **Step 2: Snapshot the source AVD without writing it**

The tool records the resolved AVD directory, `config.ini` hash, system image path and hash, API, ABI, RAM, GPU mode, renderer, and the snapshot inventory returned by the emulator. It refuses a source path that is not a regular owned AVD directory. Cold runs use `emulator -avd <name> -read-only -no-snapshot-load -no-window -no-audio -no-boot-anim`. Quick Boot runs select the actual snapshot identity returned by inventory and use `emulator -avd <name> -read-only -snapshot <inventoried-name>`. The source template is never opened writable and `quickboot` is not assumed to exist.

```python
def launch_args(avd: str, mode: str, snapshot_name: str | None) -> list[str]:
    common = ["-avd", avd, "-read-only", "-no-window", "-no-audio", "-no-boot-anim"]
    if mode == "cold":
        return common + ["-no-snapshot-load"]
    if not snapshot_name:
        raise ValueError("no inventoried snapshot for quick boot")
    return common + ["-snapshot", snapshot_name]
```

- [ ] **Step 3: Require readiness and retain incomplete runs**

Wait for `sys.boot_completed`, package manager readiness, and the selected serial before writing `status: passed`. Record `boot_started_at`, `boot_ready_at`, snapshot name, emulator version, and all exit codes. If Quick Boot cannot load or the source directory changes, write `status: blocked` and a reason. Never substitute a cold result for a missing Quick Boot result.

Run the same read-only baseline once with one instance and once with four instances. Allocate distinct console, ADB, and gRPC ports from the parent session authority. Record restore time, per-instance process and cgroup memory, host file writes, and post-stop leakage. A four-instance run is complete only when all four inventoried snapshots reach readiness and every owned process, port, and temporary copy is drained. One healthy instance does not satisfy the four-instance row.

- [ ] **Step 4: Verify and commit the baseline tool**

Run `python3 -B -m unittest discover -s tests -p 'test_android_avd_baseline.py' -v` and `git diff --check`. Commit with `test(android): record read only avd baseline`. If a real run mutates the configured AVD, stop, record the task SHA, revert it with a targeted revert of the verified task revision, retain the mutation diagnostic, and do not use that run as a baseline.

<a id="i33"></a>
## Task 6 I33

### Add an offline APK doctor

**Files:**
- Create `src/android/apk_doctor.rs`
- Modify `src/android/mod.rs`
- Modify `src/main.rs` with an `apk-doctor` command
- Modify `src/apk_manifest.rs` and `src/axml_package.rs` to expose the bounded inspection path, keeping legacy limits intact
- Create `rust-tests/apk_doctor.rs`
- Create `docs/android-apk-doctor.md`

- [ ] **Step 1: Write the parser and no-side-effect tests**

```rust
#[test]
fn doctor_reports_manifest_package_abis_and_launchers_without_adb() {
    let apk = fixture_apk(include_bytes!("../rust-tests/fixtures/apk-manifests/native.axml"), &["arm64-v8a"]);
    let report = diagnose(&apk, 128 * 1024 * 1024).unwrap();
    assert_eq!(report.package, "dev.ashnazg.fixture");
    assert_eq!(report.abis, ["arm64-v8a"]);
    assert_eq!(report.execution, "offline");
}

#[test]
fn doctor_rejects_bad_zip_before_running_a_tool() {
    let error = diagnose(Path::new("not-an-apk"), 128 * 1024 * 1024).unwrap_err();
    assert_eq!(error.to_string(), "APK doctor could not read APK");
}

#[test]
fn doctor_diagnoses_a_valid_apk_over_the_native_limit() {
    const CAP: u64 = 128 * 1024 * 1024;
    let apk = valid_padded_fixture(CAP + 1);
    let report = diagnose(apk.path(), CAP).unwrap();
    assert_eq!(report.bytes, CAP + 1);
    assert_eq!(report.package, "dev.ashnazg.fixture");
    assert!(!report.within_native_limit);
    assert_eq!(report.native_limit_bytes, CAP);
}
```

Run `cargo test --locked --test apk_doctor`. Expected result before implementation is a compile failure. The test must not set `ANDROID_SERIAL`, call adb, or spawn `aapt`.

- [ ] **Step 2: Reuse bounded manifest and package parsing**

Construct `valid_padded_fixture` as a valid ZIP with the existing native AXML and a stored padding entry before the directory. Do not append zeros after the directory. Test exactly 128 MiB, 128 MiB + 1 byte, a valid four-ABI archive above 300 MiB, malformed input and the hard inspection bound. Include a replacement-during-read test. Verify the existing installer still rejects oversized inputs.

Open a no-follow descriptor once and reuse the bounds, deadline, cancellation, ZIP directory and identity checks in `src/apk_manifest.rs`. Pass the inspection bound separately from the legacy native limit. Keep the existing `infer_package` entry point capped at 128 MiB. For offline inspection propose a 512 MiB file bound and independently cap entry count, decoded manifest size and time. Stream the file digest and read bounded ZIP metadata, manifest and native entry names without extracting the APK. Reject symlinks, directories, duplicate members, encrypted manifests and malformed AXML. Recheck identity before returning. Decode version, SDK levels, launcher, debuggable flag, required features, library ABIs and sizes. Mark unresolved resource references unknown. Report `within_native_limit` independently from structural success. A 302 MiB APK should yield facts and a native size refusal.

```rust
#[derive(Debug, serde::Serialize)]
pub struct ApkDoctorReport {
    pub schema_version: u8,
    pub execution: &'static str,
    pub sha256: String,
    pub bytes: u64,
    pub package: String,
    pub version_name: Option<String>,
    pub version_code: Option<u64>,
    pub min_sdk: Option<u32>,
    pub target_sdk: Option<u32>,
    pub launchers: Vec<String>,
    pub abis: Vec<String>,
    pub native_libs: Vec<NativeLibReport>,
    pub native_limit_bytes: u64,
    pub within_native_limit: bool,
    pub debuggable: Option<bool>,
    pub required_features: Vec<String>,
    pub warnings: Vec<String>,
}

pub fn diagnose(path: &Path, native_limit_bytes: u64) -> anyhow::Result<ApkDoctorReport> {
    let file = open_regular_nofollow(path)
        .map_err(|_| anyhow::anyhow!("APK doctor could not read APK"))?;
    let mut report = inspect_bounded_apk(&file, 512 * 1024 * 1024)?;
    report.native_limit_bytes = native_limit_bytes;
    report.within_native_limit = report.bytes <= native_limit_bytes;
    Ok(report)
}
```

- [ ] **Step 3: Add the offline CLI contract**

`ashnazg apk-doctor --json <APK>` prints deterministic JSON to stdout and diagnostics to stderr. It never installs, launches, contacts a repository, or reads `ANDROID_SERIAL`. Exit `0` means the APK is structurally diagnosed. Exit `2` means the file is unavailable or malformed. The report says `execution: offline` so it cannot be confused with a device result.

- [ ] **Step 4: Verify and commit the doctor**

Run `cargo fmt --check`, `cargo test --locked --test apk_doctor`, and `cargo clippy --all-targets --locked -- -D warnings`. Commit with `feat(android): add offline apk doctor`. If a doctor invocation reaches adb or network, record the task SHA, revert it with a targeted revert of the verified task revision, and remove that side effect before proceeding.

<a id="i34"></a>
## Task 7 I34

### Estimate ABI-specific Gradle and APK size

**Files:**
- Create `scripts/android_abi_estimate.py`
- Create `tests/test_android_abi_estimate.py`
- Create `docs/android-abi-estimate.md`

- [ ] **Step 1: Write exact ZIP accounting tests**

```python
class AbiEstimateTests(unittest.TestCase):
    def test_four_abi_fixture_reports_arm64_estimate(self):
        with tempfile.TemporaryDirectory() as directory:
            apk = make_apk(Path(directory) / "meer-universal.apk", abi_count=4, libs_per_abi=30)
            report = estimate(apk, native_cap_bytes=128 * 1024 * 1024)
        self.assertEqual(report["abi_count"], 4)
        self.assertEqual(set(report["libs_per_abi"].values()), {30})
        self.assertEqual(set(report["estimated_bytes_by_abi"]), set(report["abis"]))
        self.assertEqual(report["comparison_status"], "estimate_only")
        self.assertFalse(report["native_cap_is_proof"])
```

Run `python3 -B -m unittest discover -s tests -p 'test_android_abi_estimate.py' -v`. Expected result before implementation is an import failure.

- [ ] **Step 2: Implement the offline estimate**

Read the APK ZIP centrally without extraction. Have `read_native_entries` return bounded `ZipInfo` entries. Estimate final bytes as the original APK size minus the compressed payloads of other ABIs. Keep shared resources and record the known approximation from ZIP headers, signing and alignment. Test missing ARM64, unequal library counts and compressed members. Group `lib/<abi>/*.so` entries by ABI, sum each group, report shared bytes, uncompressed universal bytes, compressed APK bytes, and an ARM64 estimate. The estimate must be labelled `estimate_only` and must not claim a successful install, runtime load, or benchmark result.

```python
def estimate(apk: Path, native_cap_bytes: int = 128 * 1024 * 1024) -> dict:
    entries = read_native_entries(apk)
    by_abi = group_by_abi(entries)
    compressed = {abi: sum(entry.compress_size for entry in items)
                  for abi, items in by_abi.items()}
    retained = apk.stat().st_size - sum(compressed.values())
    estimates = {abi: retained + n for abi, n in compressed.items()}
    return {
        "universal_bytes": apk.stat().st_size,
        "abi_count": len(by_abi),
        "abis": sorted(by_abi),
        "libs_per_abi": {abi: len(items) for abi, items in by_abi.items()},
        "estimated_bytes_by_abi": estimates,
        "arm64_estimate_bytes": estimates.get("arm64-v8a"),
        "native_cap_bytes": native_cap_bytes,
        "comparison_status": "estimate_only",
        "native_cap_is_proof": False,
    }
```

- [ ] **Step 3: Record the supplied Meer DEV observation with honest labels**

Record the inspected local Meer DEV build separately from the archived benchmark in `docs/android-abi-estimate.md`. The 301.97 MiB universal APK (`124bea55f2e4` SHA-256 prefix) had four ABIs with 30 native libraries each. The ARM64 estimate was 112.93 MiB and the x86_64 estimate was 115.48 MiB. Both are below the native 128 MiB limit on paper. Pin the actual supplied file hash before comparing. Sizes can change between builds. A missing architecture must have a null estimate.

Use the app's Gradle recipe to build and sign a fresh single-ABI variant. Confirm the package, version and signer match with the doctor and a separately invoked pinned Android SDK `apksigner verify --print-certs` at build time. Check the exact native library set and remeasure the signed output. Missing signing or build material is a blocked test. Neither byte arithmetic nor artifact verification proves installation. Only a subsequent guest run can establish compatibility.

```python
def verify_single_abi_output(apk: Path, expected_abi: str, original: dict) -> dict:
    report = estimate(apk)
    predicted = original["estimated_bytes_by_abi"][expected_abi]
    if report["abis"] != [expected_abi]:
        raise ValueError("single ABI output contains another ABI")
    return {"status": "verified_output", "apk_sha256": sha256(apk),
            "abi": expected_abi, "bytes": apk.stat().st_size,
            "difference_bytes": report["universal_bytes"] - predicted,
            "within_native_limit": report["universal_bytes"] <= original["native_cap_bytes"]}
```

- [ ] **Step 4: Verify and commit the estimator**

Run `python3 -B -m unittest discover -s tests -p 'test_android_abi_estimate.py' -v` and `git diff --check`. Commit with `feat(android): add abi specific apk estimate`. If a report labels an estimate as qualified, record the task SHA, revert it with a targeted revert of the verified task revision, and correct the status before using it.

<a id="i35"></a>
## Task 8 I35

### Negotiate larger installs only when the backend proves capacity

**Files:**
- Modify `src/android/install.rs`
- Modify `src/native_install.rs`, `src/apk_manifest.rs` and `runtime/microvm/apk_stream.py`
- Extend `tests/test_apk_stream.py` and native upload tests in `src/native_install.rs`
- Modify `src/android/backend.rs`
- Create `rust-tests/android_install_capacity.rs`
- Modify `docs/native-install.md` with the Android negotiation section

- [ ] **Step 1: Write capacity admission tests**

```rust
#[test]
fn legacy_capacity_stays_at_128_mib() {
    let capacity = InstallCapacity::legacy(128 * 1024 * 1024);
    assert!(capacity.admit_with_gate(128 * 1024 * 1024, legacy_gate()).is_ok());
    assert!(capacity.admit_with_gate(128 * 1024 * 1024 + 1, legacy_gate()).is_err());
}

#[test]
fn larger_capacity_requires_matching_negotiation_and_gate() {
    let capacity = InstallCapacity::negotiated("android-vm", "session-1", 256 * 1024 * 1024);
    assert!(capacity.admit_with_gate(200 * 1024 * 1024, gate("android-vm", "session-1")).is_ok());
    assert!(capacity.admit_with_gate(200 * 1024 * 1024, gate("external", "session-1")).is_err());
    assert!(capacity.admit_with_gate(200 * 1024 * 1024, gate("android-vm", "old-session")).is_err());
}

#[tokio::test]
async fn negotiated_stream_rejects_bad_hash_and_cancellation() {
    let peer = FakeInstallPeer::new(256 * 1024 * 1024);
    let bad = stream_install(peer.clone(), bytes(b"bad"), capacity(), CancellationToken::new()).await;
    assert!(matches!(bad, Err(InstallError::DigestMismatch)));
    let cancel = CancellationToken::new();
    cancel.cancel();
    let stopped = stream_install(peer, bytes(b"payload"), capacity(), cancel).await;
    assert!(matches!(stopped, Err(InstallError::Cancelled)));
}
```

Run `cargo test --locked --test android_install_capacity`. Expected result before implementation is a compile failure.

- [ ] **Step 2: Add a bounded capacity handshake**

The backend returns `InstallCapacity` from `AndroidInstaller::capacity` after probe and session identity checks. The response includes backend ID, opaque session ID, negotiated maximum, protocol version, and a non-secret receipt digest. The default is exactly the existing 128 MiB cap. Larger values are accepted only when the backend advertises a limit, the explicit gate names the same backend and session, and the requested file is within a hard 512 MiB safety bound. The client never asks the guest to silently increase its limit.

```rust
pub struct InstallCapacity {
    pub backend_id: String,
    pub session_id: String,
    pub max_bytes: u64,
    pub protocol_version: u8,
    pub negotiated: bool,
}

impl InstallCapacity {
    fn admit(&self, bytes: u64) -> Result<(), InstallError> {
        if bytes == 0 || bytes > self.max_bytes || bytes > 512 * 1024 * 1024
            || (!self.negotiated && bytes > 128 * 1024 * 1024) {
            return Err(InstallError::TooLarge);
        }
        Ok(())
    }
}
```

- [ ] **Step 3: Preserve legacy guest behavior**

The 512 MiB ceiling is proposed. Only take this change if I34 cannot satisfy a real workload. Keep `admit` private to the gated path. Bind the negotiated limit to version, artifact, session, generation and owner, use the smaller of client and peer ceilings and check available storage before streaming. Change the host, the guest receiver and package parser together. Retain bounded chunks, a total deadline, cancellation, declared length and digest checks. Test short, extra, malformed, canceled, disk-full and stale-generation transfers. Expect no launched app or leaked partial file. Repeat against old peers in both directions. Run `python3 -B -m unittest discover -s tests -p 'test_apk_stream.py' -v`.

The existing guest preparation and native helper paths continue to send the current schema and cap. They report `negotiated: false` unless their existing handshake explicitly supplies the larger limit. No command-line flag can override the guest's declared capacity. An over-limit file fails before the upload begins.

- [ ] **Step 4: Verify and commit capacity negotiation**

Run `cargo fmt --check`, `cargo test --locked --test android_install_capacity`, the existing native install tests, and `cargo clippy --all-targets --locked -- -D warnings`. Commit with `feat(android): negotiate bounded install capacity`. If any legacy backend accepts a larger file without an explicit receipt, record the task SHA, revert it with a targeted revert of the verified task revision, and restore the 128 MiB default.

<a id="i36"></a>
## Task 9 I36

### Build the framework fixture ladder and the unmodified Meer DEV journey

**Files:**
- Create `scripts/android_fixture_ladder.py`
- Create `tests/test_android_fixture_ladder.py`
- Modify `fixtures/README.md`
- Create `fixtures/hermes/README.md`
- Create `fixtures/expo/README.md`
- Create `docs/android-fixture-ladder.md`

- [ ] **Step 1: Freeze the ladder manifest and fake-backend tests**

```python
LADDER = (
    ("native", "agent-android/fixture/build/outputs/apk/debug/fixture-debug.apk"),
    ("compose", "fixtures/compose/build/outputs/apk/debug/compose-debug.apk"),
    ("react-native", "fixtures/reactnative/build/outputs/apk/debug/reactnative-debug.apk"),
    ("hermes", "artifacts/fixtures/hermes.apk"),
    ("expo", "artifacts/fixtures/expo.apk"),
    ("meer-dev", "artifacts/meer-dev.apk"),
)

import unittest

class LadderTests(unittest.TestCase):
    def test_ladder_preserves_framework_order_and_journey(self):
        receipt = run_ladder(LADDER, backend=FakeBackend())
        assert receipt["frameworks"] == [name for name, _ in LADDER]
        assert receipt["journey"] == ["mock_login", "search", "home"]
        assert all(row["status"] in {"passed", "blocked", "failed"} for row in receipt["rows"])
```

Run `python3 -B -m unittest discover -s tests -p 'test_android_fixture_ladder.py' -v`. Expected result before implementation is an import failure. The Meer path above is a run-local input name. The real run plan must resolve it to an absolute APK path and must reject a missing path.

- [ ] **Step 2: Add missing framework fixtures without changing the Meer app**

Keep `agent-android/fixture` as Native, `fixtures/compose` as Compose, and `fixtures/reactnative` as React Native with its Hermes library. Add small standalone Hermes and Expo fixture projects under `fixtures/hermes` and `fixtures/expo` only when their build inputs are already present in the checkout. A blocked row is valid when a framework dependency or SDK is not available. Never replace the unmodified Meer DEV source with a fixture or patch its source to pass the ladder.

- [ ] **Step 3: Implement the common journey receipt**

For each APK record package, version, SHA-256, framework, backend descriptor, install result, launch result, snapshot IDs, screenshots, logs, and cleanup. The ladder stages are `views`, `input`, `screenshot`, `bundle`, `service`, and `journey`. The first failed stage is recorded as `first_failure` and later stages are blocked. The deterministic journey is mock login, Search, and Home. Mock login uses the app's documented mock service and is explicitly not production authentication. Each action is sent once. A failed mutation is not replayed.

```python
def journey_steps():
    return ("mock_login", "search", "home")

def row_for(name, apk, result):
    return {"framework": name, "apk_sha256": sha256(apk), "status": result.status,
            "journey": list(result.observed_steps), "first_failure": result.first_failure,
            "evidence": result.evidence}
```

- [ ] **Step 4: Run the approved ladder with unchanged Meer DEV inputs**

Use the existing framework fixtures for the first stages. The Hermes and Expo rows are additional pinned inputs. Document their private build or import recipes and provenance. A missing input blocks its row. Use counter assertions for the small fixtures, a bundled-JS sentinel for Hermes and Expo, and reserve the product journey for Meer. Build local fixtures with `(cd agent-android && ./gradlew :fixture:assembleDebug)` and `make framework-fixtures`. For Meer use the selected DEV APK and source/build hash supplied by the parent run plan. Before the Meer row, hash the source checkout and APK. After the row, hash the source checkout again and require equality. Use mock login, Search, and Home as the only product journey. Report Metro or mock service failures as blocked service evidence.

- [ ] **Step 5: Verify and commit the ladder**

Run the focused Python tests, `git diff --check`, and the two Gradle build commands during the approved build phase. Commit with `test(android): add framework fixture ladder`. If an unmodified Meer source hash changes, discard that run's result, retain the mutation diagnostic, record the task SHA, and revert it with a targeted revert of the verified task revision if the tool caused the change.

<a id="i37"></a>
<a id="i38"></a>
## Task 10 I37 and I38

### Check actual bundles and report simulated services separately

**Files:**
- Create `scripts/android_bundle_check.py`
- Create `tests/test_android_bundle_check.py`
- Create `scripts/android_simulated_services.py`
- Create `tests/test_android_simulated_services.py`
- Create `docs/android-bundle-and-services.md`

- [ ] **Step 1: Write actual-bundle tests**

```python
class BundleCheckTests(unittest.TestCase):
    def test_bundle_check_rejects_missing_or_empty_real_bundle(self):
        with tempfile.TemporaryDirectory() as directory:
            apk = make_apk(Path(directory) / "app.apk", {"assets/index.android.bundle": b""})
            with self.assertRaisesRegex(BundleCheckError, "empty bundle"):
                check_bundle(apk, expected="hermes")

    def test_bundle_check_reports_hashed_hermes_and_native_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            apk = make_apk(Path(directory) / "app.apk", {
                "assets/index.android.bundle": b"function main(){}",
                "lib/arm64-v8a/libhermes.so": b"hermes",
            })
            report = check_bundle(apk, expected="hermes")
        self.assertEqual(report["bundle_kind"], "hermes")
        self.assertTrue(report["entries"][0]["sha256"])
```

Run `python3 -B -m unittest discover -s tests -p 'test_android_bundle_check.py' -v`. Expected result before implementation is an import failure.

- [ ] **Step 2: Inspect real APK members and bind them to the selected app**

`check_bundle` reads the actual APK ZIP and reports nonempty JS, Hermes bytecode, React Native, Expo, and native library members with size and SHA-256. It rejects a missing expected member, a zero-byte member, a placeholder bundle, an unexpected package, or a bundle whose ABI does not match the doctor report. When a DEV app uses Metro, it also verifies the local served bundle identity and branch/build digest. A wrong branch, stale asset digest, or absent Metro readiness is `blocked`. Native and Compose rows report `bundle_kind: none` only when no JavaScript bundle is expected.

```python
def check_bundle(apk: Path, expected: str) -> dict:
    members = read_zip_members(apk)
    selected = select_expected_members(members, expected)
    if any(member.size == 0 for member in selected):
        raise BundleCheckError("empty bundle")
    return {"status": "passed", "bundle_kind": expected,
            "entries": [member.receipt() for member in selected]}
```

- [ ] **Step 3: Define simulated service receipts**

The simulated service tool starts a private local mock only when the run plan requests it. It reports `mode: simulated`, service ID, endpoint, request count, route names, status codes, and redacted request summaries. It never reports production reachability, third-party availability, or real authentication. A returned location fix is recorded as data only and cannot satisfy a permission-dialog assertion. Permission UI must be observed through the UI backend. A missing mock response is `blocked`.

```python
def service_receipt(service_id, requests, mode="simulated"):
    return {"service_id": service_id, "mode": mode,
            "request_count": len(requests),
            "routes": [item["route"] for item in requests],
            "status_codes": [item["status"] for item in requests]}

def permission_result(requests):
    if any(item["route"] == "/location" for item in requests):
        return "location_data_observed"
    return "permission_dialog_unobserved"
```

- [ ] **Step 4: Verify and commit bundle and service reporting**

Run `python3 -B -m unittest discover -s tests -p 'test_android_bundle_check.py' -v && python3 -B -m unittest discover -s tests -p 'test_android_simulated_services.py' -v` and `git diff --check`. Commit with `test(android): verify actual bundles and simulated services`. If a simulated receipt is presented as live service evidence, record the task SHA, revert it with a targeted revert of the verified task revision, and require the explicit `mode` field at every report boundary.

<a id="i39"></a>
## Task 11 I39

### Link Mapbox native crashes to lifecycle probes

**Files:**
- Create `scripts/android_mapbox_probe.py`
- Create `tests/test_android_mapbox_probe.py`
- Create `docs/android-mapbox-lifecycle.md`
- Create `research/android/mapbox-lifecycle-probe.md`

- [ ] **Step 1: Write synthetic log correlation tests**

```python
import unittest

class MapboxTests(unittest.TestCase):
    def test_mapbox_crash_links_to_nearest_lifecycle_events(self):
        events = parse_events([
            "1000 ACTIVITY onResume com.edufelip.meer",
            "1010 MapboxMaps renderer initialized",
            "1100 ACTIVITY onPause com.edufelip.meer",
            "1101 FATAL signal=SIGSEGV library=libmapbox-maps.so",
        ])
        crash = correlate_crashes(events)[0]
        assert crash["signal"] == "SIGSEGV"
        assert crash["library"] == "libmapbox-maps.so"
        assert crash["preceding_lifecycle"][-1]["event"] == "onPause"
```

Run `python3 -B -m unittest discover -s tests -p 'test_android_mapbox_probe.py' -v`. Expected result before implementation is an import failure.

- [ ] **Step 2: Capture bounded lifecycle and native crash markers**

The approved probe uses an explicit serial and records cold launch, background, foreground, and one controlled return to Home. It collects `am start`, `dumpsys activity top`, `logcat -b crash`, and bounded app logs. It tags each line with a monotonic host timestamp and links `onCreate`, `onStart`, `onResume`, `onPause`, `onStop`, Mapbox initialization, renderer errors, `SIGSEGV`, `SIGABRT`, and native library names. It does not patch Mapbox, disable the native view, or relaunch after a crash in the same trial.

Keep four independent result groups in the receipt. Map pixels record the screenshot hash, nonblank map-region test, attribution or map-view semantic node, and whether landmarks changed after the approved pan. A static screenshot or visible button alone is not a map-rendering pass. Native crash reporter startup records whether the app crash reporter initialized before the first Mapbox frame, its sanitized startup marker, and any crash report ID. Absence is `unobserved`, not a clean crash result. Link behavior records OS-level external-link dispatch and in-app link handling separately. An `ACTION_VIEW` intent to an allowlisted URL, an in-app deep link, and a denied or unallowlisted URL each have distinct assertions. A returned URL string does not prove that the OS opened the link. Lifecycle records activity and view creation, pause, resume, destruction, and renderer teardown. A crash is linked to the nearest lifecycle window without assigning root cause.

The probe writes one row per group so a rendering pass cannot hide a crash reporter failure or an untested external link.

```python
def is_mapbox_crash(line: str) -> bool:
    lower = line.lower()
    return ("sigsegv" in lower or "sigabrt" in lower) and (
        "mapbox" in lower or "libmapbox" in lower)
```

- [ ] **Step 3: Produce links without claiming root cause**

Each crash record links the nearest preceding and following lifecycle events, package and version, ABI, APK hash, backend descriptor, and log receipt. A clean run says `crash_count: 0`; it does not say Mapbox is compatible outside the tested app, device, ABI, and version. A crash with no lifecycle marker is retained as `unlinked` rather than assigned to an invented phase.

- [ ] **Step 4: Verify and commit the probe**

Run `python3 -B -m unittest discover -s tests -p 'test_android_mapbox_probe.py' -v` and `git diff --check`. Commit with `test(android): correlate mapbox lifecycle crashes`. If a probe relaunches or edits the selected app, record the task SHA, revert it with a targeted revert of the verified task revision, and keep the run blocked.

<a id="i40"></a>
## Task 12 I40

### Maintain versioned Android compatibility history

**Files:**
- Create `docs/compatibility/android-history.json`
- Create `docs/compatibility/android-history.md`
- Create `scripts/android_compatibility.py`
- Create `tests/test_android_compatibility.py`

- [ ] **Step 1: Write append-only history tests**

```python
class CompatibilityHistoryTests(unittest.TestCase):
    def test_history_rejects_qualified_rows_without_receipts(self):
        row = {"run_id": "run-1", "status": "qualified", "evidence_receipts": []}
        with self.assertRaisesRegex(CompatibilityError, "receipt"):
            validate_row(row)

    def test_history_keeps_estimate_separate_from_qualified_benchmark(self):
        row = meer_size_row()
        self.assertEqual(row["status"], "estimated")
        self.assertEqual(row["comparison"], "separate from old benchmark")
        self.assertFalse(row["native_cap_is_proof"])
```

Run `python3 -B -m unittest discover -s tests -p 'test_android_compatibility.py' -v`. Expected result before implementation is an import failure.

- [ ] **Step 2: Define the versioned row schema**

Every row contains `schema_version`, `run_id`, `recorded_at`, `host`, `build_source_sha`, `backend_id`, `backend_version`, `mode`, `app_package`, `apk_sha256`, `capabilities`, `fixture_results`, `evidence_receipts`, `status`, and `qualification_scope`. `status` is one of `estimated`, `passed`, `failed`, or `blocked`. A `passed` or `qualified` claim requires immutable receipt paths and matching hashes. Rows are append-only and run IDs are unique.

```python
def validate_row(row):
    required = {"schema_version", "run_id", "status", "evidence_receipts"}
    if not required <= row.keys():
        raise CompatibilityError("missing compatibility fields")
    if row["status"] in {"passed", "qualified"} and not row["evidence_receipts"]:
        raise CompatibilityError("qualified compatibility row requires receipt")
    return row
```

- [ ] **Step 3: Add the supplied Meer size observation as a non-proof row**

Record the local DEV measurement with the exact values from I34. Set `status: estimated`, `qualification_scope: local APK byte estimate`, `native_cap_is_proof: false`, and `comparison: separate from old benchmark`. Do not merge this row into the historical runtime benchmark or call the ARM64 estimate a successful native install.

- [ ] **Step 4: Render the human history from the machine history**

`android-history.md` is generated from the JSON file and shows host, build, backend, version, mode, capabilities, framework rows, receipt links, and explicit gaps. The renderer refuses a hand-edited output whose generated bytes differ. It must preserve failed and blocked rows so compatibility does not become survivorship-only.

- [ ] **Step 5: Verify and commit the history**

Run `python3 -B -m unittest discover -s tests -p 'test_android_compatibility.py' -v`, render the markdown, and run `git diff --check`. Commit with `docs(android): add versioned compatibility history`. If a generated row loses its status or evidence scope, record the task SHA, revert it with a targeted revert of the verified task revision, and restore the append-only source JSON.

## Final Android verification gate

After all task commits, run the complete offline checks below

```bash
cargo fmt --check
cargo test --locked
cargo clippy --all-targets --locked -- -D warnings
python3 -B -m unittest discover -s tests -p 'test_android_*.py' -v
cd agent-android && ./gradlew test lint assembleDebug
cd ../fixtures && ./gradlew :compose:assembleDebug :reactnative:assembleDebug
```

For live acceptance, use independent sessions under the parent plan’s lease and gate. The combined report covers the pinned apksim probe, AVD read-only baseline, APK doctor output, ABI estimate, negotiated install capacity, fixture ladder, actual bundle report, simulated service report, Mapbox lifecycle links, and compatibility row. A missing tool, missing device, missing service, or failed build is a named gap. It is never represented as a passing backend capability.
