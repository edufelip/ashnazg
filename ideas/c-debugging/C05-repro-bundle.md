# C05 · Export a private reproduction package

[All plans](../README.md) · Debugging and reproduction · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Bundle the smallest allowed input recipe, expected state, pinned dependencies and redacted evidence for another machine.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | v0.4.0 |
| Date added | 2026-12-23 |
| Evidence | [tests/test_repro_bundle.py](../../tests/test_repro_bundle.py) |

**Required when implementing C05.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Extend the existing journal and verifier. Correlation needs run IDs, clock bounds and consent for richer traces.

This extends [I54](../../docs/superpowers/plans/2026-12-21-ashnazg/experience.md#i54). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

**Related inputs** · [C08 · Show who can see each artifact](C08-export-preview.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/replay.py`](../../scripts/experience/replay.py) · `load_runner_artifact`, `replay_runner_artifact`
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`
- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`

## Input and expected result

Verified case reference, dependency digests, redacted events and expected state → private archive plus reconstruction instructions.

**Worked example** · Export a seed, a flow and an omitted private APK. Import should verify two files and request one operator input.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"allow": ["seed", "flow"], "private": ["app.apk"]},
  "expect": {"verified": ["seed", "flow"], "required_inputs": ["app.apk"]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/repro_bundle.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [x] In `tests/test_repro_bundle.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Start from the approved artifact inventory. Include a frozen flow and seed, tool revisions and allowlisted relative paths. Record private dependencies by opaque alias and digest only.
4. [x] Write a deterministic archive with size and member-count limits. Verify all entries before extraction in a new private directory. Reject path escapes, links, duplicate members and mismatches.
5. [ ] Provide inspect-only behavior by default. On a second clean checkout show missing inputs and allow offline replay of the synthetic fixture. Any live reproduction must receive a fresh run ID and explicit scope.
6. [x] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · Reopen on a clean PC. Missing private APKs produce a precise request and no substitute build runs.
- [x] **Failure case** · An absent APK gives a missing-input reason without fetching one. A tampered member rejects the entire bundle before any file is installed.
- [x] **[Project independence](../README.md#project-independence)** · Export under one temporary root and import under another with no original repository. List only declared missing dependencies.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_replay.py).

```sh
python3 -B -m unittest -v tests.test_repro_bundle
python3 -B -m unittest -v tests.test_experience_replay
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-23** · Implemented [`scripts/repro_bundle.py`](../../scripts/repro_bundle.py) (`ReproBundleAdapter`, `LocalArchiveAdapter`, `run`) and [`tests/test_repro_bundle.py`](../../tests/test_repro_bundle.py). Verified offline unit and cross-directory archive round-trip tests with `timeout 60s python3 -B -m unittest -v tests.test_repro_bundle tests.test_experience_replay` (21/21 passed, exit 0). Live cross-machine reproduction and real device execution remain untested; status set to `In review` / `Unreleased`.

### 2026-12-24 · Release review · v0.4.0

Reopened step 5 and the acceptance check. The round trip used two directories on one machine. Next: import the package from a second clean checkout, then on a clean PC.

## References

- [Playwright · trace viewer](https://playwright.dev/docs/trace-viewer) — Action timeline with UI state and network context.
- [GitHub · workflow artifacts](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts) — Build provenance and artifact attestations.
