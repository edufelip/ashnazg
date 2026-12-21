# Ashnazg ReDroid pool and display governor implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an opt-in, ownership-safe ReDroid pool that can produce clean ready guests on demand, preserve a stopped clean template, clone it with a safe copy-on-write path, and run an activity-driven display governor on a pinned guest.

**Architecture:** Keep `scripts/redroid.py` as the single guest supervisor and wrap it with a locked pool manager. The pool owns only slot state, template data, clone policy, replenishment and pressure eviction. The Rust CLI forwards typed `ashnazg pool ...` requests without a shell. Global sessions and leases, scheduler budgets, Android backend semantics, guest action wire messages and evidence receipts remain in the sibling plans. The HWC state machine remains the display source of truth and the Android agent sends bounded activity signals through the governor service.

**Tech Stack:** Rust and clap, Python 3.10 standard library, Docker and ADB, private Binderfs, C++17 HWC2, Java 17, Android instrumentation and unittest.

---

## Scope and ownership

| Path | Responsibility in this plan |
|---|---|
| Create `scripts/redroid_pool.py` and `tests/test_redroid_pool.py` | Pool state, template lifecycle, clone modes, replenishment, reconnect gate, cache invalidation and pressure shrink. |
| Create `src/pool.rs` and modify `src/main.rs` | Typed `ashnazg pool` command and shell-free forwarding to the pool manager. |
| Modify `scripts/redroid.py` and `scripts/session_data.py` | Slot identity, stopped-template preparation, private Binderfs requirements and supervisor receipts. |
| Modify `scripts/linux_binder.py` and `tests/test_linux_binder.py` | Slot-scoped private Binderfs fixture validation. |
| Modify `runtime/redroid-image/Dockerfile`, `scripts/build_android_image.py`, `scripts/redroid.py`, `tests/test_android_image.py` and `tests/test_redroid.py` | Lean profile manifest and lost-capability audit. |
| Create `runtime/display-governor/service/src/com/ashnazg/displaygovernor/ActivityGovernor.java`, `agent-android/agent/src/main/java/dev/ashnazg/agent/ActivityGovernor.java` and their focused tests; create/update `scripts/display_governor*.py` and `tests/test_display_governor*.py`; modify `runtime/display-governor/service/src/com/ashnazg/displaygovernor/LeasePolicy.java` and `agent-android/agent/src/main/java/dev/ashnazg/agent/UiController.java` | Action-driven mode requests, offline policy checks and the explicitly gated live runner for the pinned guest. |
| Modify `runtime/hwc/include/ashnazg/hwc/display_state.h`, `runtime/hwc/src/display_state.cpp`, `runtime/hwc/src/hal.cpp` and `runtime/hwc/tests/display_state_test.cpp` | Bounded governor requests, readback and telemetry without changing HWC2 ABI behavior. |

The pool uses the existing [SessionData](../../../../scripts/session_data.py#L20-L84) and [RedroidSupervisor](../../../../scripts/redroid.py#L203-L768) rather than replacing them. SessionData provides the private `0700` state directory, `O_NOFOLLOW` lock and manifest contract. RedroidSupervisor provides preflight, image pin validation, boot readiness, diagnostics and label-checked cleanup. [DisplayState](../../../../runtime/hwc/src/display_state.cpp#L1-L260) owns the vsync loop and selected config. [hal.cpp](../../../../runtime/hwc/src/hal.cpp#L1-L260) owns the telemetry dump.

Do not duplicate the following contracts here

* [sessions.md](sessions.md) owns the global Rust session and lease record with `session_id` as an opaque string, positive `generation`, `owner_id`, `backend`, `mode` and `expires_at`.
* [scheduler.md](scheduler.md) owns host and project budgets, admission, boot permits and pressure samples.
* [android.md](android.md) owns the Android backend contract and backend-level reset semantics.
* [controls.md](controls.md) owns guest action messages and the action-settled barrier.
* [evidence.md](evidence.md) owns receipts, first-attempt evidence and qualification decisions.

The pool consumes those records and emits slot-local diagnostics. It never invents a session ID, renews a lease, changes a scheduler budget, or calls an unowned device. The pool manager uses one private root containing `pool.lock`, atomically replaced `pool.json`, `template/`, `slot-00/`, `slot-01/` and `quarantine/`. Every path is resolved below that root and every container action is checked against the `org.ashnazg.redroid.run-id` label before cleanup. Mutating administrative commands such as template creation, start and stop require an authority-issued admin proof. `status` is read-only and is still limited to the private state root.

The proposed CLI is

```sh
ashnazg pool template create --admin-proof PATH --profile android15-64only --state-dir PATH
ashnazg pool start --admin-proof PATH --profile android15-64only --size 2 --state-dir PATH --background
ashnazg pool acquire --state-dir PATH --lease-proof PATH --session-id ID --owner-id ID --generation N --mode clean
ashnazg pool reconnect --state-dir PATH --lease-proof PATH --session-id ID --owner-id ID --generation N
ashnazg pool release --state-dir PATH --lease-proof PATH --session-id ID --owner-id ID --generation N
ashnazg pool status --state-dir PATH
ashnazg pool stop --admin-proof PATH --state-dir PATH
```

`restart`, `reset`, `clean` and `fresh` are the only accepted acquire modes. `--background` is the explicit opt-in for replenishment and pressure shrink. A direct acquire without it starts only the requested slot and stops it on release. Session and owner IDs are labels, never credentials. Acquire, reconnect and release also require a single-use lease proof issued by the Rust session authority. `src/pool.rs` validates that proof and its operation, owner, generation, backend, mode and expiry before spawning the Python manager. The manager receives a short-lived opaque grant over an inherited pipe. It redeems the grant once with the local lease authority over its private control channel and refuses direct execution if validation fails. The authority binds the request to its intended worker and refuses duplicate or expired redemption. Avoid adding a second signing system. The CLI returns a structured JSON result and a nonzero code for stale ownership, missing evidence, capability loss, unsafe paths, failed cleanup or a missing pinned image.

## Task P1 · Build the locked pool state and clean modes

This task covers I09, I10 and I12. Land the state machine before adding copies or background work.

<a id="i09"></a>
### I09 clean ready ReDroid on demand

- [ ] Add the first failing tests to `tests/test_redroid_pool.py`. Run `python3 -B -m unittest discover -s tests -p 'test_redroid_pool.py' -v`. Expect import failure before the new manager exists.

```python
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.redroid_pool import RedroidPool, PoolError

VALID_GRANT = {"operation": "acquire", "verified": True}

class FakeSupervisor:
    def __init__(self, spec, events):
        self.spec = spec
        self.events = events

    def run(self):
        self.events.append(("ready", self.spec.slot_id, self.spec.adb_port))
        return {"run_id": self.spec.run_id, "ready": True}

    def cleanup(self):
        self.events.append(("clean", self.spec.slot_id))

class PoolTests(unittest.TestCase):
    def test_clean_acquire_boots_one_owned_slot_and_returns_ready(self):
        with TemporaryDirectory() as temp:
            events = []
            pool = RedroidPool(Path(temp), size=1,
                               supervisor_factory=lambda spec: FakeSupervisor(spec, events),
                               grant_verifier=lambda grant: grant == VALID_GRANT)
            result = pool.acquire(session_id="s-opaque", owner_id="owner-a",
                                  generation=1, mode="clean", grant=VALID_GRANT)
            self.assertEqual(result["state"], "ready")
            self.assertEqual(result["mode"], "clean")
            self.assertEqual(events[0][0], "ready")
            self.assertEqual(pool.status()["active"], 1)

    def test_clean_acquire_refuses_unknown_mode_before_launch(self):
        with TemporaryDirectory() as temp:
            pool = RedroidPool(Path(temp), size=1,
                               grant_verifier=lambda grant: grant == VALID_GRANT)
            with self.assertRaises(PoolError):
                pool.acquire(session_id="s-opaque", owner_id="owner-a",
                             generation=1, mode="wipe-and-hope", grant=VALID_GRANT)
```

- [ ] Add `PoolState`, `SlotSpec` and `RedroidPool` in `scripts/redroid_pool.py`. Read `--grant-stdin`, redeem the single-use authority grant and bind its operation, owner, session, generation, backend, mode and expiry before opaque nonempty IDs, `generation > 0`, profile membership in `scripts/redroid.py::IMAGE_PROFILES`, a private non-symlink root and a size from 1 through 64. Store slot records with `slot_id`, `run_id`, `container_name`, `adb_port`, `profile`, `image_digest`, `binder_mode`, `template_digest`, `cache_key`, `mode`, `state`, `owner_id`, `session_id`, `generation`, `idle_since` and `failure_reason`. The global lease fields remain owned by [sessions.md](sessions.md).

- [ ] Add `Pool(pool::PoolArgs)` to `src/main.rs` and `src/pool.rs`. Parse the commands shown above, call the sessions authority's `authorize_pool` function before any child process, pass the resulting single-use grant over an inherited pipe, and invoke `python3 scripts/redroid_pool.py` with `std::process::Command` and individual arguments. Reject an absent script, absent grant or nonzero child status without shell interpolation. Add a Rust parser test for `ashnazg pool acquire --mode clean` without a grant and for an invalid mode. Both must fail before Docker or state mutation. Use the verified checkout or extracted package to resolve the Python entry point. Never resolve the script relative to the requesting app. The `sessions::authorize_pool` wrapper delegates to I02’s `LeaseAuthority::authorize_pool` with the typed operation, validated proof and worker ID. Use an admin proof for administrative operations and separate the read-only status path. The forwarding shape for acquire is

```rust
#[derive(Subcommand)]
enum CommandLine {
    // existing variants
    Pool(pool::PoolArgs),
}

pub fn run(args: PoolArgs) -> anyhow::Result<()> {
    let grant = sessions::authorize_pool(&args.lease_proof, &args.request())?;
    let status = Command::new("python3")
        .arg(verified_pool_script()?)
        .arg("--grant-stdin")
        .args(args.to_argv())
        .stdin(grant.as_child_stdin())
        .status()
        .context("pool manager could not start")?;
    if !status.success() { bail!("pool manager exited with {status}"); }
    Ok(())
}
```

```python
MODES = frozenset(("restart", "reset", "clean", "fresh"))

def validate_request(session_id, owner_id, generation, mode):
    if not isinstance(session_id, str) or not session_id or "\x00" in session_id:
        raise PoolError("session_id must be an opaque nonempty string")
    if not isinstance(owner_id, str) or not owner_id or "\x00" in owner_id:
        raise PoolError("owner_id must be an opaque nonempty string")
    if type(generation) is not int or generation < 1:
        raise PoolError("generation must be a positive integer")
    if mode not in MODES:
        raise PoolError("mode must be restart, reset, clean or fresh")
```

- [ ] Implement `acquire` under `pool.lock`. Select only a free slot, reserve it in `pool.json`, then release the lock while the supervisor runs. For `clean`, clone the verified stopped template into a slot data directory, call `RedroidSupervisor` with that directory and a unique loopback ADB port, and wait for the existing `_wait_ready` contract. Reacquire the lock to publish `ready` only after the boot receipt and slot manifest are fsynced. A failed boot becomes `quarantined` and never returns as ready.
- [ ] Extend `scripts/redroid.py` with a pool-safe supervisor option that accepts a slot ID, run ID and data root, keeps the current pinned image and readiness checks, and writes the slot identifiers into the existing receipt. Keep `_cleanup` label verification and the default single-session command unchanged. Extend `scripts/session_data.py` with a template identity check that rejects a missing, incompatible or symlinked manifest rather than deleting or adopting data.
- [ ] Add a second test with two fake slots and a blocked first supervisor. Confirm the second request cannot take the reserved slot, a stale `pool.json` record is recovered only after label-checked cleanup, and an unowned container is never touched. Run `python3 -B -m unittest discover -s tests -p 'test_redroid_pool.py' -v`, then `python3 -B -m unittest discover -s tests -p 'test_redroid.py' -v && python3 -B -m unittest discover -s tests -p 'test_persistent_redroid.py' -v`. Expected result is green focused tests and unchanged single-supervisor tests.

Rollback is to disable the `pool` command and keep the existing `ashnazg up` and `scripts/redroid.py run` path. Preserve the pool root and failed receipt for inspection. Do not remove a container or directory when its ownership label is absent. Commit boundary `feat(pool): allocate owned clean ready ReDroid slots`.

<a id="i10"></a>
### I10 stopped clean template

- [ ] Add `test_template_create_stops_without_a_live_container` to `tests/test_redroid_pool.py`. The fake Docker runner must record `create`, `ready`, `stop` and `rm` and must expose a container with the expected run label. Assert that `template/manifest.json` contains the profile digest, image digest, data digest, APK and asset digests, source SHA and `state: stopped-clean`, and that no live container remains after the command.
- [ ] Implement `RedroidPool.create_template`. Start one temporary supervisor using the pinned profile, install only the declared agent and fixture, wait for normal readiness, flush the data tree, stop the owned container, and remove only that owned container while preserving the data snapshot. Write the manifest with an atomic replace and fsync. Do not commit an image, copy a mutable container layer or claim runtime qualification from this operation.
- [ ] Reject template creation when the existing `SessionData` contract, image provenance, APK digest or asset manifest is absent. A template is immutable after publication. A new artifact key creates a new template directory and leaves the old one under `quarantine/templates/<timestamp>-<digest>`.
- [ ] Run `python3 -B -m unittest discover -s tests -p 'test_redroid_pool.py' -v && python3 -B -m unittest discover -s tests -p 'test_redroid.py' -v && python3 -B -m unittest discover -s tests -p 'test_persistent_redroid.py' -v`. Expected result is a stopped clean data snapshot, one complete manifest and no cleanup of fake foreign containers.

Rollback is to leave the previous verified template selected and move the partial new snapshot to quarantine. Never delete the prior template. Commit boundary `feat(pool): preserve stopped clean templates`.

<a id="i12"></a>
### I12 explicit restart, reset, clean clone and fresh boot

- [ ] Add a table-driven test for the four modes. Use a fake guest with a package marker, a user data marker and a template marker. Assert `restart` preserves all markers and the running container, `reset` clears only the requested app data, `clean` starts a cloned template with no prior user marker and `fresh` starts a new data root with no template marker.
- [ ] Implement exact mode dispatch in `scripts/redroid_pool.py`. `restart` requires the same live slot and owner generation. `reset` calls the Android backend reset contract from [android.md](android.md) and refuses to fall back to `clean`. `clean` clones the stopped template and boots a new slot. `fresh` allocates an empty `SessionData` root and boots from the immutable image. Record the chosen mode in the slot receipt.
- [ ] Run `python3 -B -m unittest discover -s tests -p 'test_redroid_pool.py' -v` and `python3 -B -m unittest discover -s tests -p 'test_redroid.py' -v && python3 -B -m unittest discover -s tests -p 'test_dev_session.py' -v`. Expected result is four distinct traces and no implicit data deletion. Add a negative test that reset failure leaves the slot quarantined and does not silently retry as clean.

Rollback is to route new callers to `fresh` only after explicit operator choice. Keep all prior data roots and receipts. Commit boundary `feat(pool): separate restart reset clean and fresh guest modes`.

## Task P2 · Add safe COW cloning and fallback copies

This task covers I11 and is a prerequisite for clean-mode throughput.

<a id="i11"></a>
### I11 COW clones with full-copy fallback

- [ ] Add tests for three filesystems to `tests/test_redroid_pool.py`. A fake clone backend returns `reflink`, `snapshot` or `unsupported`. Assert that the first two publish a destination with the source digest, the unsupported case uses a bounded full copy, and a copy failure leaves the destination quarantined without changing the template.

```python
import unittest

class CloneTests(unittest.TestCase):
    def test_clone_prefers_reflink_and_preserves_template(self):
        clone = CloneEngine(reflink=lambda src, dst: True,
                            snapshot=lambda src, dst: False,
                            copier=copytree_for_test)
        result = clone.clone(Path("template/data"), Path("slot-00/data"))
        self.assertEqual(result.method, "reflink")
        self.assertEqual(result.source_digest, result.destination_digest)
```

- [ ] Add `CloneEngine` in `scripts/redroid_pool.py`. Require source and destination to be private directories below the pool root, reject symlinks and mount crossings, and create a destination with `0700` permissions. Try a filesystem reflink using `ioctl(FICLONE)` first, then a btrfs subvolume snapshot when both paths are on the same btrfs filesystem. Fall back to `shutil.copytree` with `copy2`, a file count and byte limit from [scheduler.md](scheduler.md), per-file `O_NOFOLLOW` checks, directory fsync and a final SHA-256 manifest.
- [ ] Verify source immutability by hashing the template manifest before and after cloning. A changed source, missing file, unsupported sparse file or quota failure is a hard error. Do not use `cp -a`, a shell or a broad recursive delete. Mark the destination `clone-incomplete` and move it under the slot quarantine directory after a checked close.
- [ ] Run `python3 -B -m unittest discover -s tests -p 'test_redroid_pool.py' -v`. Expected result is deterministic method selection, equal source and destination digest, a full-copy fallback on an unsupported filesystem and an untouched source after injected failure. Commit boundary `feat(pool): clone clean guest data with safe fallback`.

Rollback is to disable COW and use the bounded full-copy path only. If that path is over budget, refuse the acquire and retain the stopped template. Never expose a partially copied slot.

## Task P3 · Replenish healthy slots and invalidate app and asset caches

This task covers I13 and I15. The background worker is opt-in and uses the scheduler budget rather than inventing a second budget.

<a id="i13"></a>
### I13 background replenishment and quarantine

- [ ] Add a fake-clock replenishment test with one ready slot, one active slot and one failed boot. Assert that only the free slot is replenished, the active slot is untouched, and the failed slot is moved to `quarantine/<run-id>` with a reason and receipt.
- [ ] Implement `Replenisher` in `scripts/redroid_pool.py` as a bounded worker with a single pool lock and the [scheduler.md](scheduler.md) boot permit. Persist `replenisher.pid`, an owner start identity and a monotonic heartbeat. Claim a slot before boot, release the lock while waiting, and publish `ready` only after the supervisor and cache audit pass. A crash or timeout leaves the slot quarantined until `pool repair --slot SLOT` verifies ownership and cleanup.
- [ ] Ensure `repair` checks the Docker run label, process start identity, data manifest and receipt before moving anything. It may stop or remove only a container owned by the recorded run ID. A foreign container, stale PID or missing receipt causes a refusal and preserves all artifacts.
- [ ] Run `python3 -B -m unittest discover -s tests -p 'test_redroid_pool.py' -v`. Expected result is no duplicate claims, no unbounded worker creation, active leases survive replenishment and quarantine is visible in `pool status`.

Rollback is to stop the replenisher and drain only its owned boot. Existing ready and active slots remain available. Commit boundary `feat(pool): replenish failed and idle slots with quarantine`.

<a id="i15"></a>
### I15 app and assets cache invalidation

- [ ] Add tests for an APK byte change, an asset byte change, an asset manifest order change, a profile digest change and a source SHA change. Assert that each change creates a new key, marks old ready slots stale and moves old cache material to quarantine. Same bytes and same ordered manifest must reuse the key.
- [ ] Add `artifact_key` to `scripts/redroid_pool.py`. Hash a versioned JSON object containing the exact app APK SHA-256, package and version code, ordered asset path and byte hashes, image profile and digest, source SHA, agent APK hash, fixture APK hash and cache schema. Store the key in the template and slot manifests. Never key from a mutable path or mtime.

```python
def artifact_key(app_sha, package, version_code, assets, profile, image_digest, source_sha):
    payload = {"schema": 1, "app_sha256": app_sha, "package": package,
               "version_code": version_code, "assets": list(assets),
               "profile": profile, "image_digest": image_digest,
               "source_sha": source_sha}
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()
```

- [ ] Invalidate before acquire and before replenishment. A stale slot is never served as `restart` or `clean`. Move its app and asset cache to `quarantine/cache-<old-key>` and keep the receipt. `fresh` also records the current key so a later reset cannot accidentally reuse stale assets.
- [ ] Run `python3 -B -m unittest discover -s tests -p 'test_redroid_pool.py' -v`, then the existing image and persistent-state suites. Expected result is stale cache refusal, deterministic reuse for equal bytes and no deletion of prior cache evidence.

Rollback is to disable cache reuse and rebuild each requested slot from its current artifact key. Keep quarantined cache trees for inspection. Commit boundary `feat(pool): invalidate app and asset caches by content identity`.

## Task P4 · Gate reconnects and shrink idle capacity under pressure

This task covers I14 and I16. It must preserve the existing EOF behavior in `runtime/microvm/agent_session.py` and `runtime/microvm/guest_bridge.py`.

<a id="i14"></a>
### I14 opt-in same-owner reconnect

- [ ] Add tests that close the default guest bridge at EOF and assert the session becomes terminal and reconnect is rejected. Add an explicit reconnect test with the same opaque `session_id`, exact `owner_id`, current positive generation and unexpired lease. Add negative tests for a different owner, stale generation, expired lease and a session that was deliberately closed.
- [ ] Implement `RedroidPool.reconnect` as an explicit CLI operation only. It asks the sessions authority from [sessions.md](sessions.md) to validate and advance the generation, then checks the exact owner and slot record under `pool.lock`. It may reattach only to a ready slot whose backend receipt still matches. It never derives identity from a PID, container name or ADB serial.
- [ ] Keep the default EOF path unchanged. `GuestSession` still transitions to terminal on EOF and `BridgeServer.close()` still rejects new work and drains listeners. No automatic reconnect, hidden retry or lease adoption is added. A failed opt-in reconnect leaves the slot and terminal receipt intact.
- [ ] Run `python3 -B -m unittest discover -s tests -p 'test_dev_session.py' -v && python3 -B -m unittest discover -s tests -p 'test_session_bridge.py' -v` together with the focused pool tests. Expected result is default EOF refusal and only the explicit same-owner reconnect succeeds.

Rollback is to remove the reconnect subcommand from the CLI while retaining terminal receipts and current EOF behavior. Commit boundary `feat(pool): add explicit same-owner reconnect without changing EOF`.

<a id="i16"></a>
### I16 idle shrink under memory and battery pressure

- [ ] Add fake pressure snapshots for normal, memory PSI pressure, cgroup `oom` increment, discharging battery at 20 percent and unavailable battery data. Assert that only idle ready slots are evicted, active and booting slots remain, the stopped template remains, and unavailable data does not trigger a battery decision.
- [ ] Implement `PressureMonitor` using `/proc/pressure/memory`, cgroup v2 `memory.events`, `/sys/class/power_supply/*/status` and `capacity`. Treat `some avg10 >= 10.0` for 30 seconds, an increased `oom` or `oom_kill`, or discharging capacity `<= 20` as pressure. Missing or malformed samples are unknown. Use the scheduler's effective budget and retain `min_ready` slots.
- [ ] Implement `shrink_idle` with oldest `idle_since` first. Mark the slot `draining` under the pool lock, verify no active lease, call the normal label-checked supervisor cleanup, fsync the receipt, and then remove the slot data only through the bounded quarantine path. Never shrink an active, booting, quarantined or template slot.
- [ ] Run `python3 -B -m unittest discover -s tests -p 'test_redroid_pool.py' -v`. Expected result is deterministic oldest-first shrink, no foreign cleanup and an explicit `pressure_unknown` status when the host does not expose a source.

Rollback is to disable `--background` or set `min_ready` to the configured pool size. Preserve the current slot records and receipts. Do not claim battery or memory savings without the measurements and receipts owned by [evidence.md](evidence.md). Commit boundary `feat(pool): shrink idle guests only under verified pressure`.

## Task P5 · Isolate concurrent private Binderfs guests and audit the lean image

This task covers I31 and I32. It must remain fail-closed when the image or capability evidence is incomplete.

<a id="i31"></a>
### I31 concurrent private Binderfs ReDroid

- [ ] Add a two-slot fake Docker test that interleaves launch arguments. Assert unique run IDs, unique ADB loopback ports, unique data roots and `binder_mode: private-guest-binderfs` on every receipt. Assert that a size greater than one with shared `/dev/binder` is rejected before any launch.
- [ ] Make private Binderfs mandatory for pool slots. Each slot uses the existing `runtime/redroid/binder_bootstrap.c` entry point, which mounts Binderfs inside the container and creates `binder`, `hwbinder` and `vndbinder` aliases before `/init`. Pass the bootstrap as a read-only mount and record its SHA-256. Do not expose host `/dev/binder` to a pooled guest.
- [ ] Extend `scripts/redroid.py` preflight and `scripts/linux_binder.py` validation with a slot ID and receipt check. Require the pinned `android15-64only` profile, regular executable bootstrap, private state root and a unique loopback port. Add a test for a symlinked bootstrap, duplicate port and foreign Binderfs fixture. Run `python3 -B -m unittest discover -s tests -p 'test_linux_binder.py' -v && python3 -B -m unittest discover -s tests -p 'test_redroid.py' -v && python3 -B -m unittest discover -s tests -p 'test_redroid_pool.py' -v`.
- [ ] Add an offline interleaving test that starts two fake supervisors and fails one after Binder bootstrap. Expected result is the healthy slot remains ready, the failed slot is quarantined and no shared device path is recorded.

Rollback is to refuse pool startup rather than fall back to shared Binder. Existing single-guest behavior stays available under its current explicit option. Commit boundary `feat(pool): isolate concurrent ReDroid slots with private Binderfs`.

<a id="i32"></a>
### I32 lean profile image and lost-capability audit

- [ ] Add a failing profile test in `tests/test_android_image.py` and `tests/test_redroid.py`. A lean profile without a pinned image index or platform digest must fail. A fake guest missing `/system/bin/input`, `am`, `dumpsys`, SurfaceFlinger telemetry, the agent APK or a Binder device must return `capability_lost` and never become ready.
- [ ] Add `lean-android15-64only` as a profile only after its immutable index and platform digests are supplied by the image build artifact. Add a separate `display-governor-android15-64only` profile only after the derived image and HWC layer have an immutable digest. Extend `runtime/redroid-image/Dockerfile` and `scripts/build_android_image.py` with a versioned `capability_manifest` and `lost_capability_audit` digest. The existing builder provenance schema remains recipe-only until boot and runtime checks pass.
- [ ] Implement `audit_capabilities` in `scripts/redroid.py` after boot and before pool publication. Check the exact executable paths used by readiness and controls, `pm path` for the agent and fixture, `dumpsys input`, `dumpsys window` and all three private Binder aliases for every profile. Check `dumpsys SurfaceFlinger` and the HWC telemetry marker `ASHNAZG_HWC_TELEMETRY_V1` only for `display-governor-*`. Write the command result and digest to the receipt without collecting app secrets. Normal pool profiles do not require HWC capabilities.

```python
REQUIRED = ("/system/bin/sh", "/system/bin/am", "/system/bin/input",
            "/system/bin/dumpsys", "/system/bin/logcat")

def audit_capabilities(shell, profile):
    missing = [path for path in REQUIRED if shell(f"test -x {path}") != 0]
    required = ("agent", "fixture", "binder", "input", "window")
    missing += [name for name in required if shell_capability(shell, name) is not True]
    if profile.startswith("display-governor-"):
        missing += [name for name in ("surfaceflinger", "hwc-telemetry-v1")
                    if shell_capability(shell, name) is not True]
    if profile.startswith(("lean-", "display-governor-")) and missing:
        raise CapabilityLostError(",".join(missing))
    return {"profile": profile, "missing": missing, "qualified": not missing}
```

- [ ] Refuse to serve a lean slot if the audit is incomplete, the image label digest differs from `IMAGE_PROFILES`, or a required capability disappears after a restart. Keep the previous profile and its evidence. Do not infer capability from a package name, a successful boot or a synthetic fixture. Run `python3 -B -m unittest discover -s tests -p 'test_android_image.py' -v && python3 -B -m unittest discover -s tests -p 'test_redroid_pool.py' -v && python3 -B -m unittest discover -s tests -p 'test_redroid.py' -v` and verify the existing recipe tests remain green.

Rollback is to remove the lean profile from the selectable pool profiles and use the existing pinned profile. Retain failed capability receipts and image provenance. Commit boundary `feat(android): add audited lean ReDroid profile`.

## Task P6 · Drive the HWC display governor from guest activity

This task covers I73. It uses a pinned guest profile and the action-settled contract from [controls.md](controls.md). It does not change the HWC2 ABI or turn the read-only display probe into a general control path.

<a id="i73"></a>
### I73 activity-driven display governor on pinned guest

- [x] Add deterministic Java tests beside `runtime/display-governor/service/src/com/ashnazg/displaygovernor/LeasePolicy.java`. Use canonical lowercase UUID action IDs, the existing two second quiet grace and the HWC constants `kActive60Hz = 1` and `kIdle1Hz = 0` from `runtime/hwc/include/ashnazg/hwc/display_state.h`. Test `action_started` requests config 1 once, repeated starts renew one lease, `action_settled` releases only the matching action, a quiet timeout returns config 0, and expired or foreign lease tokens are ignored. Use the existing injected monotonic clock pattern from `tests/test_display_lease.py`. The guest and service harnesses run offline with an injected monotonic clock.

```java
final int kIdle1Hz = 0, kActive60Hz = 1;
final long SECOND = 1_000_000_000L;
ActivityGovernor governor = new ActivityGovernor(clock, display, true);
governor.actionStarted("00000000-0000-0000-0000-000000000001");
assertEquals(List.of(kActive60Hz), display.requests());
governor.actionSettled("00000000-0000-0000-0000-000000000001");
clock.advanceNanos(2 * SECOND);
governor.tick();
assertEquals(List.of(kActive60Hz, kIdle1Hz), display.requests());
```

- [x] Create `ActivityGovernor.java` around the existing `LeasePolicy`. It accepts only authenticated canonical UUID action IDs from the guest control adapter, holds one `kActive60Hz` lease while an action or settle barrier is active, applies the existing two second quiet grace, and falls back to `kIdle1Hz` after the policy grace period. It must not issue a mode request for a snapshot, ping or failed action. Reuse the existing policy clock, 30 second lease TTL and 16 lease cap rather than adding a second unbounded timer. Both policy classes default off and permanently fail closed after a missing or mismatched HWC acknowledgement.
- [ ] In `agent-android/agent/src/main/java/dev/ashnazg/agent/UiController.java`, call `actionStarted` immediately before an accepted `tap`, `long_press`, `type`, `clear`, `scroll_to`, `back` or `deep_link`, and call `actionSettled` after the existing `NavigationBarrier` result is computed. On an exception call a failure release path. Keep JSON-RPC method names and default response semantics unchanged. The action wire message and settle definition remain in [controls.md](controls.md).
- [ ] Add a narrow HWC policy adapter in `runtime/hwc/include/ashnazg/hwc/display_state.h` and `runtime/hwc/src/display_state.cpp`. Accept only config 0 or 1, serialize the request with the existing display mutex, return the selected config and request sequence, and record rejected requests in telemetry. Preserve `setActiveConfig` behavior, vsync cadence and fence timeout handling. Extend `runtime/hwc/src/hal.cpp` dump output with `ASHNAZG_HWC_GOVERNOR_V1` fields for policy requests, acknowledgments and rejected requests.
- [ ] Add unit coverage to `runtime/hwc/tests/display_state_test.cpp` for a single active burst, repeated action starts, quiet return, invalid config and concurrent tick/request. Configure a host test tree with `cmake -S runtime/hwc -B /tmp/ashnazg-hwc-tests -DBUILD_TESTING=ON -DCMAKE_BUILD_TYPE=Debug`, build `ashnazg_hwc_state_test` and `ashnazg_hwc_abi_test`, then run `ctest --test-dir /tmp/ashnazg-hwc-tests --output-on-failure` and the existing display-lease test command. The expected result is one mode request per burst, 60 Hz during the action, 1 Hz after quiet and no ABI change.
- [ ] Keep the live runner in `scripts/display_governor_acceptance.py` and keep `tests/test_display_governor.py` offline. The runner uses the existing ReDroid launch and HWC acceptance helpers with `ashnazg pool acquire --state-dir "$STATE_DIR" --lease-proof "$LEASE_PROOF" --session-id "$SESSION_ID" --owner-id "$OWNER_ID" --generation "$GENERATION" --mode clean --profile display-governor-android15-64only` and private Binderfs, runs a tap, type and scroll through the agent, collects the HWC dump before, during and after each action, then releases the lease. Assert selected config 1 during active input, config 0 after the two second settle grace, no mode change for `ui_snapshot`, and a complete pool and HWC receipt. Run the live command only on an allocated guest. A missing measurement is an incomplete result, never a pass.
- [ ] Wire the governor readiness result into `audit_capabilities`. A guest with no HWC telemetry marker or no mode acknowledgment is `capability_lost` and cannot enter the ready pool. Keep the existing one-shot probe in `runtime/display-governor/probe` read-only unless a separate plan changes it.

The controller now opens a lease on accepted dispatch and releases it on
settlement or failure. Read-only operations stay neutral. The capability audit
rejects telemetry without both ordered mode acknowledgements. The owned HWC
adapter, its live readback, expiry timer and a pinned guest trial remain open.
See the [verification record](../../../evidence/2026-12-21-waves/README.md).
The focused offline Java/Python harnesses were run for this portion; Android
Gradle, HWC/CMake, Cargo and live-device commands were intentionally not run.

Rollback is to disable the governor feature flag and leave the HWC at its existing default config while retaining telemetry and failed receipts. Do not route activity through a shell command or hidden global property. Commit boundary `feat(display): drive pinned guest HWC mode from settled actions`.

## Verification and handoff

- [ ] Run focused offline tests in this order

```sh
python3 -B -m unittest tests.test_redroid_pool tests.test_redroid tests.test_persistent_redroid tests.test_linux_binder -v
python3 -B -m unittest tests.test_android_image tests.test_display_lease tests.test_activity_governor_java tests.test_display_governor_service_java tests.test_display_governor tests.test_display_probe -v
cargo test --locked --bin ashnazg pool::
```

- [ ] Run the HWC unit suite and Android governor compilation with the repository's existing build commands. Confirm the command output names each new test. A discovery run with zero tests is a failure.
- [ ] Check `git diff --check`, scan for unfinished-marker strings and invented image digests, then inspect the final diff for writes outside this plan's ownership. No live device, Docker, Binderfs or network operation belongs in the plan authoring pass.
- [ ] Hand the implementation to [../2026-12-21-ashnazg.md](../2026-12-21-ashnazg.md) after the sibling session, scheduler, Android, controls and evidence plans are merged. Implement one task per commit boundary, run its focused tests before the next task, and use the existing `fix(scope):` history pattern for bug-fix commits or `feat(scope):` for the new pool features.

The safe rollback for the entire feature is to stop `ashnazg pool`, disable `--background` and the governor flag, and retain all pool manifests, receipts and quarantined trees. Existing single ReDroid sessions and the default EOF semantics remain the fallback.
