# M06 · Delegate Apple builds to a user-owned Mac

[All plans](../README.md) · Runtime architecture · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Keep Apple tooling and simulator execution on an authorized Mac. Expose only queued test requests and sanitized results to Linux.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing M06.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Require the same app, assertions and side effects on a reference backend. Gate experiments on licensing and trusted inputs.

**Related inputs** · [N01 · Normalize external test evidence](../n-ci/N01-external-results.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/xcode_mcp_fixture.py`](../../scripts/xcode_mcp_fixture.py) · `exercise_fixture`, `observe_fixture`
- [`scripts/experience/ios_observation.py`](../../scripts/experience/ios_observation.py) · `produce_ios_observation`
- [`src/session_contract.rs`](../../src/session_contract.rs) · `SessionStatus`, `normalize_status`

## Input and expected result

Operator-configured Mac worker alias, allowlisted test target and build digest → job identity, sanitized XCTest result and cleanup.

**Worked example** · Submit job J with build H twice. Exactly one worker invocation is permitted. Reject J with a different build.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"requests": [["J", "H"], ["J", "H"], ["J", "different"]]},
  "expect": {"invocations": 1, "reused": 1, "rejected": 1}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/apple_worker.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_apple_worker.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Use an existing approved authenticated transport or a local fake. Define only list-capabilities, submit-approved-test, read-result and cancel-owned-job operations. The Mac resolves fixture and simulator paths locally.
4. [ ] Validate target and build digest, reserve a Mac-local test destination and bind requests to one owner. Collect native results on the Mac. Filter all outgoing data through the export policy.
5. [ ] Run a single authorized fixture test, verify the imported result on Linux and check that no SDK, simulator image, signing material or raw home path crossed the boundary.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · Verify an Apple-hosted test and transfer its redacted receipt without copying an Apple runtime.
- [ ] **Failure case** · A replayed job ID or arbitrary command string must not start another job. Network loss must not cause resubmission of a running test.
- [ ] **[Project independence](../README.md#project-independence)** · Use a second approved fixture target and independent job IDs. No personal machine name, checkout or account may be required.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_xcode_mcp_fixture.py).

```sh
python3 -B -m unittest -v tests.test_apple_worker
python3 -B -m unittest -v tests.test_xcode_mcp_fixture
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Apple · Xcode and Apple SDKs Agreement](https://www.apple.com/legal/sla/docs/xcode.pdf) — Execution and distribution terms for Apple software.
- [Sentry · XcodeBuildMCP](https://blog.sentry.io/sentry-acquires-xcodebuildmcp/) — Apple build, test and debug tools for coding agents.
