# M03 · Run lightweight engines in shadow

[All plans](../README.md) · Runtime architecture · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Try supported, trusted host-native app tasks with zero authority over release results. Record semantic or side-effect divergence.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Lab |
| Effort | L · 3–6 weeks |
| Version added | v0.4.0 |
| Date added | 2026-12-23 |
| Evidence | [`scripts/lightweight_shadow.py`](../../scripts/lightweight_shadow.py) · [`tests/test_lightweight_shadow.py`](../../tests/test_lightweight_shadow.py) · [`examples/runtimes/lightweight-shadow.json`](../../examples/runtimes/lightweight-shadow.json) |

**Required when implementing M03.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Require the same app, assertions and side effects on a reference backend. Gate experiments on licensing and trusted inputs.

This extends [I25](../../docs/superpowers/plans/2026-12-21-ashnazg/android.md#i25), [I29](../../docs/superpowers/plans/2026-12-21-ashnazg/android.md#i29). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

**Related inputs** · [M01 · Qualify a backend per claim](M01-claim-registry.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`src/android.rs`](../../src/android.rs) · `ExecutionGate::authorize`, `Registry::route`
- [`scripts/aglose_apksim_experiment.py`](../../scripts/aglose_apksim_experiment.py) · `run_experiment`, `pair_receipts`
- [`docs/android-apksim.md`](../../docs/android-apksim.md)

## Input and expected result

Two independently pinned engine descriptors, trusted fixture artifact and reference result → separate shadow observations per engine.

**Worked example** · An APK needs a second process. An engine lacking that capability reports unsupported and leaves the test unexecuted.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"requires": ["secondary_process"], "supported": ["single_process"]},
  "expect": {"status": "unsupported", "missing": ["secondary_process"], "executed": false}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/lightweight_shadow.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [x] In `tests/test_lightweight_shadow.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Keep Google CLI and aglose configuration, trust decisions and version probes distinct. Preclassify ABI, required services, unsupported splits and multiprocess requirements. Never run an untrusted APK on the host.
4. [x] Run only explicitly eligible fixtures privately, under separate clean roots. Collect the same assertions as the authoritative reference and preserve each unsupported operation. No fallback into the other engine.
5. [x] Compare launch, semantics, pixels and recorded effects by engine. Report setup and maintenance costs and exclude all shadow rows from release gates. Record missing host support as blocked.
6. [x] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [x] **Acceptance** · An unsupported split, service or secondary-process requirement is visible as a capability gap. Neither engine inherits the other’s result.
- [x] **Failure case** · A secondary-process requirement unsupported by one engine must block that trial. Its absence is neither a pass nor a defect in the other engine.
- [ ] Record a go or stop decision with measured limits and missing evidence. Keep the experiment opt-in. A stop decision belongs under `Deferred` with its rationale.
- [x] **[Project independence](../README.md#project-independence)** · Use a second synthetic package with different capability requirements. Report gaps from its manifest and observed engine support.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_contracts.py).

```sh
python3 -B -m unittest -v tests.test_lightweight_shadow
python3 -B -m unittest -v tests.test_experience_contracts
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- 2026-12-23 · Implemented `scripts/lightweight_shadow.py`, synthetic fixture `examples/runtimes/lightweight-shadow.json`, and `tests/test_lightweight_shadow.py`. Verified offline with `RecordingShadowAdapter` (`live_execution: "not_performed"`): untrusted APK refusal with zero adapter calls, distinct engine probes/configs with no fallback, ABI/service/split/secondary-process preclassification, divergence/false-pass reporting, guaranteed `finally:` root cleanup with sentinel survival on adapter failure, project independence (`org.acme.parceltracker`), and opt-in `decision_summary` (`defer`/`stop`, excluded from release gates). Live Google CLI and aglose host execution remain untested in this offline harness.

### 2026-12-24 · Release review · v0.4.0

Reopened the go or stop decision. The tool can recommend `stop` or `defer`, but nobody has recorded a decision with measured limits. Next: record one. A stop decision moves this plan to `Deferred`.

## References

- [aglose · apksim](https://github.com/aglose/apksim) — Published process, ABI and service limitations.
- [Callstack · agent-device](https://github.com/callstack/agent-device) — Multi-platform commands, typed client, remote sessions and replay.
- [Callstack · APKSim adapter](https://agent-device.dev/docs/commands) — Google Android CLI integration as described by a downstream tool.
