# Instant Isolated Mobile Environments and Fleet Orchestration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Provide a bounded, local-process fleet runner that creates isolated warm worker environments, schedules work through the repository's queue/lease concepts, and leaves no workspace, port, environment, or child-process residue after success or recovery.

**Architecture:** `scripts/workflows/fleet.py` is the single stdlib implementation and exposes `main(argv) -> int`; its first argument is `fleet` or `spawn`, so the package dispatcher can invoke it with `python3 -m scripts.workflows fleet <options>` or `python3 -m scripts.workflows spawn <options>`. A `FleetCoordinator` owns a bounded pool of private `WorkerContext` objects, delegates lock/dependency choice to the existing `scripts.suite_queue.Job`/`pick` scheduler, and records a local-process evidence scope that can never be mistaken for Android/device evidence. Each worker gets a mode-0700 workspace, reserved loopback port, sanitized environment, lease record, and process-group cleanup guard. The command is intentionally local-only; it does not invoke adb, x86Sim, Redroid, Xcode Cloud, GitHub, or release workflows.

**Tech Stack:** Python 3 standard library (`argparse`, `concurrent.futures`, `contextlib`, `json`, `os`, `pathlib`, `secrets`, `shutil`, `signal`, `socket`, `subprocess`, `tempfile`, `time`), existing `scripts.suite_queue.Job`/`pick`, existing `scripts.suite_io.encode`/`persist` file discipline, and unittest.

---

## File map

- Create: `scripts/workflows/fleet.py` — bounded lease broker, private worker context, prewarm/spawn/fleet orchestration, recovery, CLI parser, JSON result projection, and `main(argv) -> int`.
- Create: `examples/workflows/fleet_worker.py` — deterministic local worker used by tests and documentation; it reports its worker identity, sleeps for a supplied bounded interval, and never touches a device.
- Create: `tests/test_workflow_fleet.py` — unit and subprocess tests for isolation, scheduler reuse, parallelism, prewarm timing, pressure limits, cleanup/recovery, and the 1,000-cycle leakage acceptance.
- Create: `docs/superpowers/plans/2026-12-26-agent-workflows/fleet.md` — this implementation/acceptance plan.

## Task 1: Define the fleet contract and write failing tests

**Files:**

- Create: `tests/test_workflow_fleet.py`
- Create: `scripts/workflows/fleet.py`

- [ ] **Step 1: Add contract tests before implementation.** The test module must import `scripts.workflows.fleet` and assert the following public contract:

```python
def test_main_rejects_unknown_verb():
    self.assertEqual(fleet.main(["unknown"]), 2)

def test_worker_context_has_private_workspace_port_and_sanitized_environment(self):
    with tempfile.TemporaryDirectory() as tmp_dir:
        with fleet.FleetCoordinator(workspace=Path(tmp_dir), workers=1) as coordinator:
            worker = coordinator.prewarm()[0]
            self.assertEqual(worker.workspace.stat().st_mode & 0o777, 0o700)
            self.assertTrue(1024 <= worker.port < 65536)
            self.assertEqual(worker.environment["ASHNAZG_FLEET_WORKER"], worker.worker_id)
            self.assertNotIn("ANDROID_SERIAL", worker.environment)
            self.assertNotIn("ASHNAZG_TOKEN", worker.environment)
            self.assertNotIn("ASHNAZG_AGENT_ADDR", worker.environment)

def test_job_selection_uses_existing_suite_queue_locks_and_dependencies(self):
    with tempfile.TemporaryDirectory() as tmp_dir:
        jobs = [
            fleet.WorkItem("ready", locks=("shared",)),
            fleet.WorkItem("blocked", needs=("missing",)),
            fleet.WorkItem("other", estimate_ms=20),
        ]
        coordinator = fleet.FleetCoordinator(workspace=Path(tmp_dir), workers=1)
        self.assertEqual(coordinator.select(jobs, succeeded=set(), held=set()).key, "other")
        coordinator.close()

def test_local_process_result_is_not_device_evidence(self):
    with tempfile.TemporaryDirectory() as tmp_dir:
        result = fleet.run_local(
            [sys.executable, str(WORKER), "--sleep-ms", "0"],
            workers=1, items=1, prewarm=1, timeout=30,
            workspace=Path(tmp_dir),
        )
        self.assertEqual(result["evidence_scope"], "local_process")
        self.assertFalse(result["device_evidence"])
        self.assertEqual(result["device_evidence_records"], [])
```

The subprocess tests invoke only `sys.executable` and `examples/workflows/fleet_worker.py`; they must not set `ANDROID_SERIAL`, call `adb`, inspect a device, submit a hosted job, or mutate a release workflow. Run the focused test once and confirm it fails because `fleet.py` is not implemented.

Run: `python3 -B -m unittest tests.test_workflow_fleet -v`

Expected: import/attribute failures for the missing fleet contract.

- [ ] **Step 2: Freeze safety limits and result schemas.** Implement `MAX_WORKERS = 8`, `MAX_ITEMS = 64`, `MAX_OUTPUT_BYTES = 64 * 1024`, `MAX_CLEANUP_SECONDS = 10`, and a `WorkItem` dataclass with `key`, `estimate_ms`, `needs`, and `locks`. Reject booleans, empty/duplicate identifiers, paths that are symlinks, non-private workspace roots, non-positive durations, unknown worker IDs, and more than eight concurrent workers. Results must include `schema: 1`, `run_id`, `worker_id`, `lease_id`, `workspace`, `port`, `status`, `started_ns`, `finished_ns`, `evidence_scope`, `device_evidence`, and `cleanup`.

- [ ] **Step 3: Make the focused contract tests pass.** Keep all validation local and fail closed. Do not add a device backend, network discovery, shell interpolation, or a second lease-signing system.

Run: `python3 -B -m unittest tests.test_workflow_fleet -v`

Expected: the contract tests pass with no external process/device side effects.

## Task 2: Implement instant isolated workers and leases

**Files:**

- Modify: `scripts/workflows/fleet.py`
- Test: `tests/test_workflow_fleet.py`

- [ ] **Step 1: Build a private `WorkerContext`.** Create a worker directory below an explicitly supplied private parent, with `workspace`, `tmp`, `cache`, `config`, `state`, `stdout`, and `stderr` children at mode `0700`. Allocate a loopback port using a short-lived socket and retain the reservation until the child is spawned. The environment must derive only from a bounded inherited allowlist (`PATH`, `LANG`, `LC_ALL`, `SYSTEMROOT` where present) plus per-worker values for `HOME`, `TMPDIR`, `XDG_CACHE_HOME`, `XDG_CONFIG_HOME`, `XDG_STATE_HOME`, `NPM_CONFIG_CACHE`, `GRADLE_USER_HOME`, `ASHNAZG_FLEET_WORKER`, `ASHNAZG_FLEET_WORKSPACE`, and `ASHNAZG_FLEET_PORT`; explicitly strip Android/session credentials and device selectors.

- [ ] **Step 2: Add a local `LeaseBroker`.** `acquire(worker_id, locks)` must atomically reject held locks, return a fresh opaque lease ID, and persist a `lease.json` marker inside that worker's private directory. `release(lease_id)` must require the exact current lease, clear held locks, and persist a terminal release marker. A lease is a local orchestration admission record, not device evidence. Reuse the repository's `Job` and `pick` (`scripts.suite_queue`) for choosing eligible work rather than inventing a competing scheduler.

- [ ] **Step 3: Add prewarm and bounded pressure.** `FleetCoordinator.prewarm()` creates at most `workers` contexts before dispatch and returns their readiness timestamps. `pressure()` must cap active contexts at `workers`, cap worker count at eight, reject more than 64 work items, and expose `available`, `active`, `max_workers`, and `reason` in the run receipt. A warm context must be reusable without rebuilding its directory, environment, lease broker, or port reservation; the acceptance target is `< 2,000 ms` for a warm reuse measured from dispatch to child start.

- [ ] **Step 4: Add cleanup and crash recovery.** Every spawn path is wrapped in `try/finally`; terminate only the process group recorded by that worker, first with `SIGTERM`, then `SIGKILL` after the bounded grace period, close the reservation, release its exact lease, and remove only the marker-owned private directory. `recover(root)` may clean only a mode-0700 directory containing this implementation's marker and a dead recorded PID; it must leave foreign directories and live owners untouched. A cleanup failure returns `cleanup: "failed"` and a nonzero result rather than claiming a clean run.

Run: `python3 -B -m unittest tests.test_workflow_fleet -v`

Expected: isolation, lease exclusivity, prewarm reuse, pressure caps, and recovery tests pass.

## Task 3: Implement real local parallel process execution and CLI

**Files:**

- Modify: `scripts/workflows/fleet.py`
- Create: `examples/workflows/fleet_worker.py`
- Test: `tests/test_workflow_fleet.py`

- [ ] **Step 1: Add the deterministic worker exercise.** `fleet_worker.py` must read only `ASHNAZG_FLEET_WORKER`, `ASHNAZG_FLEET_WORKSPACE`, `ASHNAZG_FLEET_PORT`, and a bounded `--sleep-ms`; write one JSON line to stdout with the worker identity and monotonic start/end; and exit zero. It must never import an Android client, call a device command, or use a shared temp/cache directory.

- [ ] **Step 2: Add `spawn` and `fleet` execution.** `spawn` runs one item through the same lease/context path. `fleet` expands exactly `--items` work items, selects jobs using `scripts.suite_queue.pick`, and dispatches up to `--workers` real `subprocess.Popen(command, start_new_session=True)` children through a `ThreadPoolExecutor`. Capture and bound child output, associate each receipt with one lease/workspace/port, and return a deterministic JSON summary. The command must accept:

```text
python3 -m scripts.workflows spawn --command python3 examples/workflows/fleet_worker.py --sleep-ms 25
python3 -m scripts.workflows fleet --workers 8 --items 8 --prewarm 8 \
  --command python3 examples/workflows/fleet_worker.py --sleep-ms 50
```

The implementation must handle a nonzero child exit, timeout, cancellation, duplicate lock, and missing worker without dispatching an item twice; recovery must still run.

The explicit mobile opt-in is separate from the local exercise and is never run by this test suite:

```text
python3 -m scripts.workflows fleet --backend mobile --workers 2 \
  --binary target/release/ashnazg --suite examples/suites/eight \
  --serial emulator-5554 --serial emulator-5556 \
  --agent agent-android/agent/build/outputs/apk/debug/agent-debug.apk \
  --fixture agent-android/fixture/build/outputs/apk/debug/fixture-debug.apk \
  --output /private/fresh-suite-output
```

This builds one `ashnazg test --execute --split` invocation with both dedicated serials and `--api 35 --abi x86_64`; the runner leaves the original HOME/ADB context available to the suite, and only a verified `manifest.json` plus `.result`/`.cleanup` receipt set can qualify device evidence.

- [ ] **Step 3: Keep device evidence explicitly separate.** Every local receipt has `evidence_scope: "local_process"`, `device_evidence: false`, and `device_evidence_records: []`; no local receipt may contain an Android serial, ADB command, emulator boot ID, screenshot, or claim of mobile/device success. An explicit `--backend mobile` path may build the existing `ashnazg test --execute --split --workers N --serial <serial-1> --serial <serial-2> --agent <agent-apk> --fixture <fixture-apk> --api 35 --abi x86_64` command for dedicated emulators, but it must verify the suite's durable receipts before labeling evidence `device`; local runs must reject any other backend with `device_backend_not_supported` rather than silently mixing evidence.

- [ ] **Step 4: Add CLI and parallelism tests.** Verify that eight workers overlap in time (the intersection of their start/end intervals is positive), that each has a distinct workspace, port, lease ID, and environment marker, and that a failing child still leaves the parent private workspace empty after cleanup.

Run: `python3 -B -m unittest tests.test_workflow_fleet -v`

Expected: `spawn` and `fleet` return JSON on stdout, eight local workers overlap, and no device evidence is emitted.

## Task 4: Prove the acceptance gates

**Files:**

- Modify: `tests/test_workflow_fleet.py`
- Modify: `scripts/workflows/fleet.py` only if a failing acceptance test identifies a defect

- [ ] **Step 1: Verify warm-start latency.** Prewarm one context and run five jobs with `--sleep-ms 0`. Require the slowest individual job to finish in under two seconds. Keep startup and cleanup in each measurement. Record any miss as a failure.

- [ ] **Step 2: Verify zero leakage across 1,000 cycles.** Run 1,000 create/acquire/release/cleanup cycles with no device or network command. After each cycle assert that the lease broker has no held lock, the private root contains no worker directory, and `FleetCoordinator.active_processes()` is zero. At the end assert the parent root has no entries, no child process group recorded by the test remains alive, and `recover()` reports zero stale workers.

- [ ] **Step 3: Verify eight simultaneous React Native-shaped workers.** Run eight deterministic workers concurrently with per-worker `HOME`, `TMPDIR`, `NPM_CONFIG_CACHE`, and `GRADLE_USER_HOME`; assert eight positive-overlap intervals and eight distinct path/port/lease identities. The test name must say `local_process`, and the result must explicitly state that this does not qualify Android/device execution.

- [ ] **Step 4: Verify bounded failure and recovery.** Run one worker that exits nonzero and one worker that exceeds the timeout. Assert nonzero fleet status, exact failure classification, cleanup completion, and no stale lease/workspace. Create a foreign mode-0700 directory and a live-owner marker, call `recover()`, and assert both remain untouched.

Run the bounded acceptance suite:

```bash
GIT_TERMINAL_PROMPT=0 python3 -B -m unittest tests.test_workflow_fleet -v
```

Expected: all fleet tests pass; warm reuse is below 2 seconds, 1,000 cycles leave zero leakage, and eight local workers overlap. These are local-process acceptance results only and must not be reported as device qualification.

## Task 5: Final verification and handoff

- [ ] **Step 1: Run focused tests and inspect the diff.**

```bash
GIT_TERMINAL_PROMPT=0 python3 -B -m unittest tests.test_workflow_fleet -v
git diff --check -- scripts/workflows/fleet.py tests/test_workflow_fleet.py examples/workflows/fleet_worker.py docs/superpowers/plans/2026-12-26-agent-workflows/fleet.md
```

- [ ] **Step 2: Exercise both entry points without devices.**

```bash
python3 -m scripts.workflows spawn --command python3 examples/workflows/fleet_worker.py --sleep-ms 5
python3 -m scripts.workflows fleet --workers 8 --items 8 --prewarm 8 --command python3 examples/workflows/fleet_worker.py --sleep-ms 10
```

Expected: exit zero, valid JSON summaries, `evidence_scope=local_process`, `device_evidence=false`, and no generated files outside the caller-provided temporary workspace.

- [ ] **Step 3: Report evidence boundaries.** Tell the parent agent the exact files changed, focused test command/results, warm-start measurement, 1,000-cycle leakage result, eight-worker overlap result, and explicitly state that no device, external job, push, release, or commit was performed.

### Self-review checklist

- Spec coverage: Tasks 1–4 cover private workspaces, ports, env isolation, actual suite queue selection, lease/release/recovery, prewarm, bounded pressure/concurrency, subprocess parallelism, `<2 s` warm acceptance, zero leakage in 1,000 cycles, eight simultaneous local RN-shaped workers, and device-evidence separation.
- Placeholder scan: every implementation step has concrete code, a bounded command, and an observable expectation.
- Interface consistency: `WorkItem`, `FleetCoordinator`, `LeaseBroker`, `run_local`, `recover`, and `main(argv)` are introduced in Task 1 and used with the same names in later tasks.
