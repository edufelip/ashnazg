# Mobile agent workflows

Run `cargo build --release --locked` from this checkout. The binary embeds the workflow modules and starts Python 3.10+ in isolated mode. Rebuild after editing Python. From a trusted source checkout you can substitute `python3 -B -m scripts.workflows` for `"$bin" workflow`. The examples below use the repository root as their working directory.

```sh
bin="$PWD/target/release/ashnazg"
p="$PWD/examples/workflows"
umask 077
out=$(mktemp -d)
"$bin" workflow --help
```

Use a fresh output directory for each run. Treat evidence as private. Commands, test scripts, optional adapters and binaries execute with your privileges. Review the exact files before use. Private working directories separate cooperative jobs but provide no sandbox for untrusted code.

## First test and edit checks

```sh
"$bin" workflow init examples/adoption/project-profile-gradle --variant northTrialDebug --out "$out/project.json"
"$bin" workflow test "$p/developer-test.json" --dry-run
"$bin" workflow test "$p/developer-test.json" --execute --receipt "$out/first.json"
"$bin" workflow watch "$p/developer-watch.json"
```

`init` inspects a checkout and proposes a configuration. Check the variant, launch identity, runner paths and suggestions. Supply the reviewed argument array under `commands.test.argv` and set `reviewed` to true. The second and third commands use a separate example that prints a marker. Replace that command with your actual test to measure onboarding. Relative project roots resolve from the invocation directory.

The watch example replays a source change during a build. For live use, configure real source directories and refresh, test and full rebuild commands. Remove the simulation section and run `watch CONFIG --live --execute`. A successful build alone cannot establish that an app displayed the new bundle. Include a bundle or revision check in the test command. See the [edit runner](experience.md#run-a-small-check-after-each-save).

## Parallel jobs and Android

```sh
"$bin" workflow spawn --command python3 "$p/fleet_worker.py"
"$bin" workflow fleet --workers 8 --prewarm 8 --items 8 \
  --command python3 "$p/fleet_worker.py" --sleep-ms 500
```

Local workers start in their own directories. Use absolute paths for programs and scripts. Prewarming allocates worker resources. The example measures local process dispatch and cleanup. A port assigned to a worker must still be bound by its consumer.

For mobile execution use **dedicated disposable API 35 x86_64 emulators**. Each serial must belong to the caller. This reinstalls both APKs and clears fixture data. Follow the [suite setup](parallel-testing.md) for Pillow and APK builds. The existing scheduler controls admission and the suite verifier checks results and teardown.

```sh
"$bin" workflow fleet --backend mobile --workers 2 --binary "$bin" \
  --serial "$FIRST_TEST_EMULATOR" --serial "$SECOND_TEST_EMULATOR" \
  --suite examples/suites/eight --timeout 300 --output "$out/suite" \
  --agent agent-android/agent/build/outputs/apk/debug/agent-debug.apk \
  --fixture agent-android/fixture/build/outputs/apk/debug/fixture-debug.apk
```

Keep the suite's original run identity and manifest digest separately for subsequent verification. Only the supervisor of an owned CI emulator should execute the example `ci-android.json`. That workflow checks the search results before and after a Help detour and includes a deliberately broken filter.

### Run a single job on a private ReDroid pool

Follow [ReDroid pool setup](redroid-pool.md) first. Use a fresh, dedicated active lease for exactly one job. Use the pool's existing size and default port range. Replenish the pool before measuring warm acquisition. Choose a job deadline that fits the remaining lease including time to acquire and release. The job runs on the host with the assigned loopback endpoint in `ANDROID_SERIAL`. It must honor that serial and check the intended device. Job stdout is discarded so write any evidence to a separate, private path.

```sh
"$bin" workflow warm --binary "$bin" --state-dir "$STATE_DIR" --size 2 \
  --binder-bootstrap "$BINDER_BOOTSTRAP" --session-id "$SESSION_ID" \
  --generation "$GENERATION" --owner-id "$OWNER_ID" --proof-file "$PROOF_FILE" \
  --timeout 30 --command adb get-state
```

A confirmed acquisition is followed by release even if the job fails. Exit 0 means the job passed and the pool confirmed release. Exit 1 means the job failed with verified release. Exit 2 means the result is inconclusive. In particular, if acquisition was interrupted or its result is uncertain, inspect the lease and pool before retrying. Use the owning pool's recovery procedure for any remaining slot. Do not reuse the lease for another job.

## Runtime selection and iOS recovery

```sh
"$bin" workflow route --input "$p/routing.json"
"$bin" workflow ios --input "$p/routing-ios.json"
```

The first command ranks the eligible candidates in a local evidence file. Inspect rejection reasons alongside the selected cost. This is a recommendation. A live launch still needs the [runtime gate](android-routing.md). The iOS example intentionally returns blocked with exit 2. To probe a private Linux installation, follow [x86Sim pool requirements](x86sim-pool.md), supply fresh host admission data, a reviewed executable, upstream checkout and a fresh private root. Opt in through the configuration and `--live`. Preserve the pool receipts and check stale-handle rejection, marker erasure and teardown. A pool probe cannot qualify an app or replace consecutive fresh trials.

## Branching, exploration and diagnosis

```sh
"$bin" workflow checkpoint "$p/explore-seed/state.json" --output "$out/seed"
"$bin" workflow fork "$out/seed" --name accepted --seed 7 --output "$out/accepted"
"$bin" workflow fork "$out/seed" --name declined --seed 8 --output "$out/declined"
"$bin" workflow explore "$p/explore-fixture.json" --goal Results --budget 8
"$bin" workflow replay examples/workflows/replay-failure.json
"$bin" workflow diagnose --recording "$p/diagnose-api-failure" --format text
"$bin" workflow diagnose --request "$p/diagnose-source-map.json"
```

Checkpoint and fork work on disposable mock state. They cannot roll back external writes or capture VM memory. Replay starts with a fresh fixture for each attempt. It follows the allowed taps, checks earlier assertions, then verifies that the target control really is missing or hidden on the declared screen. A successful command means it reproduced that failure twice. The underlying case remains failed. Diagnosis accepts recorded events and may produce hypotheses and a local bisect plan. It never checks out another commit. Inspect the evidence and confidence before assigning a cause.

Live exploration uses a separate [Android plan](experience.md#explore-a-live-android-fixture). Supply `--live`, the trusted `--ashnazg` path, `--session-id`, `--generation`, `--owner-id` and `--proof-file` for the existing lease. Start with a zero tap budget. Never allow destructive taps in the plan.

## Model evaluation

```sh
"$bin" workflow benchmark list
"$bin" workflow benchmark reference --calls 8 --time-ms 120000 --output "$out/reference.json"
"$bin" workflow benchmark score "$out/reference.json"
```

The pack uses synthetic mobile state and a fresh world per trial. Reference policies exercise the scorer, including its negative controls. For a real local model, run a trusted llama.cpp server bound to loopback with a model already loaded. Set PORT and MODEL to the server port and its model alias. The sample client sends only public task inputs, observations and its own previous actions to that server. It stops after six decisions or a repeated action.

```sh
"$bin" workflow benchmark run --calls 8 --time-ms 120000 --output "$out/model.json" \
  --agent-cmd python3 "$p/local_model.py" "$PORT" "$MODEL"
"$bin" workflow benchmark score "$out/model.json"
"$bin" workflow benchmark compare "$out/reference.json" "$out/model.json"
```

Keep seed, repetitions, task IDs and budgets identical. A process may implement any policy, including a script. Record the adapter, model and runtime versions separately. Token counts are agent-reported. Unknown cost or resource usage stays unknown. Do not extrapolate semantic trial throughput to devices.

See the [implementation plan](superpowers/plans/2026-12-26-agent-workflows.md) for acceptance targets and remaining platform qualification.

## Verified mobile lab

Start with a disposable fixture. Each guide describes the inputs and where live execution requires a trusted adapter. Use `"$bin" workflow COMMAND --help` for the installed interface.

| Task | Entry point |
| --- | --- |
| Verify UI, reopened state and API effects independently | [mcp --goal-dir](workflow-goal.md) |
| Evaluate Android and iOS tasks with explicit evidence | [devicepack](workflow-devicepack.md) |
| Replay a service and inject failures | [backend](workflow-backend.md) |
| Review a selector replacement | [repair](workflow-controls.md) |
| Find the first failing revision | [regression](workflow-regression.md) |
| Trace a control to its source | [locate](workflow-controls.md) |
| Inspect a run and hand control back | [console](workflow-console.md) |
| Exercise a native and WebView journey | [hybrid](workflow-hybrid.md) |
| Check timing, frames and geometry | [visual](workflow-visual.md) |
| Distribute compatible jobs | [grid](workflow-grid.md) |

Treat benchmark coverage and execution coverage separately. A catalog entry is a task definition. A fixture run tests the evaluator. Only an observed device trial can establish a device result. Likewise, local concurrency tests do not measure remote device capacity.
