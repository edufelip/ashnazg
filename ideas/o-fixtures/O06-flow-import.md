# O06 · Translate flows with an explicit loss report

[All plans](../README.md) · Portable test data and team workflows · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Import a narrow Maestro or agent-device subset and list every unsupported timing, script or selector construct before use.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-24 |
| Evidence | [tests/test_experience_flow_import.py](../../tests/test_experience_flow_import.py) |

**Required when implementing O06.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Keep fixture construction, local reports and retention under project control. Use synthetic data by default.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/flow_spec.py`](../../scripts/flow_spec.py) · `FlowSpec`, `parse_flow`. Parse the supplied fixture. Do not use or extend the bundled app profile lists.
- [`scripts/experience/replay.py`](../../scripts/experience/replay.py) · `load_runner_artifact`, `replay_runner_artifact`
- [`docs/flows.md`](../../docs/flows.md)

## Input and expected result

Explicit source format, pinned version and a bounded flow file → normalized semantic flow, source map and complete loss report.

**Worked example** · An ID tap and a visibility assertion produce two steps. Adding an unknown script yields a loss report and no runnable flow.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"steps": ["tap_id", "assert_visible", "unknown_script"]},
  "expect": {"unsupported_indices": [2], "runnable": false}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/flow_import.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_flow_import.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Start with literal Maestro ID taps and visibility assertions. Add a separate adapter for a documented agent-device subset. Use a safe parser and refuse executable tags, includes, interpolation or scripts.
4. [x] Map each input command to one or more stable step IDs or an unsupported entry with line number. Preserve assertion ordering, exact text and timing semantics. Reject lossy conversion before execution.
5. [x] Pass supported output through parse_flow and resolve_flow. Compare with an equivalent manually authored fixture and round-trip the portable subset with export_maestro.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · A flow with an unsupported script cannot become a passing shorter flow. A basic supported flow preserves all assertions.
- [x] **Failure case** · A script between two valid taps or an unsupported wait must block the entire executable output while preserving a readable preview of all source steps.
- [x] **[Project independence](../README.md#project-independence)** · Use new package IDs and selectors. The importer must accept the supported subset without requiring any registered app profile.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_flow_spec.py).

```sh
python3 -B -m unittest -v tests.test_experience_flow_import
python3 -B -m unittest -v tests.test_flow_spec
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-24** · Added `scripts/experience/flow_import.py`, its tests, and four `examples/flows/flow-import*` files. It reads two pinned formats: Maestro 2.14.0 YAML and agent-device 0.22.13 `.ad` scripts. Any other version blocks.
  - Rule: an imported step must not be able to pass where the source step would have failed. A stricter step is listed as a difference. Anything else is a loss, and one loss withholds the whole flow.
  - Red step: the tests failed with `ModuleNotFoundError: No module named 'scripts.experience.flow_import'`.
  - Green step: `python3 -B -m unittest -v tests.test_experience_flow_import` → 27 tests OK in 0.03 s. `python3 -B -m unittest -v tests.test_flow_spec` passed, together with the replay and duplicate-fetch suites (34 tests).
  - Lossless: step order, IDs, text, typed values, screenshot names and agent-device `wait` timeouts. Maestro files hold no timeouts, so assertions get the documented 7 seconds.
  - Round trip with `export_maestro`: operations, targets and values survive, and exporting again gives the same YAML. Timeouts and step IDs are not in the exported file. Absence checks need `absence_is_weaker`. Exported text that Maestro reads as a regular expression, such as `Total (3)`, is refused.
  - The YAML reader was compared with PyYAML 6.0.3 on random sources. That run did not contain the line breaks described below, so it missed a defect. The later run replaces it.
  - Removing each of the 37 refusals in turn breaks a test, except one that the next check repeats.
- **2026-12-24** · An independent review found that a step could hide in a comment behind a character that YAML reads as a line break and most editors do not show (a lone carriage return, U+0085, U+2028, U+2029). The importer took it for a comment, so a shorter flow could pass. Such a line now blocks with `hidden_line_break`, and a comment with a character that YAML refuses blocks with `control_character`. The preview also showed secrets of unsupported steps, such as an `env` value or a password in a URL. They are redacted now.
  - `python3 -B -m unittest tests.test_experience_flow_import` → 30 tests OK in 0.04 s. 11 more deliberate defects are each caught by a test. Three went unnoticed at first, so tests were added.
  - The comparison with PyYAML 6.0.3 was repeated with those characters: 2,573,089 random sources, 577,183 of them with a rare line break. The importer accepted 102,690 and read each of them the same way. PyYAML is not the parser that Maestro uses.
- **2026-12-24** · A second review found that a field named `pwd` was not treated as a password field, so the text typed into it was shown. It is redacted now and blocks like `password`.
- **2026-12-24** · A fourth review found that the preview still showed text typed into fields such as `E2E_PASS` and `login_pass`, and commands such as `--password x` in a script step. The importer now also uses the credential check that the project profile, the edit runner and the agent pack share. A step that is redacted always blocks. The check can still miss a credential, and the guide says so. 12 deliberate defects in the changed parts are each caught by a test.
- **2026-12-24** · A fifth review found that this blocked `wait id="password" 5000`, because the timeout was taken for the password. It is imported again. Codes typed into fields such as `pinInput`, `otpInput` and `cvvField` were still shown. They are redacted now and block.
- **2026-12-25** · A sixth review found more typed secrets in the preview. All of these were shown and are redacted now, and the import blocks:
  - text typed into fields with a joined name, such as `pincode`, `userpass`, `cvc` and `securityCode`;
  - named values, such as `pinCode: "4821"` in `launchApp` arguments, `?userPin=4821` in a link and `--pin 4821`;
  - text typed after a step that moves the focus in another way: a `tapOn` inside `runFlow` or `repeat`, `{tapOn: password}`, `"tapOn": password`, and a password field that keeps the focus after `pressKey`.
  - Typing into `mapPin` or `PinIcon` blocks too, although no secret is involved. The guide says so.
- **2026-12-25** · A re-check found more names for one-time codes and PINs, such as `Authentication code`, `confirmationCode`, `6-digit code`, `backupCode`, `pinview`, `mpin` and `mfaInput`. They are redacted and block now. This is a list of names, so a control with an unusual name can still be missed.
- **Not covered** · Neither Maestro nor agent-device was run, and no imported flow ran on a device (`live_execution: "not_performed"`). Their behavior was taken from the documentation and source of the pinned versions. The `import-flow` command is covered by `tests/test_experience_cli.py`.

## References

- [Maestro · output](https://docs.maestro.dev/maestro-flows/workspace-management/test-reports-and-artifacts) — Reports, screenshots and recordings.
- [Callstack · replay and E2E](https://agent-device.dev/docs/replay-e2e) — Recorded scripts and suite execution.
