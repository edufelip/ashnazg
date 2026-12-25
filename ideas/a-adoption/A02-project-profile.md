# A02 · Generate a project profile

[All plans](../README.md) · Installation and adoption · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Infer candidate build, app ID, launch target and test command from a trusted checkout. Emit a reviewable local file.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-24 |
| Evidence | [tests/test_experience_project_profile.py](../../tests/test_experience_project_profile.py) |

**Required when implementing A02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Start with the released binary, pinned source and two empty developer homes. Keep downloads explicit.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/dev_app.py`](../../scripts/dev_app.py) · `acceptance_checklist`
- [`scripts/android_bundle_check.py`](../../scripts/android_bundle_check.py) · `select_expected_members`, `check_bundle`
- [`docs/real-app-development.md`](../../docs/real-app-development.md)

## Input and expected result

Trusted project root and explicit variant hint → sorted candidate application IDs, build arguments, test arguments and unresolved choices.

**Worked example** · applicationId=com.demo and DEV suffix=.dev should produce com.demo.dev. Leave a computed suffix unresolved.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"applicationId": "com.demo", "flavor": "dev", "suffix": ".dev"},
  "expect": {"package": "com.demo.dev"}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/project_profile.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_project_profile.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Parse package scripts and literal Gradle flavor declarations as data. Resolve applicationIdSuffix only for unambiguous literals. Bound traversal to the selected root and skip symlinks, secrets and generated trees.
4. [x] Group candidates by app, variant and launchable activity. Use the variant selected by the caller. Never infer a preferred flavor from its name. Put unresolved dynamic expressions into a review list. Emit structured argument arrays without shell expansion.
5. [x] Create small Expo and plain Gradle sample roots. Use distinct flavor names and different module paths. Compare the proposed profiles with each fixture’s declared launch targets. Saving a profile must be explicit and refuse existing files.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · Resolve the requested variants in two clean synthetic projects and reject an ambiguous production flavor without running it.
- [x] **Failure case** · Include a package script that would write a sentinel file if executed. Detection must leave the sentinel absent and two matching flavors undecided.
- [x] **[Project independence](../README.md#project-independence)** · Use one Gradle module named mobile and one Expo fixture with a different application ID and flavor. Neither root may require a known directory layout.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_dev_app.py).

```sh
python3 -B -m unittest -v tests.test_experience_project_profile
python3 -B -m unittest -v tests.test_dev_app
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-24** · Added `scripts/experience/project_profile.py`, its tests, and the example roots `project-profile-expo` (Groovy, flavors `preview` and `shop`, module `:app`) and `project-profile-gradle` (Kotlin, two flavor dimensions, module `:mobile` stored in `clients/handheld`). `project-profile.expected.json` declares their launch targets separately from the code.
  - Red step: `python3 -B -m unittest tests.test_experience_project_profile` failed with `ImportError: cannot import name 'project_profile'`. Later gaps (renamed modules, a module that may be a library, `defaultConfig(shared)`, `buildSrc`, Kotlin-only forms) were also tested first.
  - Green step: `python3 -B -m unittest -v tests.test_experience_project_profile` → 56 tests OK in 0.5 s. `python3 -B -m unittest -v tests.test_dev_app` → 6 tests OK.
  - The ID rules were read in the Android Gradle Plugin 8.9.1 sources and then compared with Gradle. Gradle 8.11.1 only listed `applicationVariants` for scratch copies of both example roots and two rule projects (one Groovy, one Kotlin). All 30 variant names and application IDs were identical, and every proposed unit test task existed. Nothing was built.
  - Extra checks: 82,861 random edits of build files caused no crash and no complete profile with a withheld field. 33 deliberate defects in the module are each caught by a test.
- **2026-12-24** · Read-only runs on this repository's real projects. This is evidence, not a test. IDs were compared with `applicationId` in the APK `output-metadata.json` files, and activities with the merged manifests of an existing local build.

  | Project | Result | Built APK or merged manifest |
  | --- | --- | --- |
  | `agent-android` `:fixture` | Resolved: `dev.ashnazg.fixture`, `.MainActivity` | Same ID and activity |
  | `agent-android` `:agent` | ID `dev.ashnazg.agent`. Review: no launcher activity, because it is an instrumentation agent | Same ID, no launcher |
  | `fixtures` `:compose` | Resolved: `com.ashnazg.fixture.compose`, `.MainActivity` | Same ID and activity |
  | `fixtures` `:reactnative` debug, release | Resolved: `com.ashnazg.fixture.reactnative`, `.MainActivity` | Same for debug. No release build to compare |
  | `fixtures` `:reactnative` metro | ID `com.ashnazg.fixture.reactnative.metro`. Review: its own manifest changes the launcher | Same ID. The launcher is `MetroActivity`, so using the main manifest would have been wrong |
  | `fixtures` `:hermes` | ID `com.ashnazg.fixture.hermes`. Review: conditional module, manifest in another module | Same ID |
  | `fixtures/expo` | Package `com.ashnazg.fixture.expo`. Review: no `android` folder, so no variant, activity or command | Same ID in the APK built from a generated copy. The profile of that copy resolved completely |

  - The official Expo 54 and React Native 0.81.5 templates also resolved (`com.helloworld`, `.MainActivity`).
- **2026-12-24** · An independent review found places where a value was proposed although another file could change it. Each one got a failing test first, and all are fixed: scripts of parent projects that no `include` names, modules that configure another project, plugins in the settings script, `kotlin-*` names that belong to the checkout, flavors reached through a variable, a moved source set root, added manifests, and a flavor folder named like a generated folder (`src/target`). More credential forms in package scripts are now hidden, and a broken character in one no longer stops the command.
  - `python3 -B -m unittest tests.test_experience_project_profile` → 61 tests OK in 0.7 s. 27 more deliberate defects in the changed parts are each caught by a test. Five went unnoticed at first, so tests were added.
  - The comparison with Gradle above was not repeated. The rules for combining IDs did not change.
- **2026-12-24** · A second review found six more places where a value was proposed as certain although it was not. Each got a failing test first, and all are fixed.
  - `initWith` copied a build type whose own suffix was not readable, so the copy got a wrong package without a review entry. It is withheld now, unless a later literal suffix replaces it.
  - A module that includes a script, or that uses Android words next to a plugin that is not known, may be an app. Without `--module` the result is `incomplete` again.
  - `project.apply { from … }`, `project.apply { plugin … }` and `rootProject.apply { from … }` are now read like `apply { … }`.
  - `-storepass x`, `--pass x`, `sshpass -p x` and `--basic-auth a:x` in package scripts are hidden again. The first review's fix had made them visible. The check now lives in `scripts/experience/credential_text.py`, which the edit runner and the agent pack use too.
  - 64 tests OK. 23 deliberate defects in the changed parts and the credential check are each caught by a test. Four went unnoticed at first, so tests were added. The profiles of `:fixture`, `:compose` and `:reactnative` from the table above did not change.
- **2026-12-24** · A third review found no further value that was proposed wrongly for the selected module. It found these smaller problems, and all are fixed with a failing test first.
  - Kotlin's own `apply { }`, as in `tasks.jar.apply { from("raw") }`, was read as an included script, so the whole profile was withheld.
  - A second module with a plugin that is not known could be an app without any note. It is `unknown` if its plugin or script mentions Android, and its plugin is always listed.
  - Passwords that start with one to four digits, such as `DB_PASS=1234`, were visible again after the second review's fix. `maestro test login.yaml -p android` was hidden without a reason.
  - 69 tests OK in this module and the credential check. 39 deliberate defects in the changed parts are each caught by a test.
- **2026-12-24** · A fourth review found less common ways to include a script, such as `apply(mapOf("from" to "a.gradle"))` and `apply { ['a.gradle'].each { from it } }`. They were not noticed, so values from the module's own file were proposed as certain. They are withheld as `included_script` now.
- **2026-12-24** · A fifth review found the same gap for an `apply(...)` after a condition without braces, after `this.` and in a Kotlin `when` branch. A test with 577 random combinations of receivers, conditions and `apply` forms then showed one more, `if (x) apply { from(…) }`. These are closed. Kotlin's `publishing.apply { publications { … from(…) } }` had become an included script by mistake and is ignored again, as are `tasks.apply` and `distributions.apply`.
- **2026-12-25** · A sixth review found that the fifth had not closed all of them. `if (ci) apply<DevPlugin>()` proposed an ID as certain, while the same call without the condition did not. So did `findProject(":mobile")?.apply { from(…) }` and other receivers in brackets, such as `(this as Project)`. All of these are withheld or listed now. This time every combination was run instead of a random part: 945 ways to apply a plugin or a script to a project, none missed, and 168 uses of Kotlin's own `apply`, none withheld by mistake.
- **2026-12-25** · A re-check showed that those combinations left out some forms: `apply { if (ci) plugin("team.dev") }`, `(project).apply(common)` and `requireNotNull(project) { "…" }.apply { from(shared) }` still proposed an ID as certain. They are withheld or listed now.
- **2026-12-25** · Two more checks found further forms: `apply { type(DevPlugin::class.java) }`, `project.getPluginManager().apply("team.dev")`, `(project!!).apply(common)`, `DevPlugin().apply(project)` and `pluginManager::apply`. They are withheld now. `test_ways_to_apply_something_to_a_project` runs 3,542 combinations of place, receiver and form, and 560 other uses of `apply` that must not be withheld. That covers only the forms someone thought of. Gradle has more ways to add a plugin, so a proposed ID still needs a look before it is used.
- **2026-12-25** · A script made to be slow took minutes to read. More than 64 nested brackets go to review now, and so do `apply` calls once a script needs more than a million reads. In 753 random scripts of up to 250,000 characters, reading the `apply` calls took at most 0.54 seconds.
- **Not covered** · No proposed command was run and no app was started (`live_execution: "not_performed"`). Manifests inside dependencies, variants added by published plugins, `buildSrc` helpers and init scripts are not read. An included script or a plugin of one module is not assumed to change another module. The `project-profile` command is covered by `tests/test_experience_cli.py`.

## References

- [Callstack · agent-device](https://github.com/callstack/agent-device) — Multi-platform commands, typed client, remote sessions and replay.
- [Maestro Studio](https://github.com/mobile-dev-inc/maestro-studio) — Interactive flow authoring and inspection.
