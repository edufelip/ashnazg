# M01 · Qualify a backend per claim

[All plans](../README.md) · Runtime architecture · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Track each supported claim for a specific build and engine. Expire claims on relevant changes.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | v0.4.0 |
| Date added | 2026-12-23 |
| Evidence | [`scripts/experience/claim_registry.py`](../../scripts/experience/claim_registry.py) · [`tests/test_experience_claim_registry.py`](../../tests/test_experience_claim_registry.py) · [`examples/runtimes/claim-registry.json`](../../examples/runtimes/claim-registry.json) |

**Required when implementing M01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Require the same app, assertions and side effects on a reference backend. Gate experiments on licensing and trusted inputs.

This extends [I27](../../docs/superpowers/plans/2026-12-21-ashnazg/android.md#i27), [I58](../../docs/superpowers/plans/2026-12-21-ashnazg/evidence.md#i58). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_compatibility.py`](../../scripts/android_compatibility.py) · `validate_row`, `validate_history`. Supply synthetic rows without relying on historical app records.
- [`src/android.rs`](../../src/android.rs) · `ExecutionGate::authorize`, `Registry::route`
- [`scripts/compare_journeys.py`](../../scripts/compare_journeys.py) · `compare`, `decide`

## Input and expected result

Claim ID, build fingerprint, runtime version, device class, observation method and comparison receipts → eligibility per claim with expiration reason.

**Worked example** · Identical builds on runtime 1 and 2 have distinct observation records. A login pass on 1 is insufficient for camera on 2.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"qualified": [["runtime1", "login"]], "requested": ["runtime2", "camera"]},
  "expect": {"qualified": false, "missing_claim": "camera"}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/claim_registry.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_claim_registry.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Create a versioned companion registry keyed by all qualification dimensions. Define independent claims for login, native map updates, optical camera and device integrity. Require matching reference and candidate evidence.
4. [x] Invalidate only affected claims when an input changes. Suspend a claim on a false pass or incomplete reset. Never combine partial rows into global support. Initially expose decisions in a read-only plan.
5. [ ] Use a test device with real login evidence but simulated camera data. Show why login is eligible and camera must be routed elsewhere. Confirm the existing default router is unchanged.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · Promote basic login on a guest and leave camera and integrity checks on the physical device.
- [x] **Failure case** · A pass from an older SDK must not qualify a changed map dependency. A single contradictory reference suppresses that route immediately.
- [x] **[Project independence](../README.md#project-independence)** · Change app, build and backend IDs independently. A claim must never pass solely because a familiar name appears.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_compatibility.py).

```sh
python3 -B -m unittest -v tests.test_experience_claim_registry
python3 -B -m unittest -v tests.test_android_compatibility
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- 2026-12-23 · Implemented `scripts/experience/claim_registry.py`, CLI subcommand `python3 -B -m scripts.experience claim-registry`, fixture `examples/runtimes/claim-registry.json`, and `tests/test_experience_claim_registry.py`. Verified offline in-memory evaluation, selective dependency/runtime/build expiration, false-pass and incomplete-reset suspension, guest-vs-physical routing, project independence (`org.acme.parceltracker`), and determinism across `PYTHONHASHSEED=1` vs `2` (`live_execution: "not_performed"`). Live default-router promotion remains outside this read-only plan.

### 2026-12-24 · Release review · v0.4.0

Reopened step 5. The login evidence is a synthetic registry entry. Next: supply login evidence from a real test device and repeat the routing check.

## References

- [ReDroid](https://github.com/remote-android/redroid-doc) — Linux Android containers and GPU options.
- [DeviceFarmer](https://github.com/DeviceFarmer) — Self-hosted physical device labs.
- [Android · build-managed devices](https://developer.android.com/studio/test/managed-devices) — Optimized automated test devices.
