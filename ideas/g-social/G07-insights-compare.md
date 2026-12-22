# G07 · Offer read-only campaign comparisons

[All plans](../README.md) · Persistent apps and social workflows · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Import approved aggregate insight exports with metric definitions, time zones and windows. Keep account data local.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing G07.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Default to offline previews and synthetic accounts. Treat actual provider eligibility, account consent and each external write as separate decisions.

**Related inputs** · [G02 · Isolate workspaces by provider account](G02-account-binding.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`
- [`scripts/experience/divergence.py`](../../scripts/experience/divergence.py) · `build_report`, `render_html`
- [`scripts/compare_journeys.py`](../../scripts/compare_journeys.py) · `compare`, `decide`

## Input and expected result

Local aggregate exports with account alias, metric definition, timezone, reporting window and granularity → comparable pairs and exclusions.

**Worked example** · A seven-day reach report and seven-day views report cannot be compared even with identical start dates.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"windows_days": [7, 7], "metrics": ["reach", "views"]},
  "expect": {"comparable": false, "reason": "metric_mismatch"}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/insights_compare.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_insights_compare.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Parse a bounded CSV or JSON allowlist. Refuse personal-level rows and unknown identifier columns. Keep each brand in a separate input namespace. Record the provider definition revision.
4. [ ] Normalize window endpoints while retaining original local dates. Compare only equivalent units, definitions, scopes and full periods. Do not add non-additive reach totals or divide by zero.
5. [ ] Load synthetic weekly exports with equal windows and one mismatched metric. Return raw values, permitted deltas and a reason beside every excluded row. Keep original files unchanged.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Flag mismatched reach and views definitions and prevent a cross-account merge with unequal windows.
- [ ] **Failure case** · Identically named metrics with different denominators or overlapping dates cannot produce a trend. Missing counts do not become zeros.
- [ ] Verify that the test created no real draft, message, upload or post. Keep account credentials out of fixtures and evidence.
- [ ] **[Project independence](../README.md#project-independence)** · Compare two authorized synthetic datasets with different metric labels. Use declared definitions and time windows for compatibility.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_contracts.py).

```sh
python3 -B -m unittest -v tests.test_experience_insights_compare
python3 -B -m unittest -v tests.test_experience_contracts
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Meta · Instagram API collection](https://www.postman.com/meta/instagram/documentation/6yqw8pt/instagram-api) — Professional accounts, publishing, media and access modes.
- [Sentry · replay privacy](https://docs.sentry.io/platforms/android/session-replay/privacy/) — Masking limitations on custom-drawn content.
