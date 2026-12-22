# A02 · Generate a project profile

[All plans](../README.md) · Installation and adoption · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Infer candidate build, app ID, launch target and test command from a trusted checkout. Emit a reviewable local file.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing A02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Start with the released binary, pinned source and two empty developer homes. Keep downloads explicit.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/dev_app.py`](../../scripts/dev_app.py) · `acceptance_checklist`
- [`scripts/android_bundle_check.py`](../../scripts/android_bundle_check.py) · `select_expected_members`, `check_bundle`
- [`docs/real-app-development.md`](../../docs/real-app-development.md)

## Input and expected result

Trusted project root and explicit variant hint → sorted candidate application IDs, build arguments, test arguments and unresolved choices.

**Worked example** · applicationId=com.demo and DEV suffix=.dev should produce com.demo.dev. Leave a computed suffix unresolved.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"applicationId": "com.demo", "flavor": "dev", "suffix": ".dev"},
  "expect": {"package": "com.demo.dev"}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/project_profile.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_project_profile.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Parse package scripts and literal Gradle flavor declarations as data. Resolve applicationIdSuffix only for unambiguous literals. Bound traversal to the selected root and skip symlinks, secrets and generated trees.
4. [ ] Group candidates by app, variant and launchable activity. Use the variant selected by the caller. Never infer a preferred flavor from its name. Put unresolved dynamic expressions into a review list. Emit structured argument arrays without shell expansion.
5. [ ] Create small Expo and plain Gradle sample roots. Use distinct flavor names and different module paths. Compare the proposed profiles with each fixture’s declared launch targets. Saving a profile must be explicit and refuse existing files.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Resolve the requested variants in two clean synthetic projects and reject an ambiguous production flavor without running it.
- [ ] **Failure case** · Include a package script that would write a sentinel file if executed. Detection must leave the sentinel absent and two matching flavors undecided.
- [ ] **[Project independence](../README.md#project-independence)** · Use one Gradle module named mobile and one Expo fixture with a different application ID and flavor. Neither root may require a known directory layout.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_dev_app.py).

```sh
python3 -B -m unittest -v tests.test_experience_project_profile
python3 -B -m unittest -v tests.test_dev_app
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Callstack · agent-device](https://github.com/callstack/agent-device) — Multi-platform commands, typed client, remote sessions and replay.
- [Maestro Studio](https://github.com/mobile-dev-inc/maestro-studio) — Interactive flow authoring and inspection.
