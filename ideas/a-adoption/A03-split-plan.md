# A03 · Explain the smallest valid install

[All plans](../README.md) · Installation and adoption · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Give a per-device split install plan with required language, density and ABI pieces and their combined size.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Later |
| Effort | S · 1–3 days |
| Version added | v0.4.0 |
| Date added | 2026-12-24 |
| Evidence | [tests/test_experience_split_plan.py](../../tests/test_experience_split_plan.py) |

**Required when implementing A03.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Start with the released binary, pinned source and two empty developer homes. Keep downloads explicit.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_bundle_check.py`](../../scripts/android_bundle_check.py) · `select_expected_members`, `check_bundle`
- [`scripts/android_abi_estimate.py`](../../scripts/android_abi_estimate.py) · `estimate`, `verify_single_abi_output`
- [`src/apk_doctor.rs`](../../src/apk_doctor.rs) · `diagnose`

## Input and expected result

Archive inventory plus device SDK, ABIs in preference order, locales and density → required splits, summed bytes and missing modules.

**Worked example** · base=40 MiB, x86_64=12 MiB, arm64=14 MiB and pt=2 MiB on x86_64 with pt yield 54 MiB before any density split.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "mib": {"base": 40, "x86_64": 12, "arm64": 14, "pt": 2},
    "abi": "x86_64",
    "locale": "pt",
    "required_modules": ["base"]
  },
  "expect": {"selected": ["base", "x86_64", "pt"], "total_mib": 54}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/split_plan.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_split_plan.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Read bounded bundletool metadata from an approved local .apks or exported inventory. Index base, features and configuration splits by module. Verify identical package and version before selection.
4. [x] Resolve required feature dependencies, choose compatible ABI and density splits and merge configured locales. Count each selected artifact once. Refuse unsupported delivery modes.
5. [ ] Use one universal and one split fixture. Compare the selected files against bundletool extraction for a pinned device spec. Distinguish compressed bytes from installed size.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · Remove a needed split and see the missing component before installation.
- [x] **Failure case** · Remove the required native split but leave an incompatible ABI present. Report the absent ABI and return no executable plan.
- [x] **[Project independence](../README.md#project-independence)** · Change the archive package, split names and device spec. Verify selection follows metadata and required modules.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_bundle_check.py).

```sh
python3 -B -m unittest -v tests.test_experience_split_plan
python3 -B -m unittest -v tests.test_android_bundle_check
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-24** · Implemented offline per-device split install planner in `scripts/experience/split_plan.py`, fixture in `examples/adoption/split-plan.json`, and tests in `tests/test_experience_split_plan.py` (fail-then-pass: initial import error before implementation, then 16/16 passing after implementation and zip-bomb threshold fix for small test entries).
  - Commands verified:
    - `timeout 60s python3 -B -m unittest -v tests.test_experience_split_plan` → `Ran 16 tests in 0.011s` / `OK`.
    - `timeout 60s python3 -B -m unittest -v tests.test_android_bundle_check` → `Ran 5 tests in 0.002s` / `OK`.
  - Live execution (`bundletool` CLI invocation and device installation) was not exercised (`live_execution: "not_performed"`). Status set to `In review` (`Version added: Unreleased`).

### 2026-12-24 · Release review · v0.4.0

Reopened step 5. The selection was checked against a file list written into the fixture. `bundletool` was never run. Next: compare with its extraction for one pinned device spec.

## References

- [Google · bundletool](https://github.com/google/bundletool) — Matching split APKs to a device.
- [Expo · update compatibility](https://docs.expo.dev/eas-update/runtime-versions/) — Native runtime and update matching.
