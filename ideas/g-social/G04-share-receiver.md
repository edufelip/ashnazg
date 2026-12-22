# G04 · Test the share contract offline

[All plans](../README.md) · Persistent apps and social workflows · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Send test media to a controlled receiver app that checks item order, MIME types, readable content and grant expiry.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing G04.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Default to offline previews and synthetic accounts. Treat actual provider eligibility, account consent and each external write as separate decisions.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_lifecycle_probe.py`](../../scripts/android_lifecycle_probe.py) · `lifecycle_events`, `semantic_state`
- [`scripts/android_control_probe.py`](../../scripts/android_control_probe.py) · `check_current`, `drop_response`
- [`docs/flows.md`](../../docs/flows.md)

## Input and expected result

Owned sender and receiver packages, fixture media and intended item order → received MIME types, read checks and expiry observations.

**Worked example** · Send [red.png,blue.png] to the test receiver. Reverse them without changing the count. Report the first position mismatch.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"sent": ["red.png", "blue.png"], "received": ["blue.png", "red.png"]},
  "expect": {"matches": false, "first_mismatch_index": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/share_receiver.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_share_receiver.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Add a disposable Android receiver fixture for SEND and SEND_MULTIPLE. Have it record ordinal, declared type, byte digest and read outcome from each content URI in an isolated temp area.
4. [ ] Share two synthetic media items only to the owned receiver. Compare order and digest with the precomputed fixture manifest. Explicitly revoke test access and attempt a fresh read.
5. [ ] Capture receiver-visible results before and after revocation. Assert no external app was opened. Clean only the fixture provider’s own grants and files.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · A two-image share arrives in order. A stale URI or missing second image fails without opening a social app.
- [ ] **Failure case** · Suppress the second URI or grant no read access. Either must fail the contract even if the receiver activity launched.
- [ ] Verify that the test created no real draft, message, upload or post. Keep account credentials out of fixtures and evidence.
- [ ] **[Project independence](../README.md#project-independence)** · Test two synthetic receiver IDs selected by the fixture. Deliver only to the explicitly configured receiver.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_lifecycle_probe.py).

```sh
python3 -B -m unittest -v tests.test_share_receiver
python3 -B -m unittest -v tests.test_android_lifecycle_probe
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Android · sharing](https://developer.android.com/develop/ui/compose/sharing/send) — Sharesheet and URI grants.
- [Meta · Instagram API collection](https://www.postman.com/meta/instagram/documentation/6yqw8pt/instagram-api) — Professional accounts, publishing, media and access modes.
