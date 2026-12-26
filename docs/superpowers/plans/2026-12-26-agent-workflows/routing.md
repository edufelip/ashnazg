# Automatic runtime routing

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Select the cheapest runtime supported by qualification, paired shadow results, reset checks and cost evidence.

**Architecture:** The route command evaluates a local JSON request without starting a device.

**Tech Stack:** Python standard library, claim registry and qualification modes.

---

## Scope and file ownership

Only these files are in scope:

- Create `scripts/workflows/routing.py` for strict validation, paired comparisons and selection.
- Create `tests/test_workflow_routing.py` for offline route, shadow and CLI tests.
- Create `examples/workflows/routing.json` — a checked-in offline route example with one trusted candidate, one cheaper divergent candidate, and an explicit qualification reference.
- Create this plan.

Do not modify the existing qualification ledger, claim registry, workflows, Mac code, or release code. The package `__main__.py` entry point may be added by the integration owner; this module itself must work through `routing.main(["route", ...])` and `routing.main(["ios", ...])`.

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

## Task 2: CLI, examples, and acceptance evidence

**Files:**

- Test: `tests/test_workflow_routing.py`
- Modify: `scripts/workflows/routing.py`
- Create: `examples/workflows/routing.json`

- [ ] Run `python3 -B -m unittest tests.test_workflow_routing -v`. Verify the trusted candidate wins and missing evidence prevents promotion.

## Rollback and evidence limits

Rollback removes the routing module, tests, examples and plan. Keep qualification records intact.
