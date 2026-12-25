# F07 · Expose mixed tool and UI coverage

[All plans](../README.md) · Agent capabilities and evaluation · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Label each step by whether it used a UI control, fixture helper or service API. Declare which routes are allowed.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | v0.4.0 |
| Date added | 2026-12-24 |
| Evidence | [Tests](../../tests/test_experience_route_coverage.py) · [Live check](../../scripts/android_notes.py) |

**Required when implementing F07.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Give the agent a scoped session and keep permissions, completion checks and budgets in a separate controller.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`
- [`scripts/flow_spec.py`](../../scripts/flow_spec.py) · `FlowSpec`, `parse_flow`. Parse the supplied fixture. Do not use or extend the bundled app profile lists.
- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`

## Input and expected result

Per-step required route and independently recorded executor type → observed UI, service or setup coverage.

**Worked example** · Setup inserts a record. The app shows it, but no Save action ran. A UI-required save test must stay unproved.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "required_route": "ui",
    "inserted_by": "setup",
    "observed": true,
    "actions": []
  },
  "expect": {"route_proven": false, "verified": false}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/route_coverage.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_route_coverage.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Extend an opt-in assertion companion file with required route such as ui, fixture_setup or service_read. Validate step IDs against the frozen flow and reject unknown routes.
4. [x] Record route at the actual adapter boundary, never from an agent claim. Keep data seeding distinct from user input. Compare route and outcome as separate dimensions.
5. [x] Make a direct service write and a real Save tap reach the same final fixture state. Show which route was used for each goal and reject shortcuts in UI-required cases.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · A direct service write cannot satisfy a task that must prove the Save button works.
- [x] **Failure case** · A service mutation followed by a screenshot must not satisfy the required Save gesture. Missing origin remains unverified.
- [x] **[Project independence](../README.md#project-independence)** · Replace the required UI path with another declared action sequence. A setup-only write must still fail to prove that sequence.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_flight_recorder.py).

```sh
python3 -B -m unittest -v tests.test_experience_route_coverage
python3 -B -m unittest -v tests.test_experience_flight_recorder
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- 2026-12-24 · Implemented pure in-memory evaluator `scripts/experience/route_coverage.py` with `load_request` / `write_report_atomic` (symlink ancestor check, `O_NOFOLLOW`, `S_ISREG`, 1 MiB cap, `parse_constant`, duplicate JSON key rejection, `fd_open` cleanup, `fchmod(0o600)`, `fsync`, `os.replace`), strict `schema: 1` validation, secret-key/literal/token-prefix rejection, adapter-boundary route proof separated from outcome proof, worked-example fixture `examples/agents/route-coverage.json`, and fail-then-pass tests `tests/test_experience_route_coverage.py`. Live device execution was not performed (`live_execution: "not_performed"`).

### 2026-12-24 · Release review · v0.4.0

Reopened step 5. Both routes are synthetic records. No Save button was tapped. Next: record a real tap and a service write that reach the same fixture state.

### 2026-12-24 · Live fixture · Unreleased

```sh
python3 -B -m scripts.android_notes --live --check route_coverage
```

Closed step 5. On an Android 15 (API 35) emulator a real Save tap and a direct
service write reached the same state: one commit for A's note 17, the same
text on screen and in the app's database, and nothing pending. The driver
recorded each route where it acted. The tap proved the Save goal. The service
write proved the outcome but not the button, so its run failed.

### 2026-12-24 · Review corrections · Unreleased

The live check compared the two routes with each other. It now compares both with
the wanted text in the service, in the app's database and on screen. The live run
was repeated with the same result.

If a route reaches another state, the report now keeps both states instead of
stopping with a message.

### 2026-12-24 · Third review · Unreleased

That was only true for a state that looked right on screen. A wrong text on screen, or
a save that stayed pending, still stopped the check. Both are reported as a state now,
and the other route still runs. A tap on Save that shows nothing still stops the check.

### 2026-12-24 · Hosted evidence · Unreleased

The live run passed in hosted CI on the Android emulator and on ReDroid, both API 35.
The [saved reports](../../docs/evidence/live-outcomes-167db47/README.md) are from commit `167db47`.

## References

- [MobileWorld](https://arxiv.org/abs/2512.19432) — User interaction and tool-augmented evaluation.
- [Appium · contexts](https://appium.io/docs/en/latest/guides/context/) — Transitions between native and web views.
