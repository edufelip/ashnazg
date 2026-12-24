# N06 · Offer explicitly budgeted overflow

[All plans](../README.md) · CI portability and economics · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Estimate queue wait versus an optional remote job. Require a cost cap and a reviewed artifact allowlist before sending anything.

| Tracking | Value |
| --- | --- |
| Status | Implemented |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | v0.4.0 |
| Date added | 2026-12-24 |
| Evidence | [tests/test_experience_overflow_plan.py](../../tests/test_experience_overflow_plan.py) |

**Required when implementing N06.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use synthetic workflow files and reports owned by Ashnazg. Read runner names, refs, required cases and triggers from the supplied inputs. Leave external repositories and CI settings untouched.

**Related inputs** · [M01 · Qualify a backend per claim](../m-runtimes/M01-claim-registry.md) · [C08 · Show who can see each artifact](../c-debugging/C08-export-preview.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/fleet_benchmark.py`](../../scripts/fleet_benchmark.py) · `metrics`, `aggregate`
- [`scripts/suite_queue.py`](../../scripts/suite_queue.py) · `Job`, `pick`
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`

## Input and expected result

Forecast queue wait, provider availability, unit prices, data-transfer permissions and budget → local-only or proposed overflow plan.

**Worked example** · Estimated provider cost 3 units against an approved limit of 2 yields local-only, even if the cloud queue is empty.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"estimate": 3, "approved_limit": 2, "queue": 0},
  "expect": {"route": "local_only", "cloud_submissions": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/overflow_plan.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_overflow_plan.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Implement a pure estimator using explicit currencies, billable rounding, setup overhead and caps. Require known provider eligibility, reviewed export policy and an operator-supplied spending ceiling.
4. [x] Compare local queue plus execution time with remote preparation and execution. Include uncertainty and reasons. Separate recommendation from booking. Use a disabled mock provider for any dispatch examples.
5. [x] Show estimates for one permitted public fixture, one private build and one stale rate card. Assert no upload, billing request or live reservation during planning.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · An absent billing limit or a private APK without export permission keeps all traffic local.
- [x] **Failure case** · An unknown cost, missing cap, private asset without export permission or revoked consent forces local-only behavior regardless of queue length.
- [x] Exercise a green and a broken consumer fixture. Record any disagreement with the existing result before proposing changes to required checks.
- [x] **[Project independence](../README.md#project-independence)** · Use two synthetic budgets and endpoint policies. Placement must follow each supplied policy with zero actual provider calls.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_fleet_benchmark.py).

```sh
python3 -B -m unittest -v tests.test_experience_overflow_plan
python3 -B -m unittest -v tests.test_fleet_benchmark
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- 2026-12-24: Added pure in-memory overflow planner (`scripts/experience/overflow_plan.py`), three-scenario worked example (`examples/ci/overflow-plan.json`: permitted public fixture, private build denied, stale rate card), and unit tests (`tests/test_experience_overflow_plan.py`). Verified fail-then-pass TDD (`ImportError` before implementation, then green on `tests.test_experience_overflow_plan` and `tests.test_fleet_benchmark`). Next unfinished step: consumer fixture integration check and version assignment.
- 2026-12-24 · Pre-PR review found gaps, each confirmed with a failing test before the fix: `export_permitted: false` was ignored for public artifacts, an empty artifact list passed the allowlist, rounding hid a cost just above the cap, declared uncertainty never affected the decision, an in-budget compact request stayed local without a reason, and very large numbers crashed instead of being rejected. An independent read-only review then found two more, fixed the same way: a minimum charge was not rounded up to whole billing increments, and a batch could hide a stale rate card behind an older scenario date. A second independent check found a neighbouring case, now fixed: a batch without its own date accepted scenarios with different dates. Added the `overflow-plan` subcommand. Exercised a green and a broken consumer fixture: timing and cost estimates match, only the policy gates differ, and `ci_required_checks_changed` stays false, so there is no disagreement to record. `python3 -B -m unittest tests.test_experience_overflow_plan` passed (25 tests). Untested: any real provider or rate card.
- 2026-12-24 · The review of PR #67 found that amounts in different currencies were compared, which added an unfounded `over_budget`, and that the time saved was compared after rounding. Fixed with failing tests first. The routes and billing totals of 60,000 random scenarios match an independent exact-arithmetic check. `python3 -B -m unittest tests.test_experience_overflow_plan` passed (30 tests).

## References

- [Google · Developer Device Platform](https://docs.cloud.google.com/developer-device-platform/overview) — Preview scope for remote devices.
- [DeviceFarmer](https://github.com/DeviceFarmer) — Self-hosted physical device labs.
