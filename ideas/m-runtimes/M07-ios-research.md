# M07 · Maintain a non-shipping research boundary

[All plans](../README.md) · Runtime architecture · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Record upstream capability changes separately from Apple software permissions and production eligibility. Review only authorized artifacts.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Lab |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing M07.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Require the same app, assertions and side effects on a reference backend. Gate experiments on licensing and trusted inputs.

This extends [I66](../../docs/superpowers/plans/2026-12-21-ashnazg/ios.md#i66). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/x86sim_pool_probe.py`](../../scripts/x86sim_pool_probe.py) · `private_pool_environment`, `run_probe`
- [`scripts/qualification_modes.py`](../../scripts/qualification_modes.py) · `validate_attempt`, `QualificationLedger`
- [`docs/linux-ios-mcp.md`](../../docs/linux-ios-mcp.md)

## Input and expected result

Upstream revision, dated claim, source link, authorization status and evidence class → non-shipping research note.

**Worked example** · A new upstream benchmark claims a faster launch. Keep its row informational with production eligibility unchanged.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"upstream_launch_ms": 50, "qualified_locally": false},
  "expect": {"informational_only": true, "production_eligible": false}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/ios_research.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_ios_research.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Create a documentation-only catalog for upstream changes and existing permitted observations. Capture restrictions and unanswered questions separately from technical capability. No Apple asset download, tool installation or execution.
4. [ ] Add an offline check that experimental observations cannot populate production eligibility or public release inputs. Keep upstream statements, synthetic tests and approved observed trials distinguishable.
5. [ ] Include one new upstream speed claim and an older local observation. Verify the research summary links both but grants no new runtime support. Record the explicit conditions for a future review.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A faster upstream benchmark or a downloaded binary alone cannot promote the route.
- [ ] **Failure case** · An upstream performance number, installed executable or absent rights record must never unlock automatic routing or distribution.
- [ ] Record a go or stop decision with measured limits and missing evidence. Keep the experiment opt-in. A stop decision belongs under `Deferred` with its rationale.
- [ ] **[Project independence](../README.md#project-independence)** · Ingest two unrelated research records with different source IDs. Neither can change shipping eligibility through its label or score.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_x86sim_pool_probe.py).

```sh
python3 -B -m unittest -v tests.test_experience_ios_research
python3 -B -m unittest -v tests.test_x86sim_pool_probe
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [x86Sim](https://github.com/x86sim/x86sim) — Upstream simulator translation project.
- [Apple · Xcode and Apple SDKs Agreement](https://www.apple.com/legal/sla/docs/xcode.pdf) — Execution and distribution terms for Apple software.
