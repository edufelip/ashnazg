# L05 · Add a browser spectator mode

[All plans](../README.md) · CLI, desktop, browser and IDE · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Stream one approved session with input, camera and microphone disabled by default and stop immediately on revocation.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing L05.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use a shared read model with no device authority. Add live input through the session owner only after review.

This extends [I49](../../docs/superpowers/plans/2026-12-21-ashnazg/experience.md#i49), [I74](../../docs/superpowers/plans/2026-12-21-ashnazg/experience.md#i74). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

**Related inputs** · [F01 · Give tools an explicit action scope](../f-agents/F01-action-scope.md) · [C08 · Show who can see each artifact](../c-debugging/C08-export-preview.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/dev_viewer.py`](../../scripts/dev_viewer.py) · `preflight`, `launch`
- [`scripts/experience/viewer_pacing.py`](../../scripts/experience/viewer_pacing.py) · `FramePacer`
- [`scripts/session_status.py`](../../scripts/session_status.py) · `normalize_status`

## Input and expected result

Approved session ID, viewer grant, expiry and sanitized frame stream → read-only local video with revocation.

**Worked example** · Revoke viewer 1 at frame 10. Viewer 2 continues through 20. Viewer 1 receives no post-revocation frame.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"viewers": [1, 2], "revoke_after_frame": {"1": 10}, "last_frame": 20},
  "expect": {"last_received": {"1": 10, "2": 20}}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/spectator.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_spectator.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Start with a loopback-only spectator endpoint and a recorded stream. Issue short-lived per-viewer grants bound to one session and epoch. Keep control, camera, audio and clipboard channels disabled.
4. [ ] Send only permitted frames through a bounded latest-frame queue. Isolate slow viewers. On revocation stop emission, clear queues and close that viewer without releasing the underlying device.
5. [ ] Use two local viewer clients. Delay one and revoke it during capture. Measure delivered frames, latency and host overhead while the owner continues work.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · A second viewer watches without taking the control lease. Disconnecting it leaves the run intact.
- [ ] **Failure case** · An expired grant or changed session generation may receive no further frame. A viewer attempting input must trigger no device calls.
- [ ] **[Project independence](../README.md#project-independence)** · Swap guest and viewer identities. Revocation must affect only the matching granted session.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_dev_viewer.py).

```sh
python3 -B -m unittest -v tests.test_spectator
python3 -B -m unittest -v tests.test_dev_viewer
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [AOSP · Cuttlefish WebRTC](https://source.android.com/docs/devices/cuttlefish/webrtc) — Browser control, camera and microphone transport.
- [Limrun · embedded devices](https://docs.limrun.com/platform/embed-simulator) — Reusable live device interface.
