# N02 · Share runner bootstrap across repos

[All plans](../README.md) · CI portability and economics · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Let any CI runner check the prerequisites for a chosen Ashnazg backend before building an app.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | S · 1–3 days |
| Version added | Unreleased |
| Date added | 2026-12-23 |
| Evidence | [tests/test_shared_preflight.py](../../tests/test_shared_preflight.py) |

**Required when implementing N02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use synthetic workflow files and reports owned by Ashnazg. Read runner names, refs, required cases and triggers from the supplied inputs. Leave external repositories and CI settings untouched.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/linux_binder.py`](../../scripts/linux_binder.py) · `validate_pool_fixture`, `ensure_nodes`
- [`scripts/redroid.py`](../../scripts/redroid.py) · `validate_host`, `audit_capabilities`
- [`scripts/redroid_action.sh`](../../scripts/redroid_action.sh)
- [`scripts/suite_launch.py`](../../scripts/suite_launch.py) · `LaunchWorker`

## Input and expected result

Platform and pinned supervisor requirements plus local runner facts → versioned ready, blocked or unknown checks.

**Worked example** · With binder support absent and the build stub present, only the two profiles requiring Binder must fail before the stub is invoked.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "requires_binder": {"alpha": true, "beta": true, "gamma": false},
    "binder": false,
    "dry_run": true
  },
  "expect": {"blocked": ["alpha", "beta"], "ready": ["gamma"], "build_calls": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/shared_preflight.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [x] In `tests/test_shared_preflight.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Read the required capabilities from the selected backend profile. Check architecture, compiler, private ports and supported supervisor revision as requested. Check Binderfs and Docker only for profiles that require them. Never print environment values.
4. [x] Provide an explicit dry-run operation with structured reason codes and stable exit status. Check prerequisites before any build. Put repo-specific secret use and trigger guards outside the common contract.
5. [x] Create two synthetic configurations under `examples/` with distinct job names and the same Binder requirement. Add a third configuration without this requirement. Test missing Binderfs and a port conflict before the build stub can run. Keep consumer workflow edits separate from this repository change.
6. [x] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [x] **Acceptance** · A missing Binder prerequisite blocks only profiles that require it. All profiles use the same dry-run check.
- [x] **Failure case** · A missing requirement must block that launch without installing tools, changing host settings or stopping another job. The check must leave all trigger definitions unchanged.
- [x] Exercise a green and a broken consumer fixture. Record any disagreement with the existing result before proposing changes to required checks.
- [x] **[Project independence](../README.md#project-independence)** · Rename the workflow jobs and switch the backend requirements. No fixed repository or runner label may control preflight.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_linux_binder.py).

```sh
python3 -B -m unittest -v tests.test_shared_preflight
python3 -B -m unittest -v tests.test_linux_binder
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-23** · Implemented `scripts/shared_preflight.py` (`SharedPreflightAdapter`, `StaticPreflightAdapter`, `run`, `main`), synthetic fixtures `examples/ci/preflight-{alpha,beta,gamma,worked}.json`, and unit tests in `tests/test_shared_preflight.py` (TDD: confirmed `ImportError` on `tests.test_shared_preflight` before implementation).
  - Command: `timeout 60s python3 -B -m unittest -v tests.test_shared_preflight tests.test_linux_binder`
  - Result: `Ran 20 tests in 0.007s` (`OK`).
  - Untested path: live CI host execution (only offline `StaticPreflightAdapter` and recording fake adapters were exercised).

## References

- [Callstack · agent-device](https://github.com/callstack/agent-device) — Multi-platform commands, typed client, remote sessions and replay.
- [GitHub · workflow artifacts](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts) — Build provenance and artifact attestations.
