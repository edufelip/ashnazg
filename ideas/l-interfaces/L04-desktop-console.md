# L04 · Build a desktop debugging workspace

[All plans](../README.md) · CLI, desktop, browser and IDE · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Dock a local mirror, source-linked inspector and logs with keyboard navigation and a clear input owner.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-26 |
| Evidence | [console tests](../../tests/test_workflow_console.py), [console guide](../../docs/workflow-console.md) |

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

1. [x] Create `scripts/workflows/console.py` with `run(request, adapter)`. Inject a recording fixture adapter for the first tests. Keep operational calls behind the explicit trusted adapter and make real execution explicit. Importing the module does no work.
2. [x] In `tests/test_workflow_console.py` add focused `unittest` coverage for the worked example, redaction and denied paths. File-backed CLI tests use a fresh temporary directory and refuse overwrites.
3. [x] Render one local HTML workspace with read-only mirroring, a session model and semantic panels. Route intentional control only through the lease owner and loopback bearer/origin checks.
4. [x] Bind queued events to the current owner and epoch. On a takeover, expiry, disconnect or return, discard pending actions and require a fresh snapshot before enabling agent input.
5. [x] Exercise synthetic session data, keyboard focus-safe rendering, cleanup of the ephemeral server and independent adapter calls in the focused suite.
6. [x] Keep adapter failures bounded and redacted. The CLI fixture remains explicitly offline; live results require a caller-owned trusted adapter.

## Verification

- [x] **Acceptance** · A takeover while an agent command is pending invalidates that command; a human action is accepted only for the active owner and epoch.
- [x] **Failure case** · A pending action cannot touch a new owner. The mirror is read-only until the explicit owner transition and trusted adapter path are present.
- [ ] **[Project independence](../README.md#project-independence)** · Repeat the viewer acceptance with two unrelated live project identities.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_dev_viewer.py).

```sh
python3 -B -m unittest -v tests.test_workflow_console
python3 -B -m unittest -v tests.test_workflow_cli
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-26** · Added the redacted local HTML console, trusted adapter seam, loopback authentication/origin checks and focused stale-input tests. Real-device/browser qualification remains open.

## References

- [Genymobile · scrcpy](https://github.com/genymobile/scrcpy) — Local Android mirroring and control.
- [Maestro Studio](https://github.com/mobile-dev-inc/maestro-studio) — Interactive flow authoring and inspection.
