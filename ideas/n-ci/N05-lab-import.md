# N05 · Import cloud device matrices locally

[All plans](../README.md) · CI portability and economics · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Read existing lab definitions and explain what can be executed locally, what needs hardware and what has no translation.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing N05.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use synthetic workflow files and reports owned by Ashnazg. Read runner names, refs, required cases and triggers from the supplied inputs. Leave external repositories and CI settings untouched.

**Related inputs** · [M01 · Qualify a backend per claim](../m-runtimes/M01-claim-registry.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_plan.py`](../../scripts/suite_plan.py) · `freeze`, `expand`
- [`scripts/experience/matrix.py`](../../scripts/experience/matrix.py) · `expand_profiles`
- [`src/android.rs`](../../src/android.rs) · `ExecutionGate::authorize`, `Registry::route`

## Input and expected result

Exported Android lab matrix with device, language, orientation, SDK and test type → translated local plan plus unmet requirements.

**Worked example** · A two-by-two locale and device matrix must account for four rows even if three are unsupported locally.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "locales": ["en", "pt"],
    "devices": ["phone", "tablet"],
    "local_supported": 1
  },
  "expect": {"planned": 4, "unsupported_locally": 3}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/lab_import.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_lab_import.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Implement a read-only importer for a dated documented JSON subset. Retain original IDs and unknown fields. Expand combinations deterministically with an explicit maximum size.
4. [ ] Match each requirement against observed local capabilities, preserving real-device requirements. Report unsupported OS, locale and runner options without changing the source or defaulting them silently.
5. [ ] Use one eligible guest case, a physical-only scenario and an unavailable language. Show all three in original order and account for expanded case counts. Do not create cloud jobs.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A matrix containing an unsupported locale and physical-only case preserves both as unsatisfied requirements.
- [ ] **Failure case** · A physical camera case cannot be downgraded to a virtual screen-only check. An unknown required option must block translation.
- [ ] Exercise a green and a broken consumer fixture. Record any disagreement with the existing result before proposing changes to required checks.
- [ ] **[Project independence](../README.md#project-independence)** · Replace the profile catalog and language combinations. Expand only the matrix specified by the supplied report.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_plan.py).

```sh
python3 -B -m unittest -v tests.test_experience_lab_import
python3 -B -m unittest -v tests.test_suite_plan
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Google · Test Lab deprecation FAQ](https://firebase.google.com/docs/test-lab/migrate-faq) — Shutdown timeline, billing and migration.
- [Google · Developer Device Platform](https://docs.cloud.google.com/developer-device-platform/overview) — Preview scope for remote devices.
