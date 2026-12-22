# J06 · Round-trip through a second app

[All plans](../README.md) · Native features and real devices · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Check file pickers, temporary access and cancellation using a known local file provider and a receiving app.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing J06.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use a small set of dedicated phones for claims that need hardware. Mark every simulated input and account tier.

**Related inputs** · [G04 · Test the share contract offline](../g-social/G04-share-receiver.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_lifecycle_probe.py`](../../scripts/android_lifecycle_probe.py) · `lifecycle_events`, `semantic_state`
- [`scripts/android_control_probe.py`](../../scripts/android_control_probe.py) · `check_current`, `drop_response`
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`

## Input and expected result

Controlled file provider, preexisting attachment ID and selection result → displayed file, byte identity and grant lifetime.

**Worked example** · Pick content B when both files are named image.png. Verify B’s digest, then check a cancelled retry leaves B selected.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "files": [["A", "image.png"], ["B", "image.png"]],
    "events": ["select_B", "cancel"]
  },
  "expect": {"active_id": "B", "digest_matches": "B"}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/file_roundtrip.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_file_roundtrip.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Create an owned provider exposing two fixture files with identical names and distinct digests. Open the picker from a sample app with an existing attachment. Record the starting state.
4. [ ] Cancel once and verify no change. Return one file, read it through the provided temporary access and show its known marker. Release owned grants after the required read.
5. [ ] Check behavior after reopening and after deliberate revocation using the expected import or reference semantics. Verify only the chosen item is retained.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · Cancel preserves the previous attachment. A successful return shows only the selected file.
- [ ] **Failure case** · A URI for the other file must fail content identity even when its display name matches. Cancellation cannot discard the existing item.
- [ ] **[Project independence](../README.md#project-independence)** · Switch the picker authority and filenames. Compare the selected content against the supplied digest in both tests.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_lifecycle_probe.py).

```sh
python3 -B -m unittest -v tests.test_file_roundtrip
python3 -B -m unittest -v tests.test_android_lifecycle_probe
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Android · sharing](https://developer.android.com/develop/ui/compose/sharing/send) — Sharesheet and URI grants.
- [Appium · contexts](https://appium.io/docs/en/latest/guides/context/) — Transitions between native and web views.
