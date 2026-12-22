# J08 · Track reference-device drift

[All plans](../README.md) · Native features and real devices · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Fingerprint major OS build, service availability and device health at run start without storing personal identifiers.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing J08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use a small set of dedicated phones for claims that need hardware. Mark every simulated input and account tier.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_compatibility.py`](../../scripts/android_compatibility.py) · `validate_row`, `validate_history`. Supply synthetic rows without relying on historical app records.
- [`scripts/session_status.py`](../../scripts/session_status.py) · `normalize_status`
- [`scripts/qualification_modes.py`](../../scripts/qualification_modes.py) · `validate_attempt`, `QualificationLedger`

## Input and expected result

Pseudonymous device slot, OS build, service versions and health observations → changed facts and expired claim IDs.

**Worked example** · A services update invalidates a Play-dependent test. An unchanged local text-only assertion remains eligible.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "changed": ["play_services"],
    "dependencies": {"login": ["play_services"], "text": []}
  },
  "expect": {"invalidated": ["login"], "retained": ["text"]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/device_drift.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_device_drift.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Define a bounded profile using a local alias, API level, OS build, package capability versions and thermal class. Exclude serial numbers, SIM information and user accounts.
4. [ ] Map each verified claim to its required fact set. Compare normalized facts before the next reservation. Invalidate only dependent claims and mark missing observations unknown.
5. [ ] Simulate a Play services change and an OS update. Verify the generated requalification list covers affected services without rerunning independent offline checks.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · An OS change expires only affected reference evidence and triggers a small requalification set.
- [ ] **Failure case** · An unchanged model name with a new OS build cannot reuse outdated OS-specific evidence. A missing temperature sensor must not imply a cool device.
- [ ] **[Project independence](../README.md#project-independence)** · Change the dependency graph and identities. Invalidate only claims that rely on the changed capability.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_compatibility.py).

```sh
python3 -B -m unittest -v tests.test_device_drift
python3 -B -m unittest -v tests.test_android_compatibility
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [DeviceFarmer](https://github.com/DeviceFarmer) — Self-hosted physical device labs.
- [Google · Play Integrity verdicts](https://developer.android.com/google/play/integrity/verdicts) — Device and app environment signals.
