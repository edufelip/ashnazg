# Automatic Runtime Routing and Linux iOS Operations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Select the cheapest runtime only when backend qualification, paired shadow evidence, reset state, and cost evidence all support it, and provide an explicit opt-in Linux iOS operation that provisions a private x86Sim pool and verifies reset/recovery without weakening live gates.

**Architecture:** `scripts/workflows/routing.py` is a pure, stdlib-only boundary with two verbs. `route` consumes an immutable JSON request, reuses the existing claim-registry qualification evaluator, compares paired reference/shadow receipts fail-closed, and chooses the lowest-cost eligible backend deterministically. `ios` is blocked unless explicitly opted in, then delegates to the existing help-attested `x86sim_pool_probe.run_probe` through an injectable tool interface and classifies provisioning, reset, stale-handle, and cleanup evidence without turning a pool probe into app qualification.

**Tech Stack:** Python 3 standard library, existing `scripts.experience.claim_registry`, `scripts.qualification_modes`, and `scripts.x86sim_pool_probe`; `unittest` fakes for every subprocess-facing operation. No new service, dependency, shell interpolation, device allocation in tests, or release workflow change.

---

## Scope and file ownership

Only these files are in scope:

- Create `scripts/workflows/routing.py` — strict request validation, paired shadow comparison, cheapest-trusted selection, x86Sim iOS adapter, reliability/recovery checks, and `main(argv) -> int`.
- Create `tests/test_workflow_routing.py` — pure route, shadow, CLI, and injectable iOS tests. The suite must patch subprocess-facing tools and never create a device.
- Create `examples/workflows/routing.json` — a checked-in offline route example with one trusted candidate, one cheaper divergent candidate, and an explicit qualification reference.
- Create `examples/workflows/routing-ios.json` — an opt-in host configuration example using placeholders only; it must not be executable as a live test by itself.
- Create this plan.

Do not modify the existing qualification ledger, x86Sim probe, claim registry, workflows, Mac code, or release code. The package `__main__.py` entry point may be added by the integration owner; this module itself must work through `routing.main(["route", ...])` and `routing.main(["ios", ...])`.

## Input and output contracts

The route JSON has this shape:

```json
{
  "schema": 1,
  "baseline_cost": 1000,
  "qualification": { "schema": 1, "registry": {}, "requests": [] },
  "candidates": [
    {
      "backend_id": "android-vm",
      "cost_ms": 400,
      "trusted": true,
      "shadow": {
        "reference": { "status": "passed", "assertions": { "ready": "passed" } },
        "candidate": { "status": "passed", "assertions": { "ready": "passed" } }
      },
      "reset_verified": true
    }
  ]
}
```

`baseline_cost` is optional for diagnosis but is required to claim the 50% target. A candidate is automatically selectable only when it is trusted, qualified by the existing backend gate for every requested claim (the intersection of eligible backends), has verified reset, and has a complete paired shadow match bound to the same backend, comparison ID, and controls digest. A bare `{"qualified": true}` or precomputed `{"status": "matched"}` is not qualification or shadow evidence. Missing, malformed, or shadow-only evidence is ineligible; it is never converted to zero cost, pass, or success.

The iOS JSON contains `cli`, `upstream`, `root`, `count`, `count_two`, and `expected_version`. It may contain `qualification` and a `reliability` sample. `--live` is required for host execution. The operation returns bounded JSON with `live_execution`, `qualification_scope`, `provisioning`, `recovery`, `reliability`, and `evidence_limits`; it never reports app qualification from pool evidence alone.

## Task 1: Lock the pure route and shadow contracts

**Files:**

- Test: `tests/test_workflow_routing.py`
- Create: `scripts/workflows/routing.py`

- [ ] Write tests first for `paired_shadow_check(reference, candidate)`: equal assertion IDs and statuses, missing IDs, `failed -> passed` false passes, semantic/pixel digest mismatch, effect mismatch, missing digest evidence, and unverified cleanup. Only the complete equal case returns `status == "matched"`.
- [ ] Run `python3 -B -m unittest tests.test_workflow_routing -v`; confirm the new imports fail because the module does not exist.
- [ ] Implement strict bounded mapping validation and `paired_shadow_check`. Preserve sorted assertion IDs and the first evidence limitation. Never call a shadow result `matched` when either arm is missing or inconclusive.
- [ ] Add tests for `select_runtime`: choose the lowest `cost_ms` among trusted, qualified, reset-verified, matched candidates; break equal costs by `backend_id`; reject an untrusted cheaper candidate, a missing qualification result, a false pass, a shadow-only row, and a candidate with incomplete reset.
- [ ] Implement `select_runtime(candidates, *, baseline_cost=None, qualification=None) -> dict`. Reuse `scripts.experience.claim_registry.evaluate` when `qualification` is a raw claim-registry request. Accept a precomputed result only when it contains a passed result and one qualified decision per claim; intersect every decision's `eligible_backends`. Reject bare qualified booleans. Require each paired shadow arm to carry the candidate backend ID, equal comparison ID, and equal controls digest. Return all candidate decisions, selected backend, `savings_ratio`, `cost_target_met`, `automatic`, and `evidence_limits`; do not mutate input.
- [ ] Require `baseline_cost > 0` before computing savings. `automatic` is true only for a selected candidate with complete trust evidence and `savings_ratio >= 0.50`; otherwise return `recommendation == "defer"` while retaining the diagnostic cheapest candidate.

## Task 2: Reuse the existing iOS qualification and x86Sim reset probe

**Files:**

- Test: `tests/test_workflow_routing.py`
- Modify: `scripts/workflows/routing.py`

- [ ] Write tests with an injectable `FakeIosTools` for: no `--live` means no tool call; live execution requires explicit opt-in; a successful x86Sim-shaped receipt reports provisioning and recovery verified; a stale-handle or marker-erasure failure is `inconclusive`/failed and never pass; a remaining two-device lease that is not ready fails recovery; and an exception preserves a bounded error without claiming cleanup.
- [ ] Add a small `IosTools` protocol and `X86SimTools`. The real implementation must call `documented_commands(upstream)` and `run_probe(cli, root, count=..., count_two=..., documented=..., upstream=..., expected_version=...)` from `scripts.x86sim_pool_probe`; it must never construct an unverified command or invoke a shell.
- [ ] Implement `verify_ios_recovery(receipt)` against the existing one-device fields (`reacquired`, `stale_handle_absent`, `marker_erased`, `cleanup == "verified"`) and optional two-device fields (`distinct`, `remaining_ready`, `cleanup == "verified"`). Require every requested run to satisfy the predicate. Retain `recovery.verified == false` and explicit reasons when any field is absent or false.
- [ ] Implement `summarize_reliability(attempts, successful)` with strict integers and no inferred successes. Report `successful`, `attempts`, `success_rate`, `target_successes: 995`, `target_attempts: 1000`, and `target_met`; `target_met` is true only for at least 1,000 attempts and at least 995 successful provisions. A qualified iOS result still requires this observed target plus verified recovery; pool-only evidence remains non-promotable.
- [ ] Implement `run_ios(config, *, tools=None, live=False, memory_reader=None) -> dict`. Refuse live execution without `allow_live_execution == true`, an explicit admitted host reserve with available bytes at least the required bytes, and a fresh `/proc/meminfo` (plus cgroup limit when present) availability check; a caller-declared memory number cannot inflate the live reading. The real `X86SimTools` adapter accepts only an absolute executable named `x86sim`, a regular pinned upstream `docs/USAGE.md`, and a fresh private 0700 root before calling the existing probe. When qualification receipts are provided, validate them through `scripts.qualification_modes.validate_attempt`; when absent, report `qualification_scope == "pool_only"` and keep the outcome non-promotable. Derive reliability only from observed receipt runs; ignore a config-provided denominator and require the observed success rate to remain at least 0.995 for the 1,000-attempt target. The default is `live_execution == "not_performed"`; no live device or external job is touched by unit tests (the optional memory reader is test injection only).

## Task 3: CLI, examples, and acceptance evidence

**Files:**

- Test: `tests/test_workflow_routing.py`
- Modify: `scripts/workflows/routing.py`
- Create: `examples/workflows/routing.json`
- Create: `examples/workflows/routing-ios.json`

- [ ] Add argparse tests that invoke `routing.main(["route", "--input", ...])` and `routing.main(["ios", "--input", ...])`; stdout must be one JSON object, malformed input must return nonzero, and `route` must not call subprocess or network APIs.
- [ ] Implement `main(argv=None) -> int`, accepting the verb as `argv[0]` for both operations. `route` reads one bounded non-symlink JSON file and returns 0 only for `automatic == true`; `ios` requires `--live` for host execution and otherwise returns a blocked, explicit evidence-limit result. Errors are sanitized to a stable one-line JSON error with no credentials or raw subprocess output.
- [ ] Add the route example with `baseline_cost: 1000`, a trusted matched candidate at `400`, and a cheaper `200` candidate whose reference failed/candidate passed pair is rejected as a false pass. Add the iOS example with `/absolute/path/to/x86sim`, `/absolute/path/to/upstream`, `/tmp/owned-ios-root`, `allow_live_execution: false`, and a note in the plan that placeholders require an operator-owned host and fresh private root.
- [ ] Run the focused suite: `python3 -B -m unittest tests.test_workflow_routing -v` and the existing dependencies `python3 -B -m unittest tests.test_qualification_modes tests.test_x86sim_pool_probe tests.test_experience_claim_registry -v`. Also run `python3 -m py_compile scripts/workflows/routing.py` and `git diff --check`.
- [ ] Check acceptance explicitly: the route report exposes whether the selected evidence reaches at least 50% lower measured cost, no candidate with a paired false pass can be selected, and the iOS report exposes whether the observed sample reaches 995/1000 successful provisions plus verified reset/recovery. Offline tests are not evidence of the 50% or 995/1000 live targets; a future host run must use the explicit `--live` flag, the existing x86Sim attestation, and a retained private receipt.

## Rollback and evidence limits

Rollback removes only the new routing module, tests, examples, and this plan. It does not reset or erase any existing x86Sim root. A failed host run keeps its private root and sanitized receipt for diagnosis. Shadow comparisons are advisory until a separately qualified backend claim exists; pool provisioning proves neither app behavior nor release qualification. Missing measurements remain `unknown`, `inconclusive`, or `blocked`, never zero or pass.
