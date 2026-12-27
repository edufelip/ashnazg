# H01 · Interrupt a write after acknowledgment

[All plans](../README.md) · Resilience and app lifecycle · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Delay or cut the return path after a local service commits, then inspect the pending UI and outbox.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-24 |
| Evidence | [Tests](../../tests/test_commit_disconnect.py) · [Live check](../../scripts/android_notes.py) |

**Required when implementing H01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use controlled test services, local fixtures and approved debug hooks. Do not inject faults into live provider traffic.

This extends [I63](../../docs/superpowers/plans/2026-12-21-ashnazg/evidence.md#i63). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

**Related inputs** · [B04 · Count effects after a lost reply](../b-outcomes/B04-effect-count.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/http_replay.py`](../../scripts/experience/http_replay.py) · `ReplayTransport`, `derive_seed`
- [`scripts/android_simulated_services.py`](../../scripts/android_simulated_services.py) · `service_receipt`, `validate_service_requests`
- [`scripts/experience/scenarios.py`](../../scripts/experience/scenarios.py) · `Scenario`, `run_parallel`

## Input and expected result

Local fixture endpoint, operation ID and response-cut schedule → pending UI state, committed count and recovery result.

**Worked example** · Persist edit E once, cut the reply, then reconnect. The outbox must clear without a second committed E.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"edit": "E", "fault": "disconnect_after_commit", "reconnect": true},
  "expect": {"committed_edits": ["E"], "outbox": []}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/commit_disconnect.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [x] In `tests/test_commit_disconnect.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Build a loopback-only test handler that persists the operation and signals a barrier before writing its response. Close only the fixture connection at that barrier. Use a healthy response as control.
4. [x] Use the fixture adapter to read its pending indicator and outbox after reconnection. Permit the application’s normal recovery logic, but the test driver must never repeat the original write.
5. [x] Edit a disposable note in the local fixture. Verify a single committed effect and cleared pending state by deadline. Report connection phase separately from data outcome.
6. [x] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [x] **Acceptance** · A single edit survives reconnection exactly once with no permanently pending badge.
- [x] **Failure case** · Dropping the request before commit produces a distinct result. Two commits or a stuck pending badge must fail even if the visible value is correct.
- [x] **[Project independence](../README.md#project-independence)** · Change the operation type, endpoint and pending indicator through the fixture adapter. Detect a second committed effect in both runs.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_simulated_services.py).

```sh
python3 -B -m unittest -v tests.test_commit_disconnect
python3 -B -m unittest -v tests.test_android_simulated_services
```

## Progress log

### 2026-12-24 · Offline and live fixtures · Unreleased

```sh
python3 -B -m unittest -v tests.test_commit_disconnect tests.test_android_simulated_services
python3 -B -m scripts.commit_disconnect examples/resilience/commit-disconnect.json
python3 -B -m scripts.android_notes --live --check commit_disconnect
```

The [service](../../scripts/notes_service.py) stores the edit before it
replies, and cuts one connection before or after that commit. Offline, edit E
was committed once and the outbox cleared after both cuts. A second commit and
a pending mark that never clears both failed although the value was right.

On an Android 15 (API 35) emulator the fixture's own outbox recovered after
both cuts. The driver tapped Save once. `resend-new-operation` failed with
`duplicate_commit` and `never-reconcile` with `stuck_pending`. The app reaches
the service through `adb reverse`, so a real radio or network change was not
tested.

### 2026-12-24 · Review corrections · Unreleased

- The live check read the edit only from the screen, and ignored whose note the
  service had stored. Now the app's database and its screen must both hold the
  edit, and a commit for another owner is unexpected.
- Any error while waiting used to count as a stuck edit. Only a real timeout does
  now. Healthy and stuck apps get the same 8 seconds.
- A failure during setup or cleanup, or Ctrl-C, could leave the `adb reverse`
  forward behind. Each step is now undone even if another one fails.
- For step 6, the sentinel is another tool's forward on the same phone. It is
  still there after every injected failure in
  [the live check's tests](../../tests/test_android_notes.py).

The live run was repeated on the same emulator. All five cases gave the expected
result, also after the changes from the second review listed in
[B01](../b-outcomes/B01-durable-result.md). A test now also covers an app that needs
six seconds to recover.

### 2026-12-24 · Hosted evidence · Unreleased

The live run passed in hosted CI on the Android emulator and on ReDroid, both API 35.
The [saved reports](../../docs/evidence/live-outcomes-167db47/README.md) are from commit `167db47`.

## References

- [Shopify · Toxiproxy](https://github.com/shopify/toxiproxy) — Controlled network degradation.
- [Temporal · activities](https://docs.temporal.io/activity-definition) — Retry semantics and idempotent side effects.
