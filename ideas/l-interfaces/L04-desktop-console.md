# L04 · Build a desktop debugging workspace

[All plans](../README.md) · CLI, desktop, browser and IDE · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Dock a local mirror, source-linked inspector and logs with keyboard navigation and a clear input owner.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing L04.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use a shared read model with no device authority. Add live input through the session owner only after review.

**Related inputs** · [F01 · Give tools an explicit action scope](../f-agents/F01-action-scope.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/dev_viewer.py`](../../scripts/dev_viewer.py) · `preflight`, `launch`
- [`scripts/dev_session.py`](../../scripts/dev_session.py) · `validate_prerequisites`, `run_supervisor`
- [`scripts/session_status.py`](../../scripts/session_status.py) · `normalize_status`

## Input and expected result

Local session and generation, mirror endpoint, current semantic target and sanitized logs → synchronized desktop panels.

**Worked example** · Start a drag on A and switch to B before release. Both counters must remain unchanged by the stale release.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"events": ["start_drag_A", "select_B", "release"]},
  "expect": {"committed_drags": 0, "counter_A": 0, "counter_B": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/desktop_console.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_desktop_console.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Prototype one desktop window using the existing local viewer launch contract. Use read-only mirroring, a session picker and a semantic inspector. Route intentional control only through the lease owner.
4. [ ] Bind queued events to current owner and generation. On selection change detach old listeners, discard pending gestures, clear frame and log caches and require a new snapshot before enabling interaction.
5. [ ] Open two synthetic sessions with different counters. Switch rapidly and close the viewer. Check focus by keyboard, cleanup of owned viewer handles and survival of both sessions.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · Switch projects while a gesture is pending. The new app never receives that gesture.
- [ ] **Failure case** · A pending gesture from A may not touch B. A non-read-only mirror must be refused until there is only one authorized input path.
- [ ] **[Project independence](../README.md#project-independence)** · Use two unrelated window titles and fixture identities. Route input by current session ownership.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_dev_viewer.py).

```sh
python3 -B -m unittest -v tests.test_desktop_console
python3 -B -m unittest -v tests.test_dev_viewer
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Genymobile · scrcpy](https://github.com/genymobile/scrcpy) — Local Android mirroring and control.
- [Maestro Studio](https://github.com/mobile-dev-inc/maestro-studio) — Interactive flow authoring and inspection.
