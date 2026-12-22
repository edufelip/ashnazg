# O02 · Detect fixture and service drift

[All plans](../README.md) · Portable test data and team workflows · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Check fixture response contracts against an approved schema and sanitized service examples, including missing error shapes.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing O02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Keep fixture construction, local reports and retention under project control. Use synthetic data by default.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_simulated_services.py`](../../scripts/android_simulated_services.py) · `service_receipt`, `validate_service_requests`
- [`scripts/experience/http_replay.py`](../../scripts/experience/http_replay.py) · `ReplayTransport`, `derive_seed`
- [`scripts/flow_spec.py`](../../scripts/flow_spec.py) · `FlowSpec`, `parse_flow`. Parse the supplied fixture. Do not use or extend the bundled app profile lists.

## Input and expected result

Pinned approved contract, redacted examples and fixture routes → field-level report for success and error variants.

**Worked example** · Contract requires nextCursor as string or null. A fixture returning 17 must name the exact type mismatch.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "contract": {"nextCursor": ["string", "null"]},
    "fixture": {"nextCursor": 17}
  },
  "expect": {"path": "nextCursor", "actual_type": "number", "compatible": false}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/fixture_drift.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_fixture_drift.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Normalize paths and verbs, required properties, nullability, enums, status codes and pagination. Reject unsupported schema constructs explicitly and never fetch external schema references automatically.
4. [ ] Validate fixture examples against the contract. Compare observed permitted examples with fixture coverage. Distinguish incompatible responses, uncovered variants and optional additive changes.
5. [ ] Use a versioned local catalog containing a page response and an error. Change a field type and remove a retry error. Name the route, status and field for each issue.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A changed pagination field blocks the affected fixture before an app test runs.
- [ ] **Failure case** · A 200 fixture cannot conceal a missing 403 variant. No network request or raw service payload belongs in the checked-in report.
- [ ] **[Project independence](../README.md#project-independence)** · Change the endpoint and schema. Report the new field path on mismatch without hard-coded response keys.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_simulated_services.py).

```sh
python3 -B -m unittest -v tests.test_experience_fixture_drift
python3 -B -m unittest -v tests.test_android_simulated_services
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Hypothesis · stateful testing](https://hypothesis.readthedocs.io/en/latest/stateful.html) — Sequences of rules and invariants.
- [WireMock · stateful behavior](https://wiremock.org/docs/stateful-behaviour/) — Scenario states and transitions.
