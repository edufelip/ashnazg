# Ashnazg iOS and Cross-Platform Qualification Improvements Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a safe Linux iOS control path and one evidence-driven flow contract that can qualify x86Sim and Android sessions without weakening existing ownership, reserve, cleanup, or fresh-device gates.

**Architecture:** Keep `research/x86sim` as a compatibility harness and preserve its existing behavior behind focused tests. Add a platform-neutral flow parser and resolver, a bounded Linux iOS MCP adapter, private x86Sim pool and cache probes, and evidence classifiers that consume recorder output. Session leases, Android transport, guest actions, verdict aggregation, and recording remain owned by the sibling plans named below.

**Tech Stack:** Rust 2024 with Tokio, rmcp, serde and existing Linux simulator wrappers. Python 3 standard library for flow, pool, cache, image and receipt checks. Existing Java Android agent contracts. No new network service or runtime dependency.

---

[Program](../2026-12-21-ashnazg.md) · [Integration order](backlog.md)

## Scope and ownership

The implementation worker may create or modify only the files named in the task being executed. The existing `research/x86sim/engine`, `session.py`, `trial.py`, `journey.py`, `map_check.py`, and profile scripts are compatibility surfaces. Preserve their behavior by default. If integration requires a change, add a focused test and keep that change within the task ownership.

Sibling boundaries are explicit

- `sessions.md` owns the global Rust lease and CLI. Its lease contains an opaque `session_id`, positive `generation`, `owner_id`, `backend`, `mode`, and `expires_at`.
- `android.md` owns Android transport and status adapters.
- `controls.md` owns guest action semantics.
- `evidence.md` owns verdict aggregation and receipt retention.
- `experience.md` owns flow creation and recordings.

All new evidence is private, mode `0700`, tied to one source and app digest, and retained on failure. A missing measurement is `unknown` or `inconclusive`, never zero. A live run is allowed only after the current host admission and Darling namespace checks pass. No task below changes host-wide security settings, starts a device from a unit test, or deletes a root that contains an unverified owner marker.

Follow the component-style subjects in the master plan and confirm the current branch convention before committing.

<a id="i65"></a>
### I65. Unify x86Sim and Android session status

**Files:**

- Contract consumer tests in `tests/test_session_status_contract.py`.
- The lease and CLI implementation remain in the sibling `sessions.md` plan.
- Android field production remains in the sibling `android.md` plan.
- The status contract should not require legacy x86Sim edits. Any adapter change to a legacy surface needs a focused compatibility test.

The normalized status is schema 1 and contains only bounded metadata

```json
{
  "schema": 1,
  "session_id": "opaque-owner-issued-string",
  "generation": 1,
  "owner_id": "runner-or-process-owner",
  "backend": "x86sim",
  "mode": "fresh",
  "build": {"source_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "app_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "bundle_id": "com.example.app"},
  "readiness": {"state": "ready", "observed_target": "login-guest-cta", "checked_at": "2026-12-21T00:00:00Z"},
  "reserve": {"required_bytes": 6442450944, "available_bytes": 17179869184, "load_1m": 1.2, "admitted": true},
  "cleanup": {"state": "pending", "device_empty": false, "helpers_empty": false},
  "expires_at": "2026-12-21T01:00:00Z"
}
```

`session_id` is opaque and is never parsed as a PID, device name, path, or UUID. `generation` is positive and changes on every new lease. `owner_id` is stable for the owning process. `backend` is one of `redroid`, `android-vm`, `adb`, `avd`, `google-apksim`, `aglose-apksim`, `x86sim`, `darling`, or `apple-sim`. `mode` is one of `fresh`, `retained`, `quickboot`, `pool`, `relaunch`, `reuse`, or `interactive`. `readiness.state` is one of `starting`, `ready`, `degraded`, `stopped`, or `unknown`. The status must not contain credentials, raw logs, arbitrary command output, or secret URLs.

- [ ] Write failing contract tests that reject missing lease fields, zero generation, empty owner, unknown backend or mode, nonboolean reserve admission, negative reserve values, and cleanup claims without the corresponding observed checks.

```python
class SessionStatusContractTest(unittest.TestCase):
    def test_keeps_lease_identity_and_unknown_evidence_distinct(self):
        status = normalize_status({"schema": 1, "session_id": "s", "generation": 1,
                                   "owner_id": "runner", "backend": "x86sim",
                                   "mode": "fresh", "readiness": {"state": "unknown"},
                                   "reserve": {"admitted": False},
                                   "cleanup": {"state": "unknown"}})
        self.assertEqual(status["session_id"], "s")
        self.assertEqual(status["readiness"]["state"], "unknown")
        self.assertEqual(status["cleanup"]["state"], "unknown")
```

The test imports `unittest` and `normalize_status(value: dict) -> dict` from the sibling status adapter. That function validates the fixed fields above and returns a deep-copied, sanitized mapping. It does not fill defaults for missing evidence.

- [ ] Implement the sibling status adapters so x86Sim maps its host check, target visibility and cleanup receipt into this schema, while Android maps its agent readiness, host reserve and shutdown receipt into the same fields. Preserve the exact backend-specific diagnostics outside the normalized payload.
- [ ] Make `status` read-only. It may inspect the owner marker, cgroup, device inventory and receipts, but it must not start, stop, reset, release, or erase a session.
- [ ] Test an x86Sim status with `flow_done` but no `cleaned` receipt. It must report cleanup `unknown` or `failed`, never `clean`.
- [ ] Run `python3 -B -m unittest discover -s tests -p 'test_session_status_contract.py' -v` and the sibling Rust and Android focused suites. Expected result is all contract cases passing with no device allocation.
- [ ] Commit the sibling implementation as `feat(session): normalize cross-platform status`; any legacy x86Sim adjustment must be covered by the compatibility tests. Rollback is removing only the adapter and leaving the existing backend-specific status commands intact.

<a id="i66"></a>
### I66. Evaluate the pinned x86Sim 0.13.1 device pool

**Files:**

- Create `scripts/x86sim_pool_probe.py`.
- Create `tests/test_x86sim_pool_probe.py`.
- Create `docs/x86sim-pool.md`.

The live probe uses a new private root for every evaluation. It must first inspect the pinned upstream instructions at [x86Sim v0.13.1 device pool usage](https://github.com/x86sim/x86sim/blob/v0.13.1/docs/USAGE.md#device-pool), then run the exact CLI spelling reported by that section. The implementation must not guess a flag from a different x86Sim version.

The preflight command sequence is bounded and records only argv, exit status, duration, and sanitized JSON shape

```bash
set -eu
umask 077
pool_root=$(mktemp -d /tmp/ashnazg-x86sim-pool.XXXXXX)
chmod 700 "$pool_root"
home="$pool_root/home"
xdg_data="$pool_root/xdg-data"
xdg_config="$pool_root/xdg-config"
xdg_cache="$pool_root/xdg-cache"
engine_root="$pool_root/engine"
mkdir -m 700 "$home" "$xdg_data" "$xdg_config" "$xdg_cache" "$engine_root"
export HOME="$home" XDG_DATA_HOME="$xdg_data" XDG_CONFIG_HOME="$xdg_config" XDG_CACHE_HOME="$xdg_cache"
export X86SIM_DATA="$engine_root/data" X86SIM_CACHE="$engine_root/cache"
"$X86SIM" --version
"$X86SIM" --help
"$X86SIM" pool --help
git -C "$UPSTREAM_CHECKOUT" show v0.13.1:docs/USAGE.md | sed -n '/^## Device pool/,+80p'
```

Confirm the pinned binary actually honors the chosen data and cache paths before any stateful command. Stop the trial if effective paths cannot be confirmed inside the private root. Treat environment names as configuration inputs until verified. The probe then exercises the documented `pool up`, `pool take`, `pool release --reset erase`, and `pool down --delete` operations. The exact positional lease or device arguments must come from the inspected help output and are written into the receipt before the first allocation. `pool release --reset erase` resets and erases only the returned lease. `pool down --delete` is allowed only after the probe verifies the isolated pool owner, private HOME and XDG roots, empty active-lease state, and the expected engine root.

- [ ] Write a fake executable test first. It accepts the verified command forms, returns one JSON lease for `take`, refuses `down --delete` while a lease exists, and records every argv without running a simulator.

```python
class X86SimPoolProbeTest(unittest.TestCase):
    def test_requires_documented_commands_and_keeps_root_private(self):
        with self.subTest("private root"):
            with tempfile.TemporaryDirectory() as raw:
                root = Path(raw) / "private"
                root.mkdir(mode=0o700)
                cli = fake_pool_cli(Path(raw))
                receipt = run_probe(cli, root, count=1,
                                    documented={"up": ["pool", "up"],
                                                "take": ["pool", "take"],
                                                "release_reset_erase": ["pool", "release", "--reset", "erase"],
                                                "down_delete": ["pool", "down", "--delete"]})
                self.assertEqual(receipt["one"]["leases"], 1)
                self.assertEqual(root.stat().st_mode & 0o777, 0o700)
                self.assertEqual(receipt["one"]["cleanup"], "verified")
```

The test imports `pathlib.Path`, `tempfile`, and `unittest`. The probe API is `run_probe(cli: Path, root: Path, *, count: int, documented: dict[str, list[str]], count_two: int = 0) -> dict`. It validates the help-derived argv prefixes before calling the fake or real CLI and returns a sanitized receipt. `fake_pool_cli(base: Path)` is a test-only executable fixture that writes its argv to `base / "argv.jsonl"` and keeps its lease state in a private file under `base` so separate invocations share the same test ledger.

The command runner uses one argv list per operation and never interpolates the lease into a shell string

```python
def run_pool(cli, argv, *, root, timeout=120):
    expected_root = root.resolve(strict=True)
    completed = subprocess.run([str(cli), *argv], cwd=expected_root,
                               env=private_pool_environment(expected_root),
                               capture_output=True, text=True, timeout=timeout, check=False)
    return record_pool_command(argv, completed)
```

`private_pool_environment(root)` returns only the fresh HOME, XDG, and engine paths under `root`. `record_pool_command` stores the command name, exit code, elapsed time, and bounded JSON shape, never raw stdout or stderr. The one-device and two-device routines call this runner with the exact help-validated argument vectors.

- [ ] Implement the one-device scenario. Prepare a new mode `0700` root with private `HOME`, `XDG_DATA_HOME`, `XDG_CONFIG_HOME`, `XDG_CACHE_HOME`, and engine data/cache directories. Run `up`, take one device, record its opaque lease and build identity, release it with `--reset erase`, reacquire the only member under a new lease, verify that a synthetic marker from its previous lease is absent and an old handle cannot act, release the new lease, verify the pool reports no active lease, then run `down --delete` only after checking the recorded root and owner. Preserve the complete command receipt if any step fails.
- [ ] Implement the two-device scenario in a second new isolated root. Take two leases, require distinct lease identities and device names, release one with `--reset erase` while the other remains active, verify the remaining lease still reports ready, release it with `--reset erase`, and run `down --delete` only after the pool is empty.
- [ ] Verify the pinned version and upstream source digest in the receipt. A pool result from another x86Sim build is not evidence for 0.13.1.
- [ ] Refuse to run if the root, HOME, XDG roots, or engine root is missing, not owned by the current user, not mode `0700`, a symlink, or contains an unknown marker. Never use `pool release --reset erase` or `pool down --delete` against the existing interactive x86Sim root. `X86SIM_TRIAL_ROOT` alone is insufficient isolation for this probe.
- [ ] Run `python3 -B -m unittest discover -s tests -p 'test_x86sim_pool_probe.py' -v` for fake CLI coverage. The live evaluation command is `python3 scripts/x86sim_pool_probe.py --cli "$X86SIM" --upstream "$UPSTREAM_CHECKOUT" --root "$pool_root" --count 1 --count-two 1`; expected output is a sanitized receipt with separate one and two lease scenarios. A nonzero command preserves the root for inspection.
- [ ] Commit as `test(x86sim): evaluate the pinned device pool`. Rollback removes the new probe and documentation only. It does not touch the existing private runtime or device data.

<a id="i67"></a>
### I67. Separate relaunch and reuse from fresh qualification

**Files:**

- Create `scripts/qualification_modes.py`.
- Create `tests/test_qualification_modes.py`.
- Add the mode contract to `docs/flows.md`.

Every receipt records one mode and one cohort. `fresh` means a new owned device, a new app install, and no prior app data. `relaunch` means the same owned device and installed app are relaunched after a verified process exit. `reuse` means the same owned device and retained data are used for another operation. These are separate measurements and never share a denominator.

```python
def validate_attempt(receipt, mode, cohort):
    if receipt["mode"] != mode or receipt["cohort"] != cohort["id"]:
        raise ValueError("attempt belongs to another qualification cohort")
    if mode == "fresh" and receipt["device_reused"]:
        raise ValueError("fresh cohort reused a device")
    if mode in {"relaunch", "reuse"} and not receipt["same_device"]:
        raise ValueError("warm cohort changed device")
    if receipt["app_sha256"] != cohort["app_sha256"]:
        raise ValueError("attempt did not reuse the pinned app digest")
    if receipt.get("cleanup") != "verified":
        raise ValueError("attempt lacks verified cleanup")
```

- [ ] Write failing tests for a fresh receipt with a repeated device name, a relaunch receipt with a different device, a reused app digest, and a cleanup claim missing a device-list check.
- [ ] Implement a mode-specific ledger directory layout `cohorts/<cohort>/<mode>/<attempt>/`. The ledger rejects a receipt from another mode and keeps a failed attempt rather than relaunching it.
- [ ] Add a relaunch sequence test that proves the app process exited before the second launch and that the second launch reaches the same readiness selector. A successful CLI return without an observed process exit is not relaunch evidence.
- [ ] Add a fresh sequence test that proves the device did not exist before allocation, the app was absent before install, the app digest matches the cohort input, and deletion plus empty inventory were verified after the attempt.
- [ ] Keep prior verified passes and failed receipts in place when a consecutive cohort fails. The existing 300 consecutive fresh gate remains authoritative. Relaunch and reuse measurements are supplemental and cannot replace that gate. Reusing the pinned app digest is required in every mode. Do not add a new permission gate.
- [ ] Run `python3 -B -m unittest discover -s tests -p 'test_qualification_modes.py' -v`. Expected result is that mixed-mode ledgers fail before any backend command is dispatched.
- [ ] Commit as `test(ios): separate fresh and warm qualification cohorts`. Rollback disables the new ledger reader and leaves prior receipts untouched. No device reset is a rollback step.

<a id="i68"></a>
### I68. Expose Linux iOS MCP tree, tap, text, and screenshots

**Files:**

- Create `src/linux_ios_mcp.rs`.
- Modify `src/main.rs` to accept an explicit `--linux-ios-root` MCP option.
- Modify `src/mcp.rs` to select the Linux iOS provider before the token or native Android provider.
- Add focused Rust tests in `src/linux_ios_mcp.rs` and `tests/test_linux_ios_mcp.py` for the subprocess contract.

The Linux provider reuses `research/x86sim/session.py` through the existing `ashnazg x86sim session` Rust wrapper. It never invokes a shell or calls the Darling controller directly. It exposes the existing three MCP tools only

```rust
pub type LinuxIosFuture<'a, T> =
    Pin<Box<dyn Future<Output = Result<T>> + Send + 'a>>;

pub trait LinuxIosSessionApi: Send + Sync {
    fn tree<'a>(&'a self, cancel: &'a CancellationToken) -> LinuxIosFuture<'a, Value>;
    fn tap<'a>(&'a self, target: Selector, cancel: &'a CancellationToken) -> LinuxIosFuture<'a, Value>;
    fn text<'a>(&'a self, target: Selector, value: &'a str, cancel: &'a CancellationToken)
        -> LinuxIosFuture<'a, Value>;
    fn screenshot<'a>(&'a self, destination: &'a Path, cancel: &'a CancellationToken)
        -> LinuxIosFuture<'a, ScreenshotReceipt>;
}
```

`SessionLease` comes from the sibling session plan, `Selector` is the shared `testId` or `text` selector from the controls plan, and `ScreenshotReceipt` is the bounded image metadata consumed by the evidence plan. Do not define a second lease or selector contract in this module.

- [ ] Write failing tests for a private-root check, an argv containing a shell metacharacter, an ambiguous `testId`, a missing target, text with an unbounded payload, a non-PNG screenshot, and an unsupported action. The fake controller must receive no command after cancellation.
- [ ] Implement tree normalization by invoking `ashnazg x86sim session tree` through `src/x86sim.rs` with the owned `X86SIM_TRIAL_ROOT`. Preserve `testId`, role, text, enabled state, bounds, visibility, and a monotonically increasing snapshot ID. Do not invent a target when the tree has zero or multiple matches.
- [ ] Implement `tap` by resolving one target from the tree and invoking `ashnazg x86sim session tap-id ID`, then obtain one fresh tree. Implement `text` by resolving and focusing one target with `tap-id`, invoking `ashnazg x86sim session type VALUE`, and obtaining one fresh tree. The text payload is bounded and never appears in an error or receipt.
- [ ] Implement screenshots by invoking `ashnazg x86sim session screenshot PATH` into a caller-owned private evidence directory. Verify the PNG signature, dimensions, byte cap, and snapshot correlation before returning image content and metadata.
- [ ] Use one absolute deadline and cancellation token for every controller call. Check ownership and current session generation before mutation. Stop the request when the owner lease expires.
- [ ] Add `--linux-ios-root DIR` as an explicit opt-in. Default MCP behavior remains unchanged. A Linux iOS session must not be selected implicitly from `ASHNAZG_TOKEN` or from a stale state file.
- [ ] Run `cargo test --locked linux_ios_mcp` and `python3 -B -m unittest discover -s tests -p 'test_linux_ios_mcp.py' -v`. Expected result is all pure contract tests passing without `research/ios-sim-linux` or a live device. A live smoke is separate and must preserve its private work directory on failure.
- [ ] Commit as `feat(linux-ios): expose bounded MCP controls`. Rollback removes only the new selector branch and CLI option. Existing Android and macOS iOS MCP paths remain available.

<a id="i69"></a>
### I69. Define and resolve the shared flow format

**Files:**

- Create `scripts/flow_spec.py` as an independent parser and platform resolver.
- Create `tests/test_flow_spec.py`.
- Create `docs/flows.md` with the schema and checked-in profile definitions.

The normalized input follows the supplied contract. Assertion IDs are stable across platforms. A platform override may change only an explicitly allowlisted value and never changes `id` or `op`.

```json
{
  "schema": 1,
  "case_id": "guest.home",
  "requires": ["ui.tree", "ui.tap"],
  "steps": [
    {"id": "enter", "op": "tap", "target": {"testId": "login-guest-cta"}},
    {"id": "ready", "op": "assert_visible", "target": {"testId": "home-feed"},
     "timeout_ms": 5000,
     "platforms": {"ios": {"target": {"testId": "home-location-place"}}}}
  ]
}
```

The parser supports `ui.tree`, `ui.tap`, `ui.text`, and `ui.screenshot`. The only platform names are `ios` and `android`. The only override keys are `target`, `value`, `equals`, `direction`, and `timeout_ms`. An override cannot add a new assertion ID, change an operation, or replace a selector with coordinates.

- [ ] Write failing tests for malformed JSON, wrong schema, duplicate IDs, missing capabilities, unknown operations, selector objects with two fields, coordinates, unknown platform names, unknown override keys, and an override that changes `id` or `op`.

```python
class FlowResolverTest(unittest.TestCase):
    def test_resolves_ios_override_without_changing_assertion_identity(self):
        flow = parse_flow({"schema": 1, "case_id": "guest.home",
                           "requires": ["ui.tree", "ui.tap"], "steps": [
            {"id": "ready", "op": "assert_visible", "target": {"testId": "home-feed"},
             "platforms": {"ios": {"target": {"testId": "home-location-place"}}}}
        ]})
        resolved = resolve_flow(flow, "ios")
        self.assertEqual(resolved.steps[0].id, "ready")
        self.assertEqual(resolved.steps[0].op, "assert_visible")
        self.assertEqual(resolved.steps[0].target, {"testId": "home-location-place"})
```

`FlowSpec` contains `case_id`, `requires`, and an immutable tuple of `FlowStep` values. `FlowStep` contains `id`, `op`, the base fields, and a platform override mapping. `FlowError` is a `ValueError` subclass, `replace` is `dataclasses.replace`, and `validate_step_fields` returns the validated canonical field mapping. Expose `target` as a read-only property backed by `fields["target"]` for operations with selectors. The resolver keeps the base identity and operation

```python
ALLOWED_OVERRIDE_KEYS = frozenset({"target", "value", "equals", "direction", "timeout_ms"})

def resolve_flow(flow: FlowSpec, platform: str) -> FlowSpec:
    if platform not in {"ios", "android"}:
        raise FlowError("unknown platform")
    resolved = []
    for step in flow.steps:
        override = step.platforms.get(platform, {})
        if any(key not in ALLOWED_OVERRIDE_KEYS for key in override):
            raise FlowError("platform override contains a forbidden field")
        fields = {**step.fields, **override}
        resolved.append(replace(step, fields=validate_step_fields(step.id, step.op, fields)))
    return replace(flow, steps=tuple(resolved))
```

`parse_flow` constructs these types only after strict object-field, selector, capability, timeout, text, and duplicate-ID validation. `resolve_flow` never writes a receipt and never dispatches an action.

- [ ] Implement strict dataclasses and a `parse_flow(value)` function. Reject unknown fields, duplicate step IDs, empty `requires`, and values over the bounded timeout and text limits. The test imports `unittest` and uses `unittest.TestCase`.
- [ ] Implement `resolve_flow(flow, platform)` as a pure merge. Keep the base assertion ID and operation, apply only allowed overrides, and return a canonical step object consumed by both recorders.
- [ ] Add a `--check` CLI that reads the JSON fenced block in `docs/flows.md`, resolves both platforms, and prints only case IDs and step counts. It must not start a backend or write evidence.
- [ ] Document the profile and Mapbox cases in `docs/flows.md`. Experience creates recordings from the resolved steps. Evidence validates each recording against the planned IDs and rejects missing or invented IDs.
- [ ] Run `python3 -B -m unittest discover -s tests -p 'test_flow_spec.py' -v` and `python3 scripts/flow_spec.py --check docs/flows.md`. Expected output is one normalized case count per platform with no device operations.
- [ ] Commit as `feat(ios): add normalized cross-platform flow specs`. Rollback leaves existing JSON flows readable by the legacy harness and removes only the new parser integration.

<a id="i70"></a>
### I70. Make build and translation caches shared but read-only

**Files:**

- Create `scripts/ios_cache_policy.py`.
- Create `tests/test_ios_cache_policy.py`.
- Create `docs/ios-cache.md`.

The shared cache is an immutable input. It contains a strict marker with source SHA, lockfile digest, toolchain identity, platform, x86Sim version, and artifact digests. The session creates a private writable upper directory under its `0700` root. It may copy or use a read-only bind of shared entries, but it never writes through to the shared directory.

```python
def stage_read_only_cache(shared, private, expected):
    marker = read_private_json(shared / "CACHE.json")
    if marker != expected or not private.is_dir() or private.is_symlink():
        raise CacheError("cache identity mismatch")
    for source in sorted(shared.iterdir()):
        if source.name == "CACHE.json":
            continue
        if source.is_symlink() or not source.is_file():
            raise CacheError("cache contains an unsafe entry")
        destination = private / source.name
        copy_no_follow(source, destination)
        destination.chmod(0o600)
    return {"source_sha": marker["source_sha"], "shared_read_only": True}
```

The helper signatures are `read_private_json(path: Path) -> dict` and `copy_no_follow(source: Path, destination: Path) -> None`. Both reject symlinks and nonregular files. `copy_no_follow` streams in 64 KiB chunks and fails if the source changes identity or size during the copy.

- [ ] Write tests for mode, ownership, symlink, marker mismatch, unknown entry, source mutation during staging, and a second session attempting to write the shared file. The source digest must remain unchanged in every test.
- [ ] Implement marker validation with bounded JSON, no-follow regular files, current-user ownership, no group or other write bits, and exact allowlisted fields. Refuse an unmarked or nonempty cache instead of adopting it.
- [ ] Implement private staging for build artifacts and translation data. The stage records the shared marker and the resulting private digest. App signing, credentials, device data, and logs are never placed in the shared cache.
- [ ] Require a private upper directory when an overlay or bind mount is available. If the host cannot provide a safe read-only view, copy into the private root and report `shared_read_only=true` in the receipt. Do not silently fall back to a writable shared path.
- [ ] Keep the current x86Sim namespace probe, host reserve, one-device admission, and cleanup checks before cache staging. A cache hit cannot make an unready host ready.
- [ ] Run `python3 -B -m unittest discover -s tests -p 'test_ios_cache_policy.py' -v`. Expected result is all filesystem-policy tests passing without mounting or running x86Sim. A failed live cache check leaves the private stage and receipt for inspection.
- [ ] Commit as `fix(ios): isolate shared read-only caches`. Rollback selects per-session private caches and leaves the shared cache untouched.

<a id="i71"></a>
### I71. Prove real Mapbox movement instead of blank or static frames

**Files:**

- Create `scripts/map_evidence.py`.
- Create `tests/test_map_evidence.py`.
- Add the evidence contract and thresholds to `docs/flows.md`.

The classifier consumes two PNGs, the observed map node, the `Search Here` state transition, and sanitized network receipts. It never treats a native `MapboxMaps.MapView` node or a successful swipe alone as rendered-map proof.

```python
def classify_map(before, after, viewport, *, native_map, tile_200s, search_here_before,
                search_here_after, metrics):
    if not native_map or tile_200s < 1:
        return {"verdict": "inconclusive", "reason": "missing native or network evidence"}
    if not valid_png(before) or not valid_png(after):
        return {"verdict": "fail", "reason": "invalid screenshot"}
    change = changed_ratio(crop(before, viewport), crop(after, viewport))
    texture = texture_score(crop(after, viewport))
    if search_here_before or not search_here_after:
        return {"verdict": "fail", "reason": "map movement control did not transition"}
    if change < 0.03 or texture < 0.01:
        return {"verdict": "fail", "reason": "blank or static map viewport", "change": change,
                "texture": texture}
    return {"verdict": "pass", "change": change, "texture": texture, "tile_200s": tile_200s}
```

`changed_ratio` counts pixels whose maximum RGB-channel delta is at least 12 divided by the crop pixel count. `texture_score` counts horizontal and vertical neighboring pixels with a maximum RGB delta of at least 12 and divides by twice the crop pixel count. The crop must be at least `32 x 32` pixels. These fixed metrics are calibrated by the three synthetic fixtures before a live run and are reported as measurements, not as a claim that image statistics alone identify a map tile.

- [ ] Write synthetic PNG fixtures for a uniform blank frame, identical tile frames, and two nonuniform frames with a changed landmark. Assert `fail` for blank and static cases and `pass` only when the native and network evidence are also present.
- [ ] Implement bounded PNG decoding with no external image dependency. Limit dimensions and bytes, crop only the observed map viewport, and calculate changed-pixel ratio plus a nonuniform texture score. Retain raw PNGs and metrics in private evidence.
- [ ] Require the inspector path to contain both `RNMBXMapViewComponentView #home-map-view` and `MapboxMaps.MapView`. Require at least one real HTTP 200 tile or style response from the app network receipt. Mocked, pending, or absent network entries do not count.
- [ ] Require the sequence `Search Here` absent before the swipe, present after a bounded movement, and absent after the single tap. Record the swipe count and exact assertion IDs without recording URLs or headers.
- [ ] Return `pass`, `fail`, or `inconclusive` with the reason and metrics. `inconclusive` is used for missing logs or screenshots. It is never converted to pass by a successful native action.
- [ ] Run `python3 -B -m unittest discover -s tests -p 'test_map_evidence.py' -v`. Expected result is all classifier tests passing with no live map. The live map run must use the no-Metal-guard app variant and preserve failure screenshots.
- [ ] Commit as `test(ios): qualify Mapbox movement evidence`. Rollback returns the caller to the old `requires visual verification` result and retains the captured evidence.

<a id="i72"></a>
### I72. Cover signed-out profiles on both platforms

**Files:**

- Define the profile matrix in `docs/flows.md`.
- Add profile fixtures and checks to `tests/test_flow_spec.py`.
- Consume the matrix from the sibling `experience.md` recorder and `evidence.md` verifier.

The initial four profiles remain the existing signed-out journeys

| Profile | Signed-out path | Terminal assertion |
| --- | --- | --- |
| HouseGains | Choose sticker theme, open email recovery, return to sign-in | `housegains.auth.password` |
| MyChampions | Open password recovery, return to sign-in | `auth.signIn.passwordInput` |
| Comradia | Open phone entry from Welcome, return | `welcome-cta-start` |
| EasyPolitics | Open Methodology, open Sources, close sheet | `budget-stage-initial` |

The current iOS profile source contains these exact controls and bundles

| Profile | Bundle | Actual ordered controls and destinations |
| --- | --- | --- |
| HouseGains | `com.housegains.app.dev` | `theme-choose.sticker` to `housegains.auth.email`, `housegains.auth.forgot` to `housegains.auth.back`, `housegains.auth.back` to `housegains.auth.password` |
| MyChampions | `com.edufelip.mychampions.dev` | `auth.signIn.forgotPasswordLink` to `auth.forgotPassword.emailInput`, `auth.forgotPassword.backToSignInButton` to `auth.signIn.passwordInput` |
| Comradia | `com.edufelip.comradia.dev` | `welcome-cta-login` to `register-phone-input`, `register-back` to `welcome-cta-start` |
| EasyPolitics | `com.edufelip.easypolitics.dev` | `nav-metodologia` to `nav-metodologia`, `nav-sources` to `sheet-close`, `sheet-close` to `budget-stage-initial` |

These values must be checked against `research/x86sim/app_profiles.py` and the journey summary in `research/x86sim/APP_PROFILES.md` before the shared definitions are committed. An Android target that is not present in a verified Android tree remains an evidence gap and is not guessed from the iOS name.

Each profile has one case ID and resolves on both `ios` and `android`. Platform-specific selectors use only the I69 override allowlist. No profile sends credentials, opens account creation, sends email or SMS, or depends on a logged-in state.

`SIGNED_OUT_PROFILES` is the checked-in tuple exported by `scripts/flow_spec.py`. The test uses `resolve_flow` from that module and never calls a backend.

- [ ] Write failing profile tests for a missing platform, a platform-only assertion ID, an action that types a credential, a route that leaves the signed-out surface, and a duplicate terminal assertion.

```python
class SignedOutProfileTest(unittest.TestCase):
    def test_profiles_cover_both_platforms_without_credentials(self):
        for profile in SIGNED_OUT_PROFILES:
            for platform in ("ios", "android"):
                resolved = resolve_flow(profile, platform)
                self.assertTrue(resolved.steps[0].id)
                self.assertTrue(resolved.steps[-1].id)
                self.assertTrue(all(step.op not in {"login", "signup", "send_email", "send_sms"}
                                    for step in resolved.steps))
```

- [ ] Add the four profile definitions with stable assertion IDs and explicit iOS or Android target overrides only where the accessibility tree differs. Keep the route intent and terminal assertion identical across platforms.
- [ ] Run one non-qualifying smoke per profile and platform to validate the resolved flow and capture schema. Do not count this smoke in a fresh cohort.
- [ ] Cross-check each definition against `research/x86sim/APP_PROFILES.md` and `research/x86sim/app_profiles.py` before recording. Preserve the actual HouseGains, MyChampions, Comradia, and EasyPolitics IDs from those files rather than inventing aliases.
- [ ] Follow [the existing x86Sim profile protocol](../../../../research/x86sim/APP_PROFILES.md#L23). Run 50 fresh devices and then a separate 300 on the same build per additional iOS profile before considering a required check. Preserve all attempts and keep reuse out of both cohorts. The [Meer requirement](../../../../research/x86sim/ROLLOUT.md#L7) remains 300 consecutive distinct fresh devices. Evaluate Android through its own reference gate. Do not impose the x86Sim count on Android or restart a completed cohort because of a pooled trial.
- [ ] Require the same source and app digest within each cohort. Record platform, backend, build identity, flow hash, assertion IDs, readiness, reserve, and cleanup status. Missing Android or iOS evidence remains a coverage gap rather than a failed zero.
- [ ] Audit that all attempts are signed out before counting them. A screenshot of a profile screen without the signed-out assertion sequence is not profile coverage.
- [ ] Run `python3 -B -m unittest discover -s tests -p 'test_flow_spec.py' -v && python3 -B -m unittest discover -s tests -p 'test_qualification_modes.py' -v` before any live cohort. The live recorder and verdict commands belong to the sibling plans and must use fresh private roots with current host admission.
- [ ] Commit as `test(ios): add cross-platform signed-out profile matrix`. Rollback removes the new matrix from the required gate while retaining all receipts and existing profile definitions.

## Integration and verification handoff

- [ ] Run `git diff --check` and review the affected adapter, test and documentation changes against the task scope.
- [ ] Run `make harness-unit` after the implementation tasks land. Missing optional tooling must be reported as not run, not passed.
- [ ] Run the Rust focused suite with `cargo test --locked` and the repository's existing formatting and lint commands. Keep native macOS tests separate from Linux tests and report skipped platform cases.
- [ ] Inspect every live receipt for source and app digest, host reserve, owner identity, fresh or warm mode, readiness target, cleanup, and evidence paths. Preserve failures and never claim a pool, Mapbox, or cross-platform profile gate from synthetic fixtures alone.
- [ ] Perform the final integration review against the existing 300-consecutive-fresh gate. A diagnostic smoke does not create a new permission gate. No push, PR, merge, workflow dispatch, host policy change, or shared-device cleanup is part of this plan.
