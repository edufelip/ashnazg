# D08 · Start a targeted run from an edit

[All plans](../README.md) · React Native and daily development · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Trigger a developer-selected small journey after the build is ready and discard results from superseded edits.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-24 |
| Evidence | [tests/test_edit_runner.py](../../tests/test_edit_runner.py) |

**Required when implementing D08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use opt-in debug builds with source maps and disposable services. Keep instrumentation out of production builds.

**Related inputs** · [D01 · Classify an edit before retesting](D01-edit-plan.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/dev_session.py`](../../scripts/dev_session.py) · `validate_prerequisites`, `run_supervisor`
- [`scripts/suite_impact.py`](../../scripts/suite_impact.py) · `select`, `audit`
- [`scripts/metro_pair.py`](../../scripts/metro_pair.py) · `BranchService`, `paired_workers`

## Input and expected result

Saved revision sequence, build readiness marker and selected local case → result for the newest matching revision.

**Worked example** · Saves 5,6,7 arrive before the build for 5 finishes. A late success for 5 must leave revision 7 pending.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"saves": [5, 6, 7], "completed": [5]},
  "expect": {"current": 7, "status": "pending"}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/edit_runner.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [x] In `tests/test_edit_runner.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Watch only opted-in source roots, ignore build output and coalesce related writes. Capture a monotonic generation and the resolved edit plan at the end of each burst.
4. [x] Queue a single run after the matching bundle marker arrives. Supersede queued generations. Allow owned in-flight cleanup to finish and mark stale output as historical.
5. [x] Feed three saves during a delayed fixture build. Check event logs for one current annotation, a separate stale result and no orphaned watcher on exit.
6. [x] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [x] **Acceptance** · Save three times during a build. Only the newest completed revision can annotate the editor.
- [x] **Failure case** · A late success for generation one must never clear a failure on generation three. An unrelated workspace save must not schedule a run.
- [x] **[Project independence](../README.md#project-independence)** · Run with two different source roots and injected build commands. Late results must remain isolated per workspace.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_dev_session.py).

```sh
python3 -B -m unittest -v tests.test_edit_runner
python3 -B -m unittest -v tests.test_dev_session
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

### 2026-12-24 · Runner, real local adapter and command line

Added [`scripts/edit_runner.py`](../../scripts/edit_runner.py), its [tests](../../tests/test_edit_runner.py) and a
[replayable worked example](../../examples/development/edit-runner.json). The tests were written first and failed
because the module did not exist. 34 tests pass in about 2 s on Python 3.14, and also on 3.11 and 3.13.

- **Rules** · One annotation is derived from the newest generation, so a result can only attach to the generation it
  belongs to. The [D01 edit plan](D01-edit-plan.md) classifies every edit since the last verified build. If the edit
  needs more than the request's `build_covers`, nothing runs and the result is `inconclusive`.
- **Marker** · All sources are hashed again after the build and after the test. A change, or a rewrite that ends with
  the same content, makes the result `stale`.
- **Real processes** · Live tests save real files while a real build waits on a named pipe, then check the current
  result, the separate late result and the bundle content. Two live workspaces keep separate results. SIGINT, SIGTERM
  and SIGHUP were each sent to the real command while its build had a child in the same group and a detached child,
  both ignoring SIGTERM. All were gone afterwards. In a separate cleanup test an unrelated process survived.
- **This repository** · In a copied temporary root, with a `py_compile` build of `scripts/experience` and
  `python3 -B -m unittest tests.test_experience_edit_plan` as the test, four saves gave: comment added, passed. Rule
  broken, `test_failed`. Syntax error, `build_failed`. Restored, passed. Each command finished within 0.1 to 0.3 s at
  a 100 ms poll. The first try failed because the copy lacked `tests/fixtures`, and the runner reported it.
- **Test strength** · 24 deliberate faults were put into copies of the module. Six went unnoticed at first, so tests
  were added until all 24 were caught. Both test modules also passed 24 repeats with 12 running at once.

### 2026-12-24 · Changes after an independent review

Each problem got a failing test first. 43 tests pass, also in six copies at once.

- A file that changed and changed back while a command ran was missed. Every check during a command now counts, and
  the check also compares the inode and change times of files, links and folders.
- A build that always rewrites its sources could stop the runner from noticing a real save. It now gets four runs,
  waits for a pause, tries once more and then ends as `inconclusive`. The next save starts again.
- A file that is unreadable for a moment after a step makes the result `stale` instead of ending the workspace.
- A process group that survives is reported once and stays in the report.
- 21 more deliberate faults in the changed parts are all caught.

A second review found that the end of a failed command's output could show `DB_PASSWORD=…`, a GitHub token or a
password in a URL. It is withheld now, with the same check as the project profile. That check can still miss one.

A third review found that this hid the whole output for a common syntax error, because of the words
`Unexpected token`. Only the lines that may show a credential are withheld now, including a value on the next line and
a private key. A line that is cut off at the start of the kept output is dropped, because it can be the end of a
password. The check still hides some ordinary lines, such as `Variable 'token' is never used`.

A fourth review found that one very long line, such as minified output, left the output empty without a word about
it. The report now says that the line was withheld. A password in a printed list of arguments, such as
`['--password', 'x']`, is withheld too, and `Unexpected token 'export'` stays readable.

A fifth review found that the note about the long line was missing when an empty line followed it. It is there now. A
list without quotes, such as `[keytool, -storepass, x]`, is withheld too.

**Remaining gap** · With any `ignore_names`, or in a folder that can hold a file from `ignore_paths`, changes undone
between two checks are missed: a file added and deleted, or a folder swapped out and back.

```sh
python3 -B -m unittest -v tests.test_edit_runner
python3 -B -m unittest -v tests.test_dev_session
python3 -B -m scripts.edit_runner examples/development/edit-runner.json  # exits 1: save 7 is pending
```

**Not tested** · Metro, Gradle, a device or a real editor extension: the annotation is a JSON file that no editor reads
yet. macOS, where detached children are reported as `not_checked`. A runner killed with SIGKILL leaves its children.
Sources are assumed to be built when the runner starts.

## References

- [React Native · Fast Refresh](https://reactnative.dev/docs/fast-refresh) — When an edit retains component state.
- [VS Code · Testing API](https://code.visualstudio.com/api/extension-guides/testing) — Test discovery and results in the editor.
