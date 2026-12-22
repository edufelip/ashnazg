# B05 · Measure what the checks can catch

[All plans](../README.md) · Proof of the intended outcome · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Run deliberate app defects against the same assertions and report how many defects escape.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing B05.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use disposable fixture data, a separate trusted observer and read-only checks after execution.

**Related inputs** · [B01 · Require a durable result](B01-durable-result.md) · [B02 · Declare forbidden changes](B02-forbidden-changes.md) · [B04 · Count effects after a lost reply](B04-effect-count.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_plan.py`](../../scripts/suite_plan.py) · `freeze`, `expand`
- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`
- [`scripts/experience/scenarios.py`](../../scripts/experience/scenarios.py) · `Scenario`, `run_parallel`

## Input and expected result

Frozen assertions and fixture fault IDs → matrix of detected, escaped, invalid and inconclusive injections.

**Worked example** · Four injected faults, three detected and one escaped must list the escaped fault by ID. Include clean controls separately.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"faults": ["a", "b", "c", "d"], "detected": ["a", "b", "d"]},
  "expect": {"escaped": ["c"], "detected_count": 3, "fault_count": 4}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/check_sensitivity.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_check_sensitivity.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Build clean and broken variants for dropped write, wrong owner, duplicate commit and stale cache. Store each expected assertion ID outside the implementation under test.
4. [ ] Execute the clean control first. Confirm the targeted fault actually fired via a fixture-only marker. Count detection only if the intended assertion fails. Record unrelated crashes separately.
5. [ ] Publish each row and raw denominators. Disable one assertion in a test double to prove escapes are detectable. Preserve clean controls and every first attempt.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Plant wrong owner, stale cache, dropped write and double apply. Each must trip a different named check.
- [ ] **Failure case** · A fault never injected or a fixture startup crash cannot count as detection. A clean baseline failure invalidates that comparison.
- [ ] **[Project independence](../README.md#project-independence)** · Rename fault IDs and bind them to a second set of fixture assertions. Detection must follow the supplied fault-to-assertion map.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_plan.py).

```sh
python3 -B -m unittest -v tests.test_experience_check_sensitivity
python3 -B -m unittest -v tests.test_suite_plan
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Antithesis · simulation](https://antithesis.com/docs/resources/deterministic_simulation_testing/) — Controlled exploration and reproducing schedules.
- [Genie · non-crashing Android bugs](https://arxiv.org/abs/2008.03585) — Independent event insertions and metamorphic testing.
