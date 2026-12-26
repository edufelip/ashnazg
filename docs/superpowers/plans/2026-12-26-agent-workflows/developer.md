# Developer Workflows Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Provide a zero-configuration, review-gated developer CLI that proposes a project profile, discovers Maestro/Detox/agent-device entry points, runs an approved first test, and watches edits with instant feedback and a safe full fallback.

**Architecture:** `scripts/workflows/developer.py` is a stdlib-only boundary. `init` reads the checkout and reuses `scripts.experience.project_profile` without executing project code; it emits a reviewable config. `test` executes only a reviewed argv list and writes a receipt. `watch` translates the reviewed config into the existing `edit_runner` request, uses its edit selection/stale-source protections, and records Fast Refresh versus full-fallback evidence. `scripts/workflows/__main__.py` only dispatches the package verbs to this module.

**Tech Stack:** Python 3 standard library, existing `scripts.experience.project_profile`, `scripts.experience.edit_plan`, `scripts.edit_runner`, JSON fixtures, `unittest`.

---

### Task 1: Define the review-gated developer interface

**Files:**
- Create: `scripts/workflows/developer.py`
- Create: `scripts/workflows/__main__.py`
- Test: `tests/test_workflow_developer.py`

- [ ] **Step 1: Write failing tests for the public API and trust boundary.**

```python
def test_init_is_offline_and_emits_review_required_config():
    report = developer.init_project(FIXTURE_ROOT)
    assert report["live_execution"] == "not_performed"
    assert report["config"]["reviewed"] is False
    assert report["config"]["commands"] == {}

def test_test_rejects_unreviewed_config_without_starting_a_process():
    result = developer.test_project({"schema": 1, "reviewed": False, "root": str(FIXTURE_ROOT)})
    assert result["status"] == "blocked"
    assert result["reason"] == "review_required"
```

Run: `python3 -B -m unittest -v tests.test_workflow_developer.DeveloperWorkflowTests.test_init_is_offline_and_emits_review_required_config tests.test_workflow_developer.DeveloperWorkflowTests.test_test_rejects_unreviewed_config_without_starting_a_process`
Expected: FAIL because the developer workflow module and trust gate do not exist.

- [ ] **Step 2: Implement bounded JSON parsing, `init_project`, reviewed-config validation, `test_project`, and package dispatch.** Never use `shell=True`; reject non-list argv, symlinked config/roots, credential-like command text, and missing `reviewed: true`. `init` must only read known files and may write a new config when `--out` is supplied.

- [ ] **Step 3: Run the focused tests and CLI help.**

Run: `python3 -B -m unittest -v tests.test_workflow_developer.DeveloperWorkflowTests.test_init_is_offline_and_emits_review_required_config tests.test_workflow_developer.DeveloperWorkflowTests.test_test_rejects_unreviewed_config_without_starting_a_process && python3 -m scripts.workflows --help`
Expected: 2 tests pass and help lists `init`, `test`, and `watch`.

### Task 2: Add project profiling and runner discovery

**Files:**
- Modify: `scripts/workflows/developer.py`
- Test: `tests/test_workflow_developer.py`
- Create: `examples/workflows/developer-init.json`

- [ ] **Step 1: Add a failing fixture-backed discovery test.** Read `examples/adoption/project-profile-gradle`, `fixtures/maestro`, `fixtures/detox`, and `examples/flows/flow-import-agent-device.ad`; assert that the report includes the selected project profile status, runner names, exact relative entry points, and only proposed commands.

- [ ] **Step 2: Reuse `project_profile.load_request`/`evaluate` and implement deterministic discovery.** Discover package scripts and only literal files under bounded, non-generated directories. Report `maestro`, `detox`, and `agent-device` independently; no runner is considered installed merely because a name appears in an arbitrary file. Include a `runtime_suggestions` list with profile candidates, package manager, and missing review decisions.

- [ ] **Step 3: Save a reviewable example and verify idempotence.**

Run: `python3 -m scripts.workflows init examples/adoption/project-profile-gradle --variant northTrialDebug --out examples/workflows/developer-init.json`
Expected: JSON has `reviewed: false`, `live_execution: "not_performed"`, stable sorted discovery, and no command has run.

### Task 3: Implement approved first-test execution and receipts

**Files:**
- Modify: `scripts/workflows/developer.py`
- Test: `tests/test_workflow_developer.py`
- Create: `examples/workflows/developer-test.json`

- [ ] **Step 1: Write failing tests for dry-run, successful argv execution, timeout, and receipt contents.** Use a temporary fixture command `[sys.executable, "-c", "print('developer-fixture-pass')"]`; assert that unreviewed configs remain blocked and reviewed configs produce `status`, `argv`, `duration_ms`, `output_tail`, `live_execution`, and a config hash.

- [ ] **Step 2: Implement bounded `subprocess.run` execution.** Execute exactly the reviewed argv array in the reviewed root, with no shell, no environment mutation beyond inherited safe variables, a configurable timeout capped at 600 seconds, and output capped at 2,000 characters. Write receipts atomically to a new path and refuse overwrites.

- [ ] **Step 3: Verify the end-to-end fixture command.**

Run: `python3 -m scripts.workflows test examples/workflows/developer-test.json --receipt /tmp/ashnazg-developer-test.json`
Expected: exit 0, output contains `developer-fixture-pass`, and the receipt says `status: passed`, `live_execution: performed`.

### Task 4: Implement watch, Fast Refresh stale detection, and full fallback

**Files:**
- Modify: `scripts/workflows/developer.py`
- Test: `tests/test_workflow_developer.py`
- Create: `examples/workflows/developer-watch.json`

- [ ] **Step 1: Write failing tests for edit selection, stale Fast Refresh, and fallback receipt.** Use a scripted edit-runner simulation with a JS save followed by a source rewrite during the refresh command. Assert `edit_mode: refresh`, a stale reason, `fast_refresh: stale`, and a recorded `fallback: full` recommendation/receipt. Native edits must resolve to `native_rebuild` and never be mislabeled as a refresh.

- [ ] **Step 2: Translate the reviewed watch config to `edit_runner.run`.** Reuse `scripts.experience.edit_plan` layout and `scripts.edit_runner.ScriptedAdapter` for simulation; use `LocalAdapter` only for an explicitly reviewed live config. Keep Fast Refresh captions/metadata steady, detect source mismatch from edit-runner receipts, and choose the configured full command on stale content. Do not reset app data or run device commands implicitly.

- [ ] **Step 3: Verify the fixture watch flow and receipt.**

Run: `python3 -m scripts.workflows watch examples/workflows/developer-watch.json --dry-run --receipt /tmp/ashnazg-developer-watch.json`
Expected: exit 0 or an explicit inconclusive exit for the simulated stale branch, with JSON showing the selected edit mode, stale reason, fallback decision, and `cleanup_verified: true`.

### Task 5: Acceptance and regression verification

**Files:**
- Modify: `docs/superpowers/plans/2026-12-26-agent-workflows/developer.md`

- [ ] **Step 1: Run the focused suite and package smoke tests.**

Run: `GIT_TERMINAL_PROMPT=0 python3 -B -m unittest -v tests.test_workflow_developer && python3 -m scripts.workflows init --help && python3 -m scripts.workflows test --help && python3 -m scripts.workflows watch --help`
Expected: all developer tests pass; all three help commands exit 0.

- [ ] **Step 2: Check the time budgets on repo fixtures.** Measure `init` to first dry-run test and a warm second JS edit in the scripted watch harness. Acceptance is `<5 minutes` from checkout to the first test plan and `<5 seconds` per warm JS edit in the offline harness; report actual measurements rather than claiming device performance.

- [ ] **Step 3: Complete this acceptance checklist.**

- [ ] `init` works without a device, network, package install, or project command.
- [ ] Unreviewed configs cannot execute a command; reviewed argv is never interpreted by a shell.
- [ ] Project profile reuse and Maestro/Detox/agent-device discovery are deterministic and reviewable.
- [ ] `test` writes a non-overwriting receipt for pass, fail, timeout, and blocked states.
- [ ] `watch` reuses edit selection, identifies stale Fast Refresh, and records a full fallback without hiding the original receipt.
- [ ] First-test and warm-edit timing evidence is recorded from fixtures.
