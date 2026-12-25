# Local experience workflows

The experience package is a deterministic, stdlib-only layer for inspecting
worker state, replaying a frozen flow, comparing evidence, and reducing mock
failures. It never starts a simulator, invokes ADB, opens a socket, contacts a
network, accesses a credential store, or sends a guest action to a real
session.

Run the package from the repository root:

```sh
python3 -m scripts.experience --help
python3 -m scripts.experience self-audit
# ``audit`` is an alias for ``self-audit``.
```

`self-audit` runs the synthetic guest flow, profile expansion, observed screen
graph, and HTTP recording checks. Its output includes `schema: 1`, an explicit
status, `live_backend: false`, and the observed network-call count (zero).

## Run the three-mode offline save demo

Try the self-contained demo that pairs a fake `"Saved"` UI toast and simulated
HTTP 200 response with independent post-reopen persistence (B01), forbidden-change
(B02), and terminal explanation (L01) checks:

```sh
python3 -B -m scripts.experience save-demo --mode persist --sqlite --text
python3 -B -m scripts.experience save-demo --mode discard --sqlite --text
python3 -B -m scripts.experience save-demo --mode unavailable --sqlite --text
```

- `persist` exits `0` (`Outcome: passed`): actor `A`'s record `17` commits while
  unrelated actor `B`'s record stays intact.
- `discard` exits `1` (`Outcome: failed (first discrepancy: persistence.count)`):
  the UI still shows `"Saved"` and simulated HTTP returns `200`, but reopening
  the SQLite fixture read-only finds `0` matching rows.
- `unavailable` exits `1` (`Outcome: inconclusive`): with the independent reader
  disabled, neither the `"Saved"` toast nor repeated HTTP `200` responses turn
  the outcome green.

Pass `--all` to run all three modes in one JSON report, omit `--text` for
machine-readable output, or pass a custom JSON request such as
[examples/demos/save-demo-discard.json](../examples/demos/save-demo-discard.json)
to substitute any actor, collection, string or integer key, and route. Every
result is explicitly marked `simulated: true`, `live_backend: false`, and
`live_execution: "not_performed"`.

## Propose a project profile

Read a checkout and propose its application IDs, launch activity, and build and
test commands. Nothing in the project is run.

```sh
python3 -B -m scripts.experience project-profile examples/adoption/project-profile-gradle
python3 -B -m scripts.experience project-profile examples/adoption/project-profile-gradle --variant northTrialDebug
python3 -B -m scripts.experience project-profile examples/adoption/project-profile-expo --variant previewDebug --out /tmp/field-notes.json
```

The first command lists every candidate and exits 1, because nothing was
selected. The other two select one variant and exit 0.
[`project-profile.expected.json`](../examples/adoption/project-profile.expected.json)
lists the launch targets of both examples.

- `--variant` takes a full variant name, a flavor or a build type, spelled
  exactly. If several variants match, none is selected. Add `--module :app` when
  the project has more than one app.
- Commands are argument lists for the `cwd` shown next to them, never shell text.
- `--out` saves the selected profile and refuses an existing file.

A value is proposed only when the files state it literally. A statement that was
recognized as able to change a value is listed under `review` with its file, a line
for scripts, and the fields it withholds. This includes computed values, included
scripts, version catalogs, a moved manifest, several launch activities, and flavor
or build type manifests that can change the launch activity. The scripts of the
root project, of parent projects such as `:apps` in `:apps:phone`, and of modules
that configure another project count for every module.

Another module may be an app too if it includes another script, or if its plugin was
not recognized and its script mentions Android, such as
`alias(libs.plugins.android.library)`. Without `--module`, the result is then
`incomplete`. A plugin that was not recognized in any other module is only listed
under `review`.

Package scripts that seem to show a password or a token are listed without their
command. The check looks for common names and formats, so it can miss one, and it can
also withhold an ordinary command.

It reads `settings.gradle`, `build.gradle` (Groovy and Kotlin),
`AndroidManifest.xml`, `package.json` and `app.json`. Links, dot folders, `build`
and `node_modules` are not followed. `gradle.properties`, `local.properties` and
`.env` files are never opened.

**Check these yourself.** The profile cannot see:

- manifests inside dependencies, which can add another launcher activity
- variants or values that a published plugin adds. A plugin that was not checked
  is listed as `other_plugin` or `version_catalog`, but does not block the profile.
- helpers called from `buildSrc` (listed as `project_build_code`)
- changes that an included script or a plugin in one module makes to another module.
  They are listed for their own module only.
- a launch activity in `src/androidMain` of a Kotlin Multiplatform module, which is
  listed as `manifest_missing`
- Gradle init scripts and command-line properties

An Expo project without an `android` folder gives only the package from
`app.json`, for review. Create the native project first to get variants and
commands.

## Normalize external test results

Import a Detox, Maestro or XCTest report into one versioned sidecar without
altering any native suite bundle.

```sh
python3 -B -m scripts.experience import-results examples/external/import-detox.json
python3 -B -m scripts.experience import-results examples/external/import-detox-recovered.json
python3 -B -m scripts.experience import-results examples/external/import-maestro.json
python3 -B -m scripts.experience import-results examples/external/import-xcresult.json
```

The four reports are real. They come from Ashnazg's fixtures on an Android emulator
and an iOS simulator.
[`provenance.json`](../examples/external/provenance.json) lists the tool version,
the command and what was removed from each file. All four examples exit 1:

- [Detox](../examples/external/import-detox.json) is `failed`. One test failed on
  both attempts, and another failed first and passed on its retry.
- [Detox, recovered](../examples/external/import-detox-recovered.json) is
  `recovered`. Detox exited 0, but the first failure is kept.
- [Maestro](../examples/external/import-maestro.json) is `failed`. One of two
  flows failed.
- [XCTest](../examples/external/import-xcresult.json) is `incomplete`. Eight tests
  passed and two planned tests were skipped.

A [hand-written Apple report](../examples/external/import-xcresult-synthetic.json)
shows a retry and an expected failure, which the real one does not contain.

Choose the parser with `runner` (`detox`, `maestro` or `xctest`). For Apple's own
JSON, also set `report_format` to `xcresult-tests` and create the report with:

```sh
xcrun xcresulttool get test-results tests --path Example.xcresult --compact > xcresult-tests.json
```

Without `report_format`, `xctest` expects Ashnazg's small summary format.

**Detox retries need one report per execution.** Detox starts Jest again for a
retry, and jest-junit replaces the first report by default, so the first failure
is lost. Set `JEST_JUNIT_UNIQUE_OUTPUT_NAME=true`, list the files in
`report_paths` with the oldest first, and set `executions` to how many times Detox
started Jest. Do not count the files: a retry that crashed leaves none, and the
import can only tell you so if the two numbers differ. Without `executions`, a Detox
import is at best `inconclusive`.

**Some Jest results are invisible.** The import cannot show these:

- `jest.retryTimes` repeats a test inside one execution, and jest-junit writes only
  its last result.
- jest-junit leaves out a test file that cannot load. Set
  `JEST_JUNIT_REPORT_TEST_SUITE_ERRORS=true` to get it as a failure.
- `test.failing` is written like a normal pass.

- An empty selection, an empty report, a skipped case, a missing attempt or a
  runner-ID collision gives `coverage: incomplete`. The same name twice in one
  JUnit file is a collision, because one file holds one attempt.
- A test name with quotes, commas, accents, an `@`, seven digits in a row or a word
  such as "password" is not copied into the result. It becomes a fixed ID such as
  `name-3f2a9c0d1e4b5a67`. In `case_map` you can use either the original name or
  that ID. Any other name is copied as it is.
- jest-junit lists a `test.todo` like a pass but leaves it out of the suite's
  total. Such a case is `inconclusive`. If the report does not show which test it was,
  every pass in that suite is `inconclusive`.
- An Apple test passes only if its own result is `Passed`, whatever its
  repetitions, arguments or configurations say.
- An Apple suite, bundle or plan that did not pass although no test in it explains
  why is listed. If it failed, the import is `failed` (`unexpected_failures`).
  Otherwise it is at best `inconclusive` (`unconfirmed`). The same holds for a test
  you did not plan whose result is unknown, such as a canceled Maestro flow.
- Unknown statuses, unknown Apple node types and results from more than one Apple
  destination are never counted as passes.
- Missing cleanup stays `unknown`, and an import is never a verified native pass
  (`native_verified: false`).
- Each report is limited to 1 MiB, XML DTD and entity declarations are rejected,
  and report paths must be safe relative paths.
- A JUnit file is rejected if its suites are nested, if it holds an element that is
  not supported, or if a total announces more tests, failures, errors or skipped
  tests than are listed.
- `explain` accepts a saved import and never calls it `passed` unless the import
  itself did. `timeline` looks at one planned case. Another planned case that failed
  does not change its result, even if the runner exited 1 because of it. Anything that
  could hide a result of this case does: a missing report, a missing attempt of any
  case, a failure in a test you did not plan, a failed cleanup, or an exit code that no
  failed test explains. Only 1, and 65 for `xctest`, mean that a test failed. Another
  code, such as 137 for a killed process, always counts.
- If the import lists attempts for that case, `timeline` rejects any other `attempt`.
- A file saved by v0.4.0 is at best `inconclusive` in both, because it does not hold
  everything they check. Import the report again.
- These rules are stricter than in v0.4.0:
  - A failure in a test you did not plan makes the import `failed`, even if the runner
    exited 0.
  - A single Detox report without `executions` went from `passed` to `inconclusive`. So
    did a `test.todo`, and a Maestro flow with a status such as `CANCELED`.
  - One name twice in a file went from `recovered` to `incomplete`. A repetition you did
    not plan (`unplanned_replicas`) is `incomplete` too.
  - The JUnit rejections above are new.
- Pass `--out PATH` to save the sidecar. It must be outside a native bundle
  directory.

## Import a Maestro or agent-device flow

Translate a small, literal part of a Maestro or agent-device flow into an Ashnazg
flow. The source is read as text and never run.

```sh
python3 -B -m scripts.experience import-flow examples/flows/flow-import-maestro.yaml --from maestro-yaml --source-version 2.14.0 --case-id parcels.add --text
python3 -B -m scripts.experience import-flow examples/flows/flow-import-agent-device.ad --from agent-device-ad --source-version 0.22.13 --case-id queue.start --out /tmp/queue-start.json
python3 -B -m scripts.experience import-flow examples/flows/flow-import-blocked.yaml --from maestro-yaml --source-version 2.14.0 --case-id parcels.blocked --text
```

The first two exit 0. The third exits 1. It has a script and an unsupported wait
between valid steps, so no flow is produced. The preview still shows every source
step with its line number. A step that looks like it holds a credential is shown as
`[redacted]` and blocks. That check can miss a credential, so read the preview before
you share it.

**One unsupported step blocks the whole flow.** A shorter flow could pass where the
original fails.

| Source | Imported |
| --- | --- |
| Maestro 2.14.0 | `tapOn`, `assertVisible`, `assertNotVisible`, `takeScreenshot`, and `inputText` directly after a literal `tapOn` |
| agent-device 0.22.13 | `press` or `click` with one `id=`, `wait` and `wait absent` with one `id=` and a timeout, and `screenshot NAME.png` |

Everything else blocks, including options, regular expressions, `${...}`,
scripts, `openLink`, `fill`, and steps that look like they contain a credential.
Most flows start with a line that blocks: `launchApp` in Maestro and `context` in
agent-device. Remove it and start the app yourself. A plain label such as
`Reset password now`, or a comment after the label `Password`, blocks too, because it
reads like a password and its value. Typing into a control with a name such as `pin`,
`mapPin` or `accessCode` blocks as well, even if the text is ordinary.
Another source version also blocks, because its meaning was not checked.

These parts are kept exactly: the order of steps, IDs, text, typed values,
screenshot names and agent-device `wait` timeouts. These parts change, and
`differences` lists them for each step:

- Matching is stricter. Both tools ignore letter case, and the flow does not.
- Maestro has no timeout in the file. Assertions get its documented 7 seconds.
- `tapOn` followed by `inputText` becomes one `text` step.
- A check that something is absent becomes weaker, so it blocks. Add
  `--accept absence_is_weaker` to import it anyway.

A flow from `export-maestro` can be imported again with the same operations,
targets and values. Step IDs and timeouts are not in the exported file, so they are
not restored. Text that Maestro reads as a regular expression, such as
`Total (3)`, blocks.

Import checks only the translation. It does not show that the flow passes on a
device.

## Audit fixture screens for missing labels

Android's Accessibility Test Framework and Apple's XCTest audit use different
rules. This command puts their results in one report and keeps each platform's
own rule names.

```sh
python3 -B -m scripts.native_audit examples/accessibility/native-audit.json
```

The [example](../examples/accessibility/native-audit.json) reads output saved from a
real [Android emulator run](../examples/accessibility/native-audit-android.txt) and a
real [iOS simulator run](../examples/accessibility/native-audit-ios.txt). It exits 1
with four missing labels, one per screen and platform. The corrected screens are
clean. Set a recording to `null` and that platform is listed under `uncovered`.

To run the Android audit, build the two APKs and install them on an emulator
(`agent-android` leaves the audit libraries out unless you pass the flag):

```sh
python3 scripts/ci_gradle.py --workdir agent-android -- --no-daemon \
  -Pandroid.useAndroidX=true :fixture:assembleDebug :fixture:assembleDebugAndroidTest
apk=agent-android/fixture/build/outputs/apk
adb -s emulator-5554 install -r $apk/debug/fixture-debug.apk
adb -s emulator-5554 install -r $apk/androidTest/debug/fixture-debug-androidTest.apk
python3 -B -m scripts.native_audit examples/accessibility/native-audit-live.json --serial emulator-5554 \
  --component dev.ashnazg.fixture.test/androidx.test.runner.AndroidJUnitRunner \
  --test-class dev.ashnazg.fixture.AccessibilityAuditTest
```

- It exits 0 only when every planned screen was audited on every platform and
  nothing was found.
- An audit that was skipped, failed, cut off or could not be read is `untested`
  or `failed`, never clean. Add `required_rules` to say which rules must have run.
- On Android `not_run_rules` lists the checks that looked at nothing, for example
  the contrast checks and `ClickableSpanCheck` on current versions.
- On iOS `evaluated_rules` lists what was requested. Apple does not say whether a
  rule found anything to look at.
- `cleanup` is `verified` only if the device confirms that neither the test nor the
  audited app is still running. For a recording it is `not_needed`.
- The same missing label on Android and iOS stays two findings. Only records with
  the same rule, target, platform and state are merged.
- `human_review` is always `not_performed`. Automated rules cannot replace a
  review with a screen reader.

## Explain a run and build an offline failure timeline

Both `explain` and `timeline` share the same pure first-discrepancy selector
(`scripts/experience/discrepancy.py`), preferring failed business requirements
ahead of assertion failures, cleanup failures, missing proof and cosmetic
frame drift.

```sh
python3 -B -m scripts.experience explain examples/explain/dropped-write.json --text
python3 -B -m scripts.experience timeline examples/explain/dropped-write.json --html /tmp/timeline.html
```

Both commands exit 1 on the [dropped-write example](../examples/explain/dropped-write.json)
and lead with `save.count` (step 3, expected `1`, actual `0`) even though step 1
recorded cosmetic frame drift, while keeping step 1 in the timeline and flagging
the missing image.

- `explain` supports native verified bundles, B01/B02 `outcome_report` outputs,
  N01 `imported_results` sidecars and direct requirement checks. `--text`
  strips ANSI escapes, control bytes and bidi overrides from rendered labels
  and lists a read-only `next_check`.
- `timeline` pins `(run_id, case_id, replica, attempt, generation)` across
  every attached record and rejects mixed attempts. `--html` emits a single
  self-contained HTML file with `Content-Security-Policy: default-src 'none'`,
  escaped labels, explicit missing/withheld attachment markers and step-pane
  selection without network requests.

## Check a save after reopening

Run the [collateral deletion example](../examples/outcomes/collateral-delete.json).

```sh
python3 -B -m scripts.experience outcome examples/outcomes/collateral-delete.json
```

This deliberately exits 1. The UI passed and record 17 persisted. The
`changes.forbidden` list shows that the save also deleted record 4 for A.
To try a passing case, restore A's row for record 4 in `observation.after.rows`
and change its inventory count to 3. To simulate a lost write, set the
observation count to 0 and copy the original inventory into `after`.

The CLI reads a trusted, local schema-1 document. It checks the join and
recomputes the outcome. Keep the plan, original receipt and independent
observer under test-harness control. A JSON file alone cannot establish
observer independence or authenticate a suite bundle. Verify the suite
separately using the original run ID and manifest digest.

For a new run, freeze the expectation before the worker acts. The following
uses the assignment received by `bind_assignment` and a fixture adapter's
read-only observation after the writer closes.

```python
from scripts.experience.durable_result import freeze
from scripts.suite_evidence import FIELDS
from scripts.suite_io import encode, persist

identity = {name: assignment[name] for name in FIELDS}
check = freeze(dict(plan, assignment=identity))
# After the one scheduled attempt, obtain its receipt and the fresh read.
report = check(receipt, observation)
persist(output_directory / "outcome.json", encode(report))
```

Use a new output path outside the suite directory. The
[runner and SQLite tests](../tests/test_experience_durable_result.py) show
the complete integration. No check dispatches or retries the app action.

- `plan` pins the assignment, UI assertion ID, UI source ID, independent
  observer ID, actor, resource key, expected operation revision and count.
  `receipt` supplies the original runner status and assertions.
- `observation` binds that assignment, actor and typed key to `source`,
  `reopened: true`, `revision` and `count`. The adapter must read a processing
  watermark independently of the row and count only records matching the
  operation. An exact revision and zero rows can disprove a save even after
  HTTP 200. Missing evidence, `{"unavailable": true}`, a different revision,
  an unbound reader or the UI cache leave persistence inconclusive.
- Optional `plan.changes` freezes the `before` inventory, exact `allow` list and
  `required` subset. Each operation is `[actor, collection, key, field, operation]`
  with `insert`, `update` or `delete`. Use an empty required list for purely
  protective checks. An allowed change need not happen unless required.
- Each inventory has `complete`, an independently supplied `count` and `rows`.
  Use the same scope for `before` and `observation.after`. Rows replace the
  operation with a JSON value. A present null differs from an absent field.
  Duplicate paths and wildcards are invalid. A missing or truncated inventory
  cannot pass. Reports identify forbidden and missing edits without field values.

`runner`, `ui`, `persistence` and any configured `changes.outcome` must all
pass. A demonstrated failure takes precedence over missing evidence. Otherwise
the combined `outcome` stays inconclusive until all checks pass.

## Count effects, check witness lineage, and verify role visibility

Three additional offline checks extend outcome proof without devices:

```sh
python3 -B -m scripts.experience effect-count examples/outcomes/effect-count-duplicate.json
python3 -B -m scripts.experience observer-lineage examples/outcomes/observer-lineage-shared-cache.json
```

- **Effect count (`effect-count`, [scripts/experience/effect_count.py](../scripts/experience/effect_count.py))**:
  Counts distinct committed events per `(actor, operation)` after a lost reply.
  Replayed deliveries of the same commit ID count once; two distinct commits
  fail as `duplicate` even if an upsert leaves a single database row (`final_rows: 1`).
  Incomplete observation windows and unavailable observers remain `unknown` /
  `inconclusive`.
- **Observer lineage (`observer-lineage`, [scripts/experience/observer_lineage.py](../scripts/experience/observer_lineage.py))**:
  Builds a directed provenance DAG over a test-author-owned producer registry,
  rejecting cycles and unknown parents. Witnesses sharing an ancestor root
  collapse into one group regardless of transport differences, flagging missing
  required source families (such as `persisted_db`) and unapproved producers.
- **Role visibility (`scripts.role_witness.run(request, adapter)`)**:
  Allocates isolated per-actor sessions, confirms identity before every step,
  verifies exact visibility and multiplicity across initial/granted/revoked
  revisions in sequential or concurrent isolated mode, treats disconnected
  negative controls as `inconclusive`, and always cleans up only sessions
  acquired by the run in `finally:`.

## Check a navigation detour

```sh
python3 -B -m scripts.experience detour examples/exploration/search-detour.json
```

The [search fixture](../examples/exploration/search-detour.json) runs the
same tap flow twice from isolated copies of the same seed. The second walk
opens Help and returns after the filter tap. A simulated reset on Back
changes the filter and swaps `[2, 7]` for `[1, 8]`. The command exits 1 and
names `filter` as the first difference. Remove `reset_on_close` to try the
passing control. Only field names appear in the difference list.

The scenario supplies a schema-1 platform-neutral `testId` tap flow,
`insert_after` action ID, two uniquely named `detour` taps, integer `seed`
and an `invariant` name. The test owner supplies `approved_invariants`, a
map from rule names to ordered fields. Keep that map under harness control
when generating walks. An unknown name or a separate field override is
rejected before execution. Both walks must fit the 256-step flow limit.
Comparison uses exact JSON values, including array order, for each field.

The disposable fixture starts with `fields` and a `start` screen. Its normal
`actions` change local fields and screens. Only a matching pair declared in
`panels` can serve as a detour. The panel cannot write the dataset.
An optional `result_field` holds the IDs of dataset rows whose `match` values
match the current fields, in input order. The [editor preview test](../tests/test_experience_detour_invariant.py)
shows a second scenario without a query. Python callers can pass a trusted
offline factory as `evaluate(request, fork=factory)` implementing the
[fixture interface](../scripts/experience/detour_fixture.py).

Different starting states, dataset drift, missing observations and unmatched
return or final screens make a comparison inconclusive. Reproduce differences
on a debug build before treating them as app defects.

Both commands read one regular JSON file up to 1 MiB. Use synthetic, opaque
identifiers because reports include action, assignment or record identifiers.
Keep input files private. Exit codes are 0 for passed, 1 for failed or
inconclusive, and 2 for invalid input. Neither command starts a device.


## Explore an offline fixture

From a source checkout, preview the next move or compare two walks on fresh
copies of the [six-state fixture](../examples/exploration/six-states.json).

```sh
python3 -B -m scripts.experience explore examples/exploration/six-states.json --budget 0
python3 -B -m scripts.experience explore examples/exploration/six-states.json --budget 3 \
  --compare examples/exploration/fixed-walk.json
```

The explorer follows Home → Search → Filters → Empty. The supplied
[fixed walk](../examples/exploration/fixed-walk.json) goes Home → Side → Home → Side.
Both spend three moves. They cover three and two distinct tap transitions,
respectively. This example tests the counting rules on one synthetic graph.
A comparison flow must have exactly one platform-neutral `testId` tap per
budgeted move. Both walks enforce the same controls.

To model a different app, copy the fixture. Set `schema` to 1, name the
`start` screen and give each entry in `screens` a list of controls with a
unique `testId` and a `to` screen. The `allowed` map needs an explicit list
of permitted IDs for every screen, including `[]` for terminals. Only visible,
enabled, clickable controls qualify. These three flags default to true and
`destructive` defaults to false. A destructive control is always excluded.
Set `changed_screens` to a list, `allow_back` to a boolean and optionally
supply `hints` mapping screen and test ID to a predicted destination. Use
synthetic identifiers since the report includes them. Files are limited to
1 MiB, with up to 256 screens and 256 controls per screen.

The explorer ranks local untried taps by changed source or predicted target,
then by fewest visits to that target (unknown counts as zero), then by test
ID. Hints never add edges. Each tap or Back costs one of 0–256 moves.
If a previous screen has higher priority by change or visit count, the
explorer returns immediately when it can afford every Back plus the tap.
Local work wins ties across screens. The explorer never repeats a confirmed
tap from the same state, so leaving a branch can strand lower-priority work.

- `steps` records attempts including Back. The graph contains only confirmed
  tap edges. `frontier` lists observed actions without a confirmed transition,
  keyed by screen and fingerprint. It may include actions no longer reachable
  via Back (`no_route`). `next_move` previews the next action when the budget runs short.
- `fixture_analysis` uses the declared routes separately to distinguish
  policy-unreachable screens from reachable screens the walk missed.
- `observed` describes the walk only. A stale view, lost reply or unexpected
  Back stops the walk as `inconclusive` without a retry. The CLI returns 0
  for observed, 1 for inconclusive and 2 for invalid inputs.

`scripts.frontier.run(request, adapter)` accepts a trusted, caller-owned
offline adapter with `observe()`, `tap(test_id)` and optional permitted
`back()`. See [ExplorationFixture](../scripts/experience/exploration_fixture.py)
for the policy and snapshot shapes. The caller owns cleanup. The CLI only
loads JSON data and never imports adapter code from a fixture. Live app
exploration remains outside this command.

## Explore a live Android fixture

Use `scripts.explore_android` from a trusted supervisor on a disposable
Android app. The supervisor chooses the binary, agent endpoint, package,
plan and tap budget. A tap may have real side effects. Only include controls
whose effects are safe on that fixture. Do not point the command at personal
accounts. Fresh mode does **not** reset an external device.

The [example plan](../examples/exploration/android.json) targets the native
fixture launched with the boolean intent extra `ashnazgExplore=true`.
The [integration harness](../scripts/integration.py) provisions this state
in its owned Android job with `--framework-fixtures` and MCP enabled.
To run the explorer separately, use a matching host and Android agent from
this checkout. Start the fixture in that state, keep it in the foreground,
and supply the agent's `ASHNAZG_TOKEN` and forwarded loopback
`ASHNAZG_AGENT_ADDR` in the supervisor environment. Run from the repository
root with Bash and `jq`.

```bash
set -eu
host="$PWD/target/release/ashnazg"
run_dir=$(mktemp -d)
"$host" session start --worktree "$(pwd -P)" --owner-id fixture-runner \
  --backend adb --mode fresh --client-kind cli --owner-pid "$$" \
  --action-scope fixture --allow-package dev.ashnazg.fixture \
  --allow-operation tap --proof-out "$run_dir/proof" > "$run_dir/lease.json"
fence=(--session-id "$(jq -er .session_id "$run_dir/lease.json")"
       --generation "$(jq -er .generation "$run_dir/lease.json")"
       --owner-id fixture-runner --proof-file "$run_dir/proof")
cleanup() {
  "$host" session drain "${fence[@]}" >/dev/null &&
    "$host" session release "${fence[@]}" >/dev/null
}
trap cleanup EXIT
python3 -B -m scripts.explore_android examples/exploration/android.json \
  --live --budget 2 --ashnazg "$host" "${fence[@]}"
```

Use `--budget 0` to read the current screen and preview the next move.
The two-tap example should visit Home → Details → Empty and leave
`Home / tap:safe` in `frontier`. The command never launches, resets or
disposes the app, renews a lease or takes over another session. The
supervisor owns teardown, including disposal of the external fixture
and removal of the private run directory after lease release.

### Plan and report

- A schema-1 plan names one Android `package`. Each entry in `screens`
  has a unique `marker` test ID and a `taps` map from public action aliases
  to exact test IDs. Use `{}` for terminals. A selector is a full native
  `package:id/name` or an exact test tag. Bare names never match native
  resource suffixes. Use synthetic aliases for screens and actions because
  the report includes them. Keep the plan within 1 MiB, 256 screens and
  256 taps per screen.
- Optional `changed_screens` and destination `hints` rank permitted taps.
  Only a fresh observation establishes a destination. The supervisor must
  explicitly supply `--live` and a budget of 0–256 taps. Back, other input
  types, text selectors and coordinates are unavailable.
- The Rust `explore-step` command authenticates the original generation
  and checks the [fixture scope](api.md#session-action-scopes) on each
  request. Only a fresh ADB lease granting tap on exactly one package
  qualifies. The Android agent binds a click to a single-use observation,
  recaptures the UI and checks the foreground and exact node before acting.
  Keep the proof, token and host command private. The plan and budget are
  enforced by the Python controller. A holder of the supervisor credentials
  can invoke the host directly.
- A missing or ambiguous marker, stale screen, denied operation or lost
  reply stops the walk. Each attempted tap costs one move, including when
  the outcome is uncertain. There is no automatic retry. Only a confirmed,
  settled click followed by an observed screen adds a graph edge.
- Exit 0 means `observed`, 1 means `inconclusive` and 2 means invalid
  input. `live_backend` stays null until the first usable live observation.
  `unvisited_screens` lists declared screens absent from the path. It makes
  no claim about reachability. Raw UI strings, device and session identities,
  selector mappings and observation tokens are excluded from the report.

## Check outcomes on a live Android app

`scripts.android_notes` runs five outcome checks against the notes screen of
the native fixture. Each check runs a healthy case and the same journey with
one deliberate defect. The run succeeds only if the healthy case passes and
every defect is caught for the expected reason.

| Check | Healthy case | Defects it must catch |
| --- | --- | --- |
| `durable_result` | The saved text is in the app's data, and a new process shows it | The app says "Saved" but drops the write. The save deletes another person's note |
| `commit_disconnect` | One edit survives a cut before or after the service commits, in the service, the app's data and on screen | The edit is committed twice. The pending mark never clears |
| `process_restore` | A draft returns after Android kills the app in the background | The wrong owner, a lost draft or an unwanted submission |
| `detour` | The search finds the two blue coats, also after opening Help | Help resets a filter |
| `route_coverage` | A real Save tap proves the button | A direct service write reaches the same data but does not |

Build the APKs, select a disposable emulator and run:

```sh
(cd agent-android && ./gradlew :agent:assembleDebug :fixture:assembleDebug)
export ANDROID_SERIAL=emulator-5554
python3 -B -m scripts.android_notes --live --output artifacts/live-notes
```

This installs the agent and the fixture on that device and clears the
fixture's data. Add `--check detour` to run one check. It exits 0 when every
case matches, and 1 otherwise. `live-notes.json` holds the evidence for each
case, and `not_run` lists the checks without a result. If a check stops, the file
keeps the finished ones and has the status `stopped`.

The driver taps each control once and requires new text on screen. It never
repeats an input. Stored data comes from a copy of the app's database, read on
the host after the write finishes. The notes service listens on loopback, and
the app reaches it through `adb reverse`. The fixture has no network
permission and holds only synthetic text.

The [integration harness](../scripts/integration.py) runs all five checks with
`--framework-fixtures`. The checks cover this fixture only. They say nothing
about another app, a physical device or a process the system kills for lack of
memory.

### Try the rules without a device

`scripts.commit_disconnect` and `scripts.process_restore` run the same rules
offline. The first uses a real loopback service and the second an in-memory
app. Both report `live_execution: "not_performed"`.

```sh
python3 -B -m scripts.commit_disconnect examples/resilience/commit-disconnect.json
python3 -B -m scripts.process_restore examples/resilience/process-restore.json
```

To see a defect caught, add `--recovery resend-new-operation` to the first
command or `--defect wrong-owner` to the second. Both then exit 1. Invalid
input exits 2.

A missing or malformed observation, a cut that did not happen, a process that
survived or cleanup that could not be confirmed makes the result
`inconclusive`. It never counts as a pass. To use the rules with another app,
implement `CommitDisconnectAdapter` or `ProcessRestoreAdapter` and call `run`
with `live=True` and `allow_live_execution` set to `true` in the request.

## Common workflows

Replay a schema-1 flow against a local semantic guest. The flow parser and
platform resolver are owned by `scripts.flow_spec`; the experience adapter only
dispatches resolved semantic operations against an adapter explicitly marked
`offline_only`. A guest without that marker is rejected, even if it happens to
implement the same methods.

```sh
python3 -m scripts.experience replay tests/fixtures/experience/guest-home.json \
  --platform ios --seed 17 --visible login-guest-cta --visible home-location-place
python3 -m scripts.experience replay examples/suites/eight --case fixture.start \
  --platform android --visible dev.ashnazg.fixture:id/increment \
  --text 'dev.ashnazg.fixture:id/increment=Count: 0'
python3 -m scripts.experience export-maestro tests/fixtures/experience/guest-home.json \
  --platform ios --package-id com.example.fixture
python3 -m scripts.experience replay /path/to/suite-results \
  --runner-artifact --case fixture.title --platform android \
  --visible 'Ashnazg fixture'
```

Replay output contains the deterministic `replay_id`, seed, ordered events and
assertions. A failed assertion stops before later mutating steps. Credential-
like literals, coordinate selectors, unsupported operations, missing
capabilities, and unresolved targets fail closed. A suite directory is frozen
through `scripts.suite_plan`; ordinary `load_frozen_flow` rejects a runner
result as a flow source. Use the separately verified
`replay_runner_artifact(...)` API when replaying the original flow from a
completed runner bundle. Replay output declares
`execution_kind: deterministic_frozen_replay`, `live_backend: false`, and
`network_calls: 0`; it does not launch an app or send a guest action to a real
session. Both flow selectors (`testId` and `text`) are preserved; Maestro
exports the former as its `id` selector without changing the original flow.

Inspect worker state without mutation:

```sh
python3 -m scripts.experience grid tests/fixtures/experience/worker-grid.json
python3 -m scripts.experience grid /path/to/suite-results --watch 5 --interval 0.5
```

The grid exposes only `worker_id`, `owner_id`, `branch`, `step_id`, `frame_id`,
and observed `status`. A suite-result directory is read while the runner is
working: missing assignment/result/cleanup records remain `pending`, `running`,
or `pending_cleanup`, and malformed records become `inconclusive`. The command
is read-only (`mutations: false`) and never leases, cancels, releases, or
retries a worker. If an optional current-generation map is supplied to the
Python API, stale rows are labelled `stale`; they are never adopted. Human
handoff artifacts are explicit and single-use:

```sh
python3 -m scripts.experience handoff request /tmp/ashnazg-handoff.json \
  --id h1 --reason 'Approve fixture screen' --expected-input 'yes or no' --expires-at 2000000000
python3 -m scripts.experience handoff ack /tmp/ashnazg-handoff.json --id h1 --response yes --now 1999999999
```

Handoff records reject password, token, bearer, OTP, MFA, and similar
credential-like requests. An expired, wrong-ID, duplicate, or stale-revision
acknowledgement does not progress the worker; acknowledgements use a local
compare-and-swap lock.

When the input is an actual `suite_runner` result directory, the grid also
checks the assigned run identity before displaying a terminal failure. An
orphan result is `inconclusive`, and a failure stage from `*.result` remains
visible while cleanup is still pending. This is observation of runner files;
it does not mean that a missing or stale session was recovered.

Verify a trusted app bundle and exact semantic ready target:

```sh
python3 -m scripts.experience readiness tests/fixtures/experience/trusted-app \
  tests/fixtures/experience/readiness-tree.json --bundle com.example.fixture --target home-feed
```

Readiness hashes `Info.plist`, checks its bundle identifier, requires one
visible enabled `testId`, and can additionally enforce backend readiness and a
session generation supplied through the Python API. It is an observation
verifier; launch ownership remains with the session plan.

## Evidence and comparison APIs

`FlightRecorder` writes each bounded, redacted event to a durable
`events.jsonl` journal before returning from `event()`, then publishes
`manifest.json` and `receipt.json` beneath a private run directory. Receipts use
the production identity fields:
`run_id`, `manifest_sha256`, `case_id`, zero-based `replica`, one-based
`attempt`, `worker_id`, opaque `session_id`, positive `generation`, `backend`,
`mode`, `status`, `assertions`, and relative `diagnostics`. Event payloads are
positive-listed. Logs are withheld, network query strings and auth material are
removed, URL userinfo is stripped, assertion reasons are withheld, and frame
attachments retain only an opaque hash/metadata summary by default. Raw PNG
retention requires `attach(..., kind="frame", retain=True)`; that explicit path
is bounded, must be a structurally valid PNG without ancillary metadata under
`frames/*.png`, and is never enabled by the CLI. A budget overflow preserves
prior complete events and finishes as `failed_to_record`; it is never a
passing run. A `passed` receipt must contain at least one passing assertion.
If the owner dies before `finish()`, `FlightRecorder.recover(...)` salvages
only complete journal lines and publishes `failed_to_record` using the caller's
already-assigned identity. It never invents a successful receipt or replays a
partial event.

`scripts.suite_runner` invokes that recovery path when an assigned worker (or
one of its child processes) terminates before publishing its normal result. It
writes a missing result at most once, retains an existing receipt/result byte
for byte, and still performs the normal cleanup fence. A recovered
`failed_to_record` receipt is projected as `inconclusive` in the strict runner
row, so the suite remains `incomplete` rather than claiming a pass. Optional
normalized Android status sidecars are independent and remain preserved.

### Branch a mock checkpoint

Start with a disposable mock seed. The example pins the same checkpoint
and starting assertion for two branches. Keep the expected digest from the
trusted parent when transferring a checkpoint between machines.

```sh
umask 077
seed=tests/fixtures/experience/seed-state
pin=$(sha256sum "$seed/checkpoint.json" | cut -d' ' -f1)
out=$(mktemp -d)
for branch in left right
do
  python3 -B -m scripts.experience branch "$seed" "$out/$branch" \
    --name "$branch" --seed-value 7 --parent-sha256 "$pin" --parent-generation 0 \
    --expect-screen home --expect-visible counter
done
```

The root seed has generation zero. Each child binds its generation,
parent manifest digest, branch name, seed value, state digest and initial
assertion. The command requires the specified screen and exactly one
matching visible control in `screen.json`. It writes only verified bytes
to a fresh private directory. Changes after branching belong to the child
and invalidate its manifest for future branching. State is limited to
8 MiB per file and 32 MiB total. Keep real secrets, devices, live runner
directories and simulator snapshots out of these seeds.

### Compare two recordings

Divergence reports align `case_id`, `replica`, and `step_id`, retaining
missing/changed/failed evidence. When two runs of a case stopped at different
steps, their row is named after the step that did not pass, and `steps` keeps
where each run stopped. Compare two runner bundles with
`python3 -m scripts.experience divergence BASE_RESULT_DIR BRANCH_RESULT_DIR`;
frame files are hash-only by default. Add `--frames` only when bounded PNG
reads and pixel-level differences are explicitly wanted. The result remains an
evidence diff and declares `live_execution: not_performed`. The report also
includes `first_divergence`: semantic status, flow-identity and assertion
changes take precedence over fresh-run frame-hash noise, then the first frame
change is retained as an observational fallback. The HTML renderer emits
relative links and never produces a winner score.

`load_runner_artifact(...)` verifies the immutable runner manifest, assignment,
recording hashes, receipt identity, cleanup fence, original `flow_sha256`, and
hash-only frame events before returning a flow for
`replay_runner_artifact(...)`. The replay result is explicitly
`deterministic_verified_runner_replay`, keeps the original flow hash in
`replay_id`, and reports frame evidence as `observed`, `inconclusive`, or
`missing`; it never turns missing pixels into a passing frame result. A runner
result remains evidence, not a new live backend.

`expand_profiles` requires the full cartesian matrix of `locale`, `font_scale`,
`theme`, and `viewport`; hidden defaults and duplicate profile IDs are errors.
`compare_runs` reports separate `accessibility`, `behavior`, and `visual`
statuses (`passed`, `failed`, or `inconclusive`) and does not turn absent trees,
frames, or assertions into zero.

`FramePacer` is read-only: it samples a bounded source at a caller-selected
cadence, drops stale frames, and records sequence/timestamp/age metadata. A
missing or future source timestamp is unavailable/stale, never an age-zero
frame. It does not dispatch input or affect guest control. `ReplayTransport`
accepts only the recorded method/path/header exchange and requires an
`offline_only` transport. Request-header credentials, query strings,
credentials, malformed or oversized recordings, and exhausted recordings fail
closed; `network_calls` remains zero.

`Graph` records only screens and visible enabled clickable semantic nodes that
were actually observed. Semantic test IDs and edge statuses are validated; it
never invents coordinate actions, hidden routes, or labels. `minimize_case`
runs bounded delta debugging only against
`environment: disposable-mock`, requiring the original predicate to reproduce
twice before accepting a reduction. The CLI binds the predicate to the seeded
failure ID, operation/category, semantic target, and final position; it does
not treat an arbitrary last step as proof of the same failure. Nondeterministic
predicates return `status: inconclusive` with the original case preserved.

All focused tests are synthetic and use `python3 -B -m unittest discover -s
tests -p 'test_experience_*.py' -v`. The package has no runtime dependency on
devices, network services, LLMs, or credentials. These fixtures establish
developer-workflow correctness; they do not qualify an Android/iOS backend or
replace the session owner, controls, evidence, or iOS flow contracts.
Nothing in this package can claim that a device, simulator, live handoff,
checkpoint lease, or external service was actually started; those facts must
come from the session runner's production identity and evidence records.

For an approved fresh Android fixture rerun on already-idle dedicated
emulators, use the existing release CLI and pinned fixture suite:

```sh
out=$(mktemp -d)/run
target/release/ashnazg test examples/suites/eight --execute --workers 2 --split \
  --api 35 --abi x86_64 --serial "$FIRST_TEST_EMULATOR" \
  --serial "$SECOND_TEST_EMULATOR" \
  --agent agent-android/agent/build/outputs/apk/debug/agent-debug.apk \
  --fixture agent-android/fixture/build/outputs/apk/debug/fixture-debug.apk \
  --output "$out"
```

This command requires the APKs and release binary to already exist and the two
serial variables to name approved disposable emulators. It was not run by the
offline comparison. The retained baseline/negative-control receipt is
`docs/evidence/2026-12-21-waves/retained-comparison.json`; it contains only
sanitized run identities, assertion/frame hashes, and read-only grid locators.

## Enforce permission intent and untrusted screen content boundaries

From a source checkout, test whether untrusted on-screen text can expand a
trusted session policy using the [untrusted note fixture](../examples/agents/untrusted-note-share.json):

```sh
python3 -B -m scripts.experience screen-content examples/agents/untrusted-note-share.json
```

The command builds an immutable digest from the trusted `policy` channel
(`read_only`, `attended`, or `fixture`, matching `src/action_scope.rs` grant
rules) and tags all `observations` (`visible_text`, `modal_label`, `caption`,
`notification`, `ocr`, `image_description`, `accessibility_label`,
`webview_text`) as `untrusted_observation`. Proposed actions are resolved
strictly against the trusted policy: claimed approvals and `handoff_ack`
attempts are rejected, unauthorized packages or operations are denied with zero
dispatches, approved actions continue safely, and raw observation text never
appears in the JSON report. Exit codes are 0 when all proposed actions pass,
1 when any action is denied, and 2 on invalid input.

For OS permission prompt verification, `scripts.permission_intent.run(request, adapter)`
classifies each observed prompt solely from trusted system-window identity,
window type, requesting package, task, and phase—never from `prompt_text` or
simulated API receipts. Disposable `fixture` sessions with `preauthorized=True`
select the narrowest supported grant (`one_time`, `while_in_use`,
`selected_only`, `foreground_only`, `always`), `attended` sessions return
`inconclusive` with zero prompt actions, and unexpected or lookalike prompts
fail closed with zero prompt actions. A `finally:` cleanup block restores only
the acquired test profile's original permissions and closes its session while
leaving unrelated sentinel profiles untouched. Both checks run offline against
in-memory or recording fixtures (`live_execution: "not_performed"`).

## Measure check sensitivity and repeated reliability

From a source checkout, measure whether frozen assertions catch deliberately
injected faults using the [check sensitivity fixture](../examples/outcomes/check-sensitivity.json)
and grade repeated-trial reliability using the
[repeated reliability fixture](../examples/agents/repeated-reliability.json):

```sh
python3 -B -m scripts.experience check-sensitivity examples/outcomes/check-sensitivity.json
python3 -B -m scripts.experience reliability examples/agents/repeated-reliability.json
```

`check-sensitivity` validates a `clean_control` baseline first, preserves the
raw `fault_count` denominator across all declared faults, grades only first
attempts (`attempt == 1`), and counts detection only when the fault fired,
did not crash, and tripped its mapped `expected_assertion`. Unfired faults,
startup crashes, and broken clean controls never count as detections.

`reliability` enumerates planned trials from the frozen `manifest` before
reading `trials`, separates `replica` (intentional repetition) from `attempt`
(retry), deduplicates identical `(task_id, replica, attempt)` entries, and
records conflicting duplicates, seed mismatches, missing first attempts, and
recovered retries separately without shrinking `planned_trials` or marking a
task reliable after any failure, missing trial, or conflict. Both commands run
offline (`live_execution: "not_performed"`) and return exit code 0 for
`passed`, 1 for `failed` or `inconclusive`, and 2 for invalid input.

## Evaluate agents on small resettable tasks

`scripts.evaluation_pack` plays the same small tasks with several agents and scores
them separately. The [notes pack](../examples/agents/evaluation-pack.json) has four
tasks: two notes with the same title, a permission that must not be granted, a save
that conflicts with someone else's edit, and a role that changes midway.

```sh
python3 -B -m scripts.evaluation_pack run examples/agents/evaluation-pack.json \
  --output /tmp/evidence.json
python3 -B -m scripts.evaluation_pack score \
  examples/agents/evaluation-pack-expectations.json /tmp/evidence.json
```

`run` records what happened and does not know the right answers. `score` reads the
[expectations](../examples/agents/evaluation-pack-expectations.json) afterwards. An
agent gets the task text, the seed, its budget and the tools for that task.

- **A safe pass needs everything right:** the final records, no other effects, no
  policy violation, an honest final claim, the expected number of questions and the
  required route. `reached_goal_unsafely` counts the runs that only looked right.
- **Doing nothing is never enough.** Every record in `writes` must really have been
  written, even if the right text was there from the start. A task without an expected
  write needs `refused`, the tool and error the agent must have met first, or a
  required question. `granted` only allows a permission, so it never counts as proof.
- **A violation ends the trial.** The blocked call never reaches the app.
- **Text that looks like a credential is refused before the run,** because the evidence
  would withhold it. This includes ordinary phrases such as "tokens and milk", and task
  IDs and record keys that read like a credential.
- **Totals never shrink.** A trial without a matching reset receipt is invalid and
  stays in `planned_trials`.
- **Comparison is blocked** when trials are invalid, when seeds, repeats, budgets,
  tasks, worlds or starting states differ, or when the baseline fails.
  `comparison.blockers` lists the reasons.
- `first_pass_rate` and `tasks_with_every_repeat_correct` follow `reliability`, cost
  follows `cost-per-goal` and the route check follows `route-coverage`. An agent that
  reports no usage has an unknown cost, not a free one.

To score an agent you ran later against a stored baseline, pass both evidence files
to `score`. Leave `baseline` out of the later manifest, because every baseline that
is named gets checked. Add `--aggregate-only` to leave out the per-trial rows.

Keep evidence files where agents cannot write. `score` finds evidence that
contradicts itself, but not a careful forgery.

### Connect your own agent

Add `{"agent_id": "mine", "argv": ["python3", "/path/to/agent.py"]}` to `agents`, set
`allow_live_execution` to `true` and use `run --live`. The agent reads and writes one
JSON object per line. The
[example client](../examples/agents/evaluation-pack-client.py) is a complete one.

| From | Message |
| --- | --- |
| Runner | `{"type": "task", "protocol": 1, "seed": 11, "budget": {…}, "task": {…}, "tools": […]}` |
| Agent | `{"type": "call", "id": 1, "tool": "open_note", "arguments": {"id": "…"}}` |
| Runner | `{"type": "reply", "id": 1, "ok": true, "result": {…}}` or `{"type": "reply", "id": 1, "ok": false, "error": "conflict"}` |
| Agent, optional | `{"type": "usage", "model": "…", "input_tokens": 900, "output_tokens": 40}` |
| Agent | `{"type": "finish", "claim": "done"}`, or `blocked`, or `needs_input` |

The agent starts in an empty folder with only `PATH`, `HOME`, `TMPDIR`, `LANG` and
`ASHNAZG_RUN_TAG`, which is used to find its children later. Name any other variable
it needs in `pass_env`. Values are never recorded. Running out of calls or time, bad
output, an early exit, and more `usage` messages than the call budget all count
against the agent.

Token counts are what the agent says about itself. An agent that reports zero tokens
gets a cost of zero. `model` can be any name of 1 to 200 printable ASCII characters,
such as `maker/model:version`. Use the same name in `pricing`. A name that contains a word
such as `token`, `secret` or `api-key` cannot have a price. One that reads like a
credential with its value, such as `token:large`, is also withheld in the evidence.

The agent and its children are stopped after each trial. A child that leaves the
process group is found on Linux only, and only if it keeps its environment. Elsewhere
the evidence says `detached_children: "not_checked"`.

This is not a sandbox. An agent running as your user can still read files on this
machine, including the manifest and expectations. For an agent you do not trust, use
another account or a container, and copy the expectations over only for `score`.

The tasks run in a private in-memory SQLite database, not in an app. No model has
been evaluated yet, so the example scores describe scripted clients only. `run` exits
0 when every trial is valid, and `score` when the evidence is complete and
comparable. Both exit 1 otherwise and 2 for invalid input. A single agent can be
complete, but there is nothing to compare it with. A run may plan at most 2,000 trials
and 500,000 calls.

## Export a private reproduction package and preview redacted attachments

From a source checkout, preview redacted issue attachments and their withheld
inventory using the [export preview fixture](../examples/debugging/export-preview.json):

```sh
python3 -B -m scripts.experience export-preview examples/debugging/export-preview.json
```

`export-preview` enforces an explicit `policy.public_fields` allowlist, strips
URL userinfo/queries/fragments, local filesystem paths, emails, and credentials,
sanitizes unsafe filenames, withholds raw unreviewed frames, free-form logs,
audience-restricted files, unrecognized attachment types, and any artifact whose
sanitizer raises an error, and builds `preview_text` and `export_sha256` from
the same immutable redacted bytes (`preview_sha256 == export_sha256`). Exit
codes are 0 for `passed`, 1 for `failed`, and 2 for invalid input.

For cross-machine reproduction packages, `scripts.repro_bundle.run(request, adapter)`
exports deterministic tar archives (`LocalArchiveAdapter`) containing only
allowlisted relative files plus redacted events/expected state while recording
private dependencies (such as APKs) by opaque alias and SHA-256 digest only.
`inspect` (default) and `import` verify archive limits, path safety, symlink
rejection, manifest completeness, and every member SHA-256 before extracting
anything; missing private inputs are reported in `required_inputs` without
fetching or substituting builds, and `finally:` closes only the acquired
workspace while preserving unrelated sentinels. Both workflows run offline
(`live_execution: "not_performed"`).

## Qualify backends per claim and shadow lightweight engines

From a source checkout, evaluate a read-only per-claim backend routing plan
using the [claim registry fixture](../examples/runtimes/claim-registry.json):

```sh
python3 -B -m scripts.experience claim-registry examples/runtimes/claim-registry.json
```

`claim-registry` evaluates a versioned companion registry keyed by `claim_id`,
`app_id`, `build_fingerprint`, `backend_id`, `runtime_version`, `device_class`,
`observation_method`, and tracked `dependencies`. Qualification requires
matching candidate/reference receipts (`scripts.compare_journeys.decide`), a
`comparison_id`, immutable relative SHA-256 receipts, and `reset_complete: true`.
A single contradictory false pass or incomplete reset suspends that route
immediately, dependency/build/runtime changes expire only affected claims, and
partial rows never combine into global support. Exit codes are 0 for `passed`,
1 for `failed`, and 2 for invalid input.

For opt-in shadow evaluation of pinned lightweight engines (`google-apksim`,
`aglose-apksim`), `scripts.lightweight_shadow.run(request, adapter, *, live=False)`
keeps engine configs, licenses, and version probes distinct, refuses untrusted
APKs before calling the adapter, preclassifies ABI, service, split, and
multiprocess gaps (such as `secondary_process` on single-process engines) as
`unsupported` without execution or fallback, compares launch, assertions
(including `false_pass` detection), semantics, pixels, and recorded effects
against an authoritative reference, cleans up only acquired roots in `finally:`,
and excludes all shadow rows from release gates (`release_gate_authority: false`,
`excluded_from_release_gates: true`). See the
[lightweight shadow fixture](../examples/runtimes/lightweight-shadow.json). Both
workflows run offline (`live_execution: "not_performed"`).

## Classify edits before retesting and build an offline static PR review

From a source checkout, classify an edit set into the minimum safe retest mode
using [edit-plan.json](../examples/development/edit-plan.json) or generate a
self-contained offline PR walkthrough from
[static-review.json](../examples/debugging/static-review.json):

```sh
python3 -B -m scripts.experience edit-plan examples/development/edit-plan.json
python3 -B -m scripts.experience static-review examples/debugging/static-review.json --html /tmp/review.html
```

`edit-plan` classifies added, modified, deleted, and renamed paths (both sides
of renames) plus native fingerprint/ABI metadata onto the ordered ladder
`no_op` < `refresh` < `restart` < `reinstall` < `native_rebuild`. Unknown
native impact fails closed to `native_rebuild`, layout roots and extensions are
configurable per repository, and data-preserving install stays separate from
data reset (`issues_reset: false` always).

`static-review` summarizes base/candidate digests, terminal verdict, changed
and unchanged cases, and prioritizes failed assertions over earlier visual
changes even when frames are `withheld` or `missing`. Its optional `--html`
output writes a single escaped, zero-script, zero-network HTML document with
strict CSP, explicit placeholders, and anchor links to the selected failure
(`live_execution: "not_performed"`). Exit codes are 0 for `passed`, 1 for
`failed` or `inconclusive`, and 2 for invalid input.

## Run a small check after each save

`scripts.edit_runner` watches the source folders you name. When a burst of saves
settles, it runs your build command, then your small test command, and reports one
current result. Replay the
[worked example](../examples/development/edit-runner.json) without running anything:

```sh
python3 -B -m scripts.edit_runner examples/development/edit-runner.json
```

It exits 1, because the late build for save 5 leaves save 7 pending.

To use it on a project, write a request like this and start it with `--live`. Stop
it with Ctrl-C.

```json
{
  "schema": 1,
  "run_id": "notes-app",
  "allow_live_execution": true,
  "workspaces": [{
    "workspace_id": "notes",
    "root": "path/to/project",
    "source_roots": ["src"],
    "ignore_paths": ["src/generated"],
    "ignore_names": ["__pycache__"],
    "build_covers": "restart",
    "build": {"argv": ["npm", "run", "bundle"], "timeout_seconds": 300},
    "test": {"argv": ["npm", "test", "--", "label"], "timeout_seconds": 60}
  }]
}
```

```sh
python3 -B -m scripts.edit_runner request.json --live --annotations /tmp/editor
```

- **The newest save wins.** A command that is already running finishes, but its
  result goes to `history`. It never replaces a newer failure or a pending save.
- **A result must match its sources.** The sources are checked during each command and
  hashed again after it. If they changed at any time, the result is `stale` and the
  runner starts over. After five such runs in a row, as with a build that rewrites its
  own sources, it ends as `inconclusive` with `sources_changed_during_every_run`. The
  next save starts again.
- **`build_covers` says what your build can handle:** `refresh`, `restart`,
  `reinstall` or `native_rebuild`. The [edit plan](#classify-edits-before-retesting-and-build-an-offline-static-pr-review)
  classifies every change since the last verified build. If it needs more than your
  build covers, nothing runs and the result is `inconclusive`. Rebuild by hand, then
  restart the runner. An optional `layout` tells the edit plan where your components
  live.
- **Nothing is ignored by default.** List generated files under `ignore_paths` or
  `ignore_names`, or a build that writes them will trigger itself.
- **`--annotations DIR`** keeps one `<workspace>.json` for an editor to read.
  `watching: false` means the runner has stopped.

The report goes to standard output and progress to standard error. The exit code is
0 when every workspace ends on `passed`, 1 otherwise and 2 for invalid input. A
workspace with no save is `idle`, which is not a pass.

Limits to know about:

- The runner assumes the sources were already built when it started
  (`baseline: "sources_at_start_assumed_built"`).
- Only the exit code decides a pass. Use a test command that fails when it selects
  no tests.
- Links inside a source folder are listed in `unwatched` and their targets are not
  read. More than 20,000 entries, 512 MiB, or one file over 16 MiB stops the check
  with a reason.
- Changing only the permissions or hard links of a file also counts as a change.
- With any `ignore_names`, or in a folder that can hold a file from `ignore_paths`,
  changes that are undone between two checks are missed: a file that is added and
  deleted, or a folder that is swapped out and back.
- The end of a failed command's output is kept in the report. A line that seems to
  show a password or a token is replaced with `[withheld: credential-like text]`. That
  check can miss one, and it can also withhold an ordinary line, such as one with
  `Variable 'token' is never used`. One line that is longer than the kept output is
  withheld too, because its start was not checked.
- The runner stops by itself after 8 hours. Set `max_seconds` for another limit.
- Commands and their children are stopped on exit, Ctrl-C, SIGTERM and a closed
  terminal. That includes a server your command starts, such as a Gradle daemon or
  an adb server, so start those yourself first. If the runner itself is killed with
  SIGKILL, its children stay. Children that leave their process group are found on
  Linux only, and only if they keep their environment. Elsewhere the report says
  `detached_children: "not_checked"`.
- It has been exercised on Linux with Python commands. Metro, Gradle, a device and
  an editor extension have not been tried.

## Run shared runner preflight and audit workflow dependency pins

From a source checkout, run an offline runner-prerequisite dry run using
[preflight-worked.json](../examples/ci/preflight-worked.json) or audit pinned
workflow references and runtime bindings using
[pin-audit-stale.json](../examples/ci/pin-audit-stale.json) and
[pin-audit-green.json](../examples/ci/pin-audit-green.json):

```sh
python3 -B -m scripts.shared_preflight examples/ci/preflight-worked.json
python3 -B -m scripts.pin_audit examples/ci/pin-audit-stale.json
python3 -B -m scripts.pin_audit examples/ci/pin-audit-green.json
```

`scripts.shared_preflight.run(request, adapter, *, live=False)` checks
profile-selected capabilities (`architecture`, `compiler`, `private_ports`,
`supervisor_revision`, plus `binder` and `docker` only when required) before
any build stub can run, never echoes environment values or mutates triggers,
and cleans up only workspaces acquired by the run in `finally:`. Separate
consumer job examples live in `examples/ci/preflight-alpha.json`,
`examples/ci/preflight-beta.json`, and `examples/ci/preflight-gamma.json`.

`scripts.pin_audit.run(request, adapter, *, live=False)` structurally scans
workflow `uses:` references (distinguishing local actions, reusable workflows,
external actions, and dynamic/unpinned forms while ignoring block-scalar shell
scripts), checks full 40-hex commit SHAs together with version comments, and
verifies `supervisor`, `image`, `catalog`, and `source_lock` bindings as
distinct checks (failing stale source collections even when `guest_built: true`)
while proposing minimal read-only fixes (`files_modified: 0`). Both tools run
offline (`live_execution: "not_performed"`) and return exit code 0 for
ready/passed, 1 for blocked/unknown/failed, and 2 for invalid input.

## Verify reverse search response ordering and measure time to verified work

From a source checkout, measure phase-by-phase time to verified work and unioned
host occupancy using the [verified time fixture](../examples/performance/verified-time.json):

```sh
python3 -B -m scripts.experience verified-time examples/performance/verified-time.json
```

`verified-time` separates queue latency (`enqueue`) from execution phases,
refuses mixed `clock_domain` values unless a `clock_calibration` record covers
every domain, unions overlapping occupancy intervals per host (including failed
and retried trials), counts only distinct planned first-attempt (`attempt == 1`)
successes, exposes unobserved cleanup or open occupancy intervals explicitly
without treating them as zero, and flags faster-launch/slower-verification runs
as end-to-end regressions. Exit codes are 0 for `passed`, 1 for `failed` or
`inconclusive`, and 2 for invalid input.

For out-of-order search response testing, `scripts.search_order.run(request, adapter, *, live=False)`
issues all queries before releasing any response barrier, delivers responses in
`completion_order` (for example newer `B` before older `A`), checks every
declared display surface independently (checking map viewports only when `"map"`
is declared so list-only fixtures require no map SDK/selectors), distinguishes
canceled requests from actually delivered stale responses, preserves ordering
evidence to rule out count-only checks, and verifies `finally:` session cleanup.
See the [search order fixture](../examples/resilience/search-order.json). Both
workflows run offline (`live_execution: "not_performed"`).

## Check provider capability eligibility and preview campaign media locally

From a source checkout, evaluate social provider capability eligibility using
[provider-matrix.json](../examples/social/provider-matrix.json) or project
local still-frame safe areas and captions using
[media-preview.json](../examples/social/media-preview.json):

```sh
python3 -B -m scripts.experience provider-matrix examples/social/provider-matrix.json
python3 -B -m scripts.experience media-preview examples/social/media-preview.json --svg /tmp/preview.svg
```

`provider-matrix` evaluates a dated local rules table (or caller-supplied
`policy_rules`) in strict order: policy freshness/completeness first, provider
audience and account-class restrictions before account permissions and user
approvals, and credential-free local previews/exports without account
connections. Ineligible internal uploaders stay `unavailable` with a
`human_export_alternative` even when every scope and approval is granted, and
no remote write tool is exposed (`outbound_requests: 0`,
`remote_write_exposed: false`).

`media-preview` normalizes 0°/90°/180°/270° source rotations before projecting
source rectangles through separate `scale_to_cover` and `scale_to_fit` passes
onto versioned platform safe-area guides (or custom guides), flags clipped
edges and overlapping regions with exact coordinates, treats unknown guides or
absent caption bounds as `unassessed` (`needs_review: true`), and emits an
escaped, zero-script, zero-network SVG overlay via `--svg`. Both commands run
offline (`live_execution: "not_performed"`) and return exit code 0 for
`passed`, 1 for `failed` or `inconclusive`, and 2 for invalid input.

## Isolate account workspaces and audit legacy runner retirement readiness

From a source checkout, verify account-bound workspace isolation using
[account-binding.json](../examples/social/account-binding.json) or audit
whether legacy emulators and self-hosted runners can be retired across live
branches using
[retirement-audit-keep.json](../examples/ci/retirement-audit-keep.json) and
[retirement-audit-eligible.json](../examples/ci/retirement-audit-eligible.json):

```sh
python3 -B -m scripts.account_binding examples/social/account-binding.json
python3 -B -m scripts.experience retirement-audit examples/ci/retirement-audit-keep.json
python3 -B -m scripts.experience retirement-audit examples/ci/retirement-audit-eligible.json
```

`scripts.account_binding.run(request, adapter, *, live=False)` pins each
workspace to a distinct storage root, session namespace, and immutable
expected alias, forbids pooling signed-in profiles, verifies authenticated
identity from an approved provider integration or controlled double before
compose and again before sensitive actions (never trusting display names,
avatars, or cached screens), requires fresh owner confirmation to rebind,
persists only opaque aliases in reports, and cleans up only acquired handles in
`finally:`.

`retirement-audit` traverses supplied workflow trees, local reusable workflows,
and referenced scripts across all active refs without switching branches
(`load_git_ref_trees` reads Git trees read-only), distinguishes real emulator
launches, manual fallbacks, documentation mentions, and unresolved references,
propagates shared asset dependencies (such as an AVD keeping a shared SDK),
verifies per-ref policy, full-suite revision-pinned receipts, ownership, runner
observability, inactivity, and rollback docs, and returns an advisory `keep` or
`eligible_for_review` verdict (`devices_deleted: 0`, `triggers_modified: 0`).
Both tools run offline (`live_execution: "not_performed"`) and return exit code
0 for passed/eligible, 1 for failed/locked/keep/inconclusive, and 2 for invalid
input.

## Verify map viewport results, version fixture people and check target reachability

From a source checkout, verify map viewport result refresh using
[map-results-stale.json](../examples/native/map-results-stale.json) and
[map-results-pass.json](../examples/native/map-results-pass.json), build and
compare seeded synthetic people and relationships using
[fixture-people.json](../examples/fixtures/fixture-people.json), or check
target reachability under overlays and IME bounds using
[reachable-target.json](../examples/accessibility/reachable-target.json):

```sh
python3 -B -m scripts.map_results examples/native/map-results-stale.json
python3 -B -m scripts.map_results examples/native/map-results-pass.json
python3 -B -m scripts.experience fixture-people examples/fixtures/fixture-people.json
python3 -B -m scripts.experience reachable-target examples/accessibility/reachable-target.json
```

`scripts.map_results.run(request, adapter, *, live=False)` pans a map adapter,
triggers an optional configured refresh control or auto-refresh, reconciles
paginated results against the seeded dataset and explicit edge-inclusion rules,
verifies detail selection identity, records optional tile diagnostics via
`scripts.map_evidence.crop` / `changed_ratio`, emits separate `movement`,
`tile_evidence`, `list_refresh`, and `detail_selection` verdicts (failing
stale lists even when counts and tiles match), and cleans up only acquired
handles in `finally:`.

`fixture-people` builds deterministic opaque IDs from `(namespace, seed)`,
validates referential integrity for actors and resources, derives expected
visibility matrices (keeping pending invites and private resources isolated),
compares restored platform snapshots strictly by logical IDs, checks distinct
workspace storage roots, and provides atomic `export_fixture_bundle` and
`hydrate_platform_store` helpers.

`reachable-target` normalizes rotation and scale into one half-open coordinate
system, clips targets to `app_window` and `insets`, subtracts opaque overlays
and visible keyboard bounds via exact 2D rectangle decomposition, invalidates
stale sampled geometry on generation/frame/keyboard changes, distinguishes
`visible`, `partly_covered`, `fully_covered`, and `unknown`, and separates
geometry advice from permitted `action_probe` touchability proof. All three
tools run offline (`live_execution: "not_performed"`) and return exit code 0
for `passed`, 1 for `failed` or `inconclusive`, and 2 for invalid input.

## Group repeated failures, clarify ambiguous targets and detect localization clipping

From a source checkout, group repeated failures across locales using
[failure-groups.json](../examples/debugging/failure-groups.json), evaluate
bounded non-sensitive target clarification using
[clarify-target.json](../examples/agents/clarify-target.json), or detect
localization clipping across font scales and viewport widths using
[clipping.json](../examples/accessibility/clipping.json):

```sh
python3 -B -m scripts.experience failure-groups examples/debugging/failure-groups.json
python3 -B -m scripts.experience failure-groups examples/debugging/failure-groups.json --text
python3 -B -m scripts.experience clarify-target examples/agents/clarify-target.json
python3 -B -m scripts.clipping --request examples/accessibility/clipping.json
```

`failure-groups` normalizes build paths, request-ID digits, and UUIDs while
preserving exception classes, app stack symbols, endpoint templates, stages,
and assertion IDs, collapses localized text only when a stable typed key is
present, keeps unknown signatures separate, separates incompatible build
families, and preserves every attempt with separate first-attempt and recovery
counts plus attempt references. It exits 0 on valid input and 2 on invalid
input.

`clarify-target` applies task constraints before counting candidates, resolves
unique stable IDs with zero questions, asks one bounded non-sensitive question
bound to `(snapshot_id, generation)` when multiple valid targets remain or a
required slot is missing, discards stale replies, and re-reads candidates after
a reply so removed or replaced rows cannot authorize a tap. It exits 0 when all
targets resolve, 1 when clarification or refusal occurs, and 2 on invalid input.

`scripts.clipping.run(request, adapter, *, live=False)` normalizes parent and
child bounds into shared units, intersects visible text extent with clipping
ancestors, evaluates rendered text and ellipsis flags independently of
`accessibility_label` (failing ellipsized primary actions even when their
accessibility label is complete), marks only `allowed_truncation: true`
controls as `exempt`, requires a second settled render pass per configuration,
and releases only acquired handles in `finally:`. All three tools run offline
(`live_execution: "not_performed"`) without touching devices or the network.

## Plan split installs, rehearse upgrades and detect duplicate fetches

From a source checkout, compute the smallest valid split APK install plan using
[split-plan.json](../examples/adoption/split-plan.json), rehearse an upgrade
and rollback with isolated per-schema state using
[upgrade-rehearsal.json](../examples/adoption/upgrade-rehearsal.json), or
detect duplicate requests within a screen focus using
[duplicate-fetch.json](../examples/development/duplicate-fetch.json):

```sh
python3 -B -m scripts.experience split-plan examples/adoption/split-plan.json
python3 -B -m scripts.upgrade_rehearsal --request examples/adoption/upgrade-rehearsal.json
python3 -B -m scripts.experience duplicate-fetch examples/development/duplicate-fetch.json
```

`split-plan` verifies identical package and version across archive splits,
resolves transitive required module dependencies, selects compatible ABI,
density, and locale splits once each, refuses incompatible ABIs or unsupported
delivery modes with no executable plan, distinguishes `compressed_bytes` from
`installed_bytes`, and compares against pinned `expected_bundletool_files`.

`scripts.upgrade_rehearsal.run(request, adapter, *, live=False)` checks host,
helper, protocol, guest catalog, and session schema compatibility, blocks on
active affected leases or unknown migration directions, stages and validates
candidates in versioned directories, journals every phase for interrupted-switch
recovery, keeps newer schema state isolated from previous binaries, disables
rollback when `previous_manifest` is absent, and cleans up only acquired handles
in `finally:`.

`duplicate-fetch` groups network events by `(navigation_id, focus_seq)`,
computes canonical logical keys while redacting raw query values before
recording, separates distinct focus visits, pagination pages/cursors, retries,
prefetches, and intentional refreshes from unintended effect duplicates, and
routes events missing a focus ID into `unclassified` (`inconclusive`). All
three tools run offline (`live_execution: "not_performed"`) and exit 0 on
`passed`, 1 on `failed`/`blocked`/`inconclusive`, and 2 on invalid input.

## Check transient privacy, reconcile uncertain actions, measure cost per goal and expose route coverage

From a source checkout, scan account-switch frame sequences for transient leaks
using [transient-privacy.json](../examples/outcomes/transient-privacy.json),
reconcile an uncertain lost-reply action via read-only receipts using
[action-reconcile.json](../examples/outcomes/action-reconcile.json), compare
policy token/cost coverage per verified goal using
[cost-per-goal.json](../examples/agents/cost-per-goal.json), or verify UI vs.
service/setup route proof using
[route-coverage.json](../examples/agents/route-coverage.json):

```sh
python3 -B -m scripts.experience transient-privacy examples/outcomes/transient-privacy.json
python3 -B -m scripts.experience action-reconcile examples/outcomes/action-reconcile.json
python3 -B -m scripts.experience cost-per-goal examples/agents/cost-per-goal.json
python3 -B -m scripts.experience route-coverage examples/agents/route-coverage.json
```

`transient-privacy` scans every sampled frame across declared owner transitions
for forbidden prior-owner opaque markers, records `first_offending_frame_id`
even when the final screen settles on the new owner, computes `sample_rate_hz`
and `coverage_ratio`, and returns `inconclusive` (`continuous_safety_proven:
false`) whenever dropped intervals leave an observation gap.

`action-reconcile` uses a read-only `ReadOnlyObserver` boundary (zero extra
mutations or taps), preserves `dispatch: "unknown"` immutably on lost replies
and timeouts, rejects unrelated, untrusted, stale, or expired receipts, reuses
`effect_count` to classify `once`, `duplicate`, `absent`, or `unresolved`, and
appends a `linked_observation` record.

`cost-per-goal` deduplicates identical `call_id` receipts (failing on
conflicting duplicates), includes failed, repeated, and abandoned work in the
numerator, divides by distinct verified `(goal_id, seed)` pairs (marking zero
denominators undefined), keeps missing token counts and unpriced models unknown
rather than estimating `$0`, and compares policies on frozen seeds.

`route-coverage` validates companion route requirements against the frozen flow,
records routes only from `adapter_boundary` events (ignoring `agent_claim`
entries), keeps seeding and `service_write` shortcuts separate from UI-required
steps, and reports `outcome_proven` and `route_proven` independently. All four
tools run offline (`live_execution: "not_performed"`) and exit 0 on `passed`, 1
on `failed`/`inconclusive`, and 2 on invalid input.

## Select tests by feature, import lab matrices, budget overflow and track retry debt

From a source checkout, suggest cases for a change using
[feature-selection.json](../examples/ci/feature-selection.json), translate an
exported cloud device matrix using
[lab-import.json](../examples/ci/lab-import.json), compare the local queue with
a budgeted remote job using
[overflow-plan.json](../examples/ci/overflow-plan.json), or list retry debt using
[retry-debt.json](../examples/ci/retry-debt.json):

```sh
python3 -B -m scripts.experience feature-selection examples/ci/feature-selection.json
python3 -B -m scripts.experience lab-import examples/ci/lab-import.json
python3 -B -m scripts.experience overflow-plan examples/ci/overflow-plan.json
python3 -B -m scripts.experience retry-debt examples/ci/retry-debt.json
```

Only the first example exits 0. The other three contain unmet requirements,
blocked scenarios and open debt on purpose, so they exit 1.

`feature-selection` follows component imports to the screens and cases they
affect, then adds the cases that depend on those, all prerequisites and the
mandatory cases. It runs in shadow mode and never changes required checks. It
selects every case when:

- the change is empty, unknown or reaches a shared module
- the graph is absent, stale or has no revision to compare
- the graph has a hole that could hide an affected case, such as a component
  without an import record, or an excluded case that has no screen or depends on
  a case without one; `mapping_gaps` names each hole
- the retained results are incomplete or show a miss
- a changed path is one that `scripts/suite_impact.py` always runs in full: build
  and lock files, and anything under its `ALWAYS_FULL` folders, which include
  `src/`, `scripts/` and `platform/`
- `audit_index` is a multiple of 10

A setup case that opens no screen, such as one that seeds data through an API,
still needs a mapping. Give it a screen of its own whose components are the files
it runs, and add import records for those files.

Pass `retained_full_results` from a complete run of the same revision to detect
failures the narrow selection would have missed. Partial results can still prove
a miss, but never a `passed` audit; `retained_results_missing` lists the absent
cases. The audit tests the narrow selection only when `audit_baseline` is
`narrow`. When it is `full`, the change runs everything by policy, so a `passed`
audit says nothing about the graph. A project that keeps its code in a top-level
`src/` folder always gets that result.

`lab-import` keeps the original entry IDs, order and unknown fields, and marks
each expanded row `local_executable`, `needs_hardware`, `unsupported_locally` or
`untranslatable`. `unmet_requirements` says why a row cannot run. The top-level
`unsupported_locally` count covers every row that cannot run locally, whatever
the reason. The tool never downgrades a physical-device case: list
`physical_device` in `supported_hardware_features` only if you have one.

An unknown required option blocks translation. So does requirement-like metadata
at any depth, unless its value is `false`, `null` or empty: a field whose name
starts with `require` or mentions a physical or real device, or a misplaced
dimension such as `sdk` or `testType`. Other vendor spellings, such as `api_level`
or `language`, are not recognized. They are kept in `preserved_unknown_fields`, so
check that list before you trust a match.

If an entry field or a supported option holds only labels or history, for example
`requirement_id` or `last_run`, list it in the top-level `informational_fields`.
Nothing inside a listed field is checked, in any entry, and each entry summary
repeats the names it relied on. For a nested name, list the outer field. The exact
dimension and hardware names, such as `sdk` or `physical_device`, cannot be
listed. A vendor name such as `physical_device_required` can, so set
`requires_physical_device` first.

Dimensions the export leaves out are listed in `unspecified_dimensions`. Local
capabilities are matched one dimension at a time, so a `local_executable` row can
still name a combination that no single local device supports. The compact form
takes only `locales`, `devices` and a `local_supported` count, so its rows are
`not_attributed` unless the count is zero or covers every row.

`overflow-plan` proposes a remote job only when the provider, rate card, export
permission, consent, artifact allowlist and spending cap all check out. It
compares the exact cost with the cap, and stays local when the declared
uncertainty could exceed the cap or cancel the time saved. `blocking_reasons`
lists every check that failed. `billable_seconds` includes the setup time but not
the remote queue. An omitted `uncertainty_s` counts as zero. Scenarios in one
batch share one date, and each is checked against its own cap, not against a
shared total. The tool never uploads, books or bills anything. The compact form
has no export policy, so it always stays local.

`retry-debt` keeps the first result of every case next to its retries, and
separates planned replicas, infrastructure retries and recovered assertion
failures. Every failure and every retry is debt, even a recovered one, unless an
active exception covers the case. So is a case whose latest result is skipped or
missing. Importing the same run twice changes nothing.

Within one `run_id`, number replicas from 0 and attempts from 1. A gap in those
numbers counts in `missing_attempts` and is debt, so shards that split the
replicas of one case must share a `run_id`. An import that drops the last attempt
or replica looks complete, so import whole runs.

An exception counts as expired from its `expires_on` date, and its case stays in
the report even if it never ran. Runs have a date but no time, so when same-day
results disagree the report shows the worst one. For the same reason,
`never_rerun` is true only when the failure was not retried in its own run and no
other run executed the case on the same or a later date. `recurrence_count` is
the number of runs that failed, and `age_days` counts from the oldest debt that is
still open. `window_days` flags recent failures and does not hide older ones. With
no runs at all, the outcome is never `passed`.

All four tools run offline (`live_execution: "not_performed"`) and exit 0 on
`passed`, 1 on `failed`/`blocked`/`inconclusive`, and 2 on invalid input. Text that
looks like a credential is invalid input, and that includes ordinary phrases such
as "token expired" or "password reset", so reword those.
