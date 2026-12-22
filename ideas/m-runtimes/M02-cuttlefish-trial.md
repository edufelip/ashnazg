# M02 · Prototype a Cuttlefish worker

[All plans](../README.md) · Runtime architecture · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Test a separate AOSP guest for platform features and remote interaction unavailable on the container lane.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Lab |
| Effort | L · 3–6 weeks |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing M02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Require the same app, assertions and side effects on a reference backend. Gate experiments on licensing and trusted inputs.

**Related inputs** · [M01 · Qualify a backend per claim](M01-claim-registry.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`src/android.rs`](../../src/android.rs) · `ExecutionGate::authorize`, `Registry::route`
- [`scripts/linux_binder.py`](../../scripts/linux_binder.py) · `validate_pool_fixture`, `ensure_nodes`
- [`scripts/guest_isolation.py`](../../scripts/guest_isolation.py) · `observation`, `wait`

## Input and expected result

Explicit trusted Cuttlefish build, host capability and bounded work directory → isolated trial receipts and go or stop decision.

**Worked example** · Run one reboot probe with a sibling sentinel. A failed start must not change the sibling’s process, port or files.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"owned": "workerA", "sibling": "workerB", "fault": "during_start"},
  "expect": {"ready": false, "sibling_changes": [], "owned_resources_left": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/cuttlefish_trial.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_cuttlefish_trial.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Name a specific unresolved platform feature and a matched reference journey. Check available virtualization, memory, storage and image provenance without provisioning anything. Start with a lifecycle double.
4. [ ] Allocate one instance-specific working root and private endpoints. Use a bounded readiness check before device input and require owner-verified shutdown. Keep automatic backend selection disabled.
5. [ ] On a qualified host compare permission, reboot and multi-window behavior with the reference using identical assertions. Measure total occupied time and cleanup. Stop if no identified gap closes.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · Run a permission, reboot and multi-window scenario. Keep the adapter only if it closes an observed gap within a host budget.
- [ ] **Failure case** · A startup failure must release only the assigned resources. A visually successful trial with an incorrect permission result is ineligible.
- [ ] Record a go or stop decision with measured limits and missing evidence. Keep the experiment opt-in. A stop decision belongs under `Deferred` with its rationale.
- [ ] **[Project independence](../README.md#project-independence)** · Supply a different trusted fixture and instance root. Require explicit host capability and resource limits for that trial.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_linux_binder.py).

```sh
python3 -B -m unittest -v tests.test_cuttlefish_trial
python3 -B -m unittest -v tests.test_linux_binder
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [AOSP · Cuttlefish](https://source.android.com/docs/devices/cuttlefish) — Local and remote virtual Android devices.
- [AOSP · Cuttlefish WebRTC](https://source.android.com/docs/devices/cuttlefish/webrtc) — Browser control, camera and microphone transport.
