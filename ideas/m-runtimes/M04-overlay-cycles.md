# M04 · Compare overlay longevity

[All plans](../README.md) · Runtime architecture · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Measure changed blocks, fragmentation and cleanup latency across successive clean clones, including the first.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Lab |
| Effort | L · 3–6 weeks |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing M04.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Require the same app, assertions and side effects on a reference backend. Gate experiments on licensing and trusted inputs.

This extends [I11](../../docs/superpowers/plans/2026-12-21-ashnazg/pool.md#i11). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/redroid_pool.py`](../../scripts/redroid_pool.py) · `CloneEngine`, `RedroidPool`
- [`scripts/fleet_accounting.py`](../../scripts/fleet_accounting.py) · `process_identity`, `observe`
- [`scripts/guest_isolation.py`](../../scripts/guest_isolation.py) · `observation`, `wait`

## Input and expected result

Immutable signed-out template digest, clone method and deterministic write trace → allocated bytes, cleanup cost and isolation per cycle.

**Worked example** · Put marker n in writable clone n. At the beginning of cycle n+1 it must be absent and the template digest unchanged.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"cycles": 50, "write_marker_each_cycle": true},
  "expect": {"leaked_markers": [], "template_changed": false, "cycles_checked": 50}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/overlay_cycles.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_overlay_cycles.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Create a private test template with known sentinels. Measure logical size, allocated blocks and free space separately. Compare an explicitly supported clone method to full copy under the same storage conditions.
4. [ ] Run 50 bounded write, verify, remove and reacquire cycles. Record residual bytes, clone and cleanup duration and template checksum for every cycle. Stop on unexpected ownership or capacity pressure.
5. [ ] Verify reclaimed space against an idle control and check every new clone for the previous cycle’s marker. Report filesystem limitations including shared-block accounting uncertainty.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · Run 50 synthetic write cycles and account for retained disk growth and reset correctness.
- [ ] **Failure case** · An undeletable clone or inherited marker quarantines the slot. Sparse file length alone cannot be reported as physical cost.
- [ ] Record a go or stop decision with measured limits and missing evidence. Keep the experiment opt-in. A stop decision belongs under `Deferred` with its rationale.
- [ ] **[Project independence](../README.md#project-independence)** · Repeat the cycle test in a different temporary root with unrelated seed contents. Check isolation without assuming particular application files.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_redroid_pool.py).

```sh
python3 -B -m unittest -v tests.test_overlay_cycles
python3 -B -m unittest -v tests.test_redroid_pool
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [AOSP · Cuttlefish multi-tenancy](https://source.android.com/docs/devices/cuttlefish/multi-tenancy) — Per-instance writable overlays.
- [Antithesis · simulation](https://antithesis.com/docs/resources/deterministic_simulation_testing/) — Controlled exploration and reproducing schedules.
