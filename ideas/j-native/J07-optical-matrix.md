# J07 · Compare simulated and optical camera inputs

[All plans](../README.md) · Native features and real devices · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Render the same fixture at varied angles, brightness and distance and measure differences between physical and injected inputs.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Lab |
| Effort | L · 3–6 weeks |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing J07.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use a small set of dedicated phones for claims that need hardware. Mark every simulated input and account tier.

**Related inputs** · [J02 · Check a QR scan end to end](J02-qr-binding.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_profiles.py`](../../scripts/android_profiles.py) · `observe`, `verify_retained`
- [`scripts/compare_journeys.py`](../../scripts/compare_journeys.py) · `compare`, `decide`
- [`scripts/qualification_modes.py`](../../scripts/qualification_modes.py) · `validate_attempt`, `QualificationLedger`

## Input and expected result

Identical QR fixture IDs, lighting, angle, distance and input mode → matched decode and binding outcomes.

**Worked example** · Matrix of two angles and two light levels yields four physical conditions. One successful injected scan covers none of those four.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "angles": [0, 30],
    "lighting": ["dim", "bright"],
    "injected_successes": 1,
    "physical_trials": []
  },
  "expect": {"physical_conditions": 4, "physical_covered": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/optical_matrix.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_optical_matrix.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Choose a small named condition grid and a stable test phone mount. Use the same generated fixture contents for image injection and a real camera. Record which dimensions apply to each mode.
4. [ ] Interleave trials, bound time to decode and keep first attempts, no-read, wrong target and setup failures distinct. Verify the intended fixture relationship after each successful decode.
5. [ ] Report paired outcomes and uncovered hardware conditions separately. Keep raw camera frames private. Require a documented physical observation before drawing an optical conclusion.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · A decoded image from injection alone never earns an optical reliability claim. Report mismatches by condition.
- [ ] **Failure case** · A perfect injected result with an untested or failed physical counterpart cannot be counted as an optical pass.
- [ ] Record a go or stop decision with measured limits and missing evidence. Keep the experiment opt-in. A stop decision belongs under `Deferred` with its rationale.
- [ ] **[Project independence](../README.md#project-independence)** · Replace the synthetic target and condition matrix. Account separately for every configured physical condition.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_profiles.py).

```sh
python3 -B -m unittest -v tests.test_optical_matrix
python3 -B -m unittest -v tests.test_android_profiles
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [BrowserStack · image injection](https://www.browserstack.com/docs/app-live/media/image-injection) — Camera simulation for images and QR codes.
- [DeviceFarmer](https://github.com/DeviceFarmer) — Self-hosted physical device labs.
