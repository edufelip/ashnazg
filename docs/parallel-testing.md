# Parallel Android fixture tests

Use the Rust CLI built from this checkout with Python 3. The runner uses the Python modules embedded at build time. Rebuild after changing those modules. A test directory is data. It cannot contribute imports, hooks or executable commands.

## Plan before touching a device

From the repository root, build the debug fixture and instrumentation APKs with `make android-quality`. Use `cargo build --locked` to get the CLI.

```sh
bin=target/debug/ashnazg
suite=examples/suites/eight
agent=agent-android/agent/build/outputs/apk/debug/agent-debug.apk
app=agent-android/fixture/build/outputs/apk/debug/fixture-debug.apk
"$bin" test "$suite" --plan --workers 2 --split --api 35 --abi x86_64 --agent "$agent" --fixture "$app"
"$bin" test "$suite" --plan --workers 2 --repeat --api 35 --abi x86_64 --agent "$agent" --fixture "$app"
"$bin" capacity
```

Split plans contain eight identities. Repeat creates two replicas of each case for 16 distinct identities. Replica membership follows the workload even if only one executor is available. Select an explicit repeat count. Automatic sizing applies to split mode. Estimates from an older run require `--history DIRECTORY RUN_ID MANIFEST_SHA256` and matching platform, input profile, flow digest and verified results.

## Execute on dedicated test emulators

Only use idle, already booted emulators set aside for this project. Pick explicit serials for the two disposable instances. Execution reinstalls both project APKs, clears the fixture's data and starts instrumentation. This is a relaunch with application data reset. It preserves the Android installation. It is unsuitable for personal devices and shared interactive sessions.

```sh
umask 077
out=$(mktemp -d)/run
"$bin" test "$suite" --execute --workers 2 --split --api 35 --abi x86_64 \
    --serial "$FIRST_TEST_EMULATOR" --serial "$SECOND_TEST_EMULATOR" \
    --agent "$agent" --fixture "$app" --output "$out"
```

The output directory must be new. Preserve the run ID and manifest SHA-256 from the coordinator independently of the artifact store. To reproduce the verdict offline, supply those values from your original receipt.

```sh
"$bin" verify "$out" --run-id "$run_id" --manifest-sha256 "$manifest_sha256"
```

`--execute` needs Pillow for the pixel checks; without it the command stops with `PillowRequired` before touching a guest. Exit 0 requires every planned assertion and a verified teardown for each assignment. Exit 1 means a product assertion failed. Exit 2 covers an incomplete, canceled, unsupported, blocked, inconclusive or infrastructure result. Runtime or command-line validation errors can also occur before a suite is created. A lost action reply leaves the attempt inconclusive. The runner never repeats that action. Interrupted assignments retain their exclusions until cleanup is proven. The verifier binds identity, replica, generation, artifacts and terminal cleanup to the plan. Blocked cases must name their unmet prerequisites within their own replica. A worker shortage is an infrastructure failure.

Keep the private manifest, raw captures, host observations and per-worker data local. They can contain fixture input and private identifiers. Use the summary and JUnit projection for CI. The ledger protects cooperating invocations by the same user with the same state root. The shell must leave that root stable for every competing invocation. Separate users and external tools are outside that lock.

## Interpreting capacity and timing

A slot reserves 2 GiB for a prebooted fixture worker. The Linux sampler leaves 4 GiB in reserve, intersects the available CPU mask and ancestor quotas, and checks host and cgroup memory pressure. Missing telemetry limits parallelism to one. The cap is a conservative policy estimate. Set `ASHNAZG_KEEP_INTERACTIVE=1` across invocations to reserve an interactive slot when two or more slots are available. New starts are staggered. A queue deadline never authorizes a takeover.

The [staged emulator launcher](android-avd-baseline.md) needs additional
headroom for startup. It checks the full 4,608 MiB scope budget under the
boot permit before each launch. A slot count from `ashnazg capacity` alone
cannot establish how many new emulators will fit.

If the supervisor exits during a wait, the helper cancels its queued
request when it detects the closed reply pipe. A reservation that was
already granted stays charged until teardown is verified. For interrupted
work, preserve the incomplete result and follow the
[reconciliation procedure](sessions.md#admission-reconciliation) for the
affected reservation.

The current measurement window spans queueing through teardown. Preboot, provisioning, future replenishment and the build itself are outside that window. Host-wide samples include other processes and are unsuitable for attributing a speedup to Ashnazg. Compare only matched workloads and reset modes with complete first-attempt evidence. See the [wave audit](evidence/2026-12-21-waves/README.md) for the actual checks and remaining qualification work.


## Test two owners of the same checkout

Use the [guest and branch probes](guest-isolation.md) to check private state,
clipboard readback, two independent Metro builds and synthetic users. The
[read-only emulator trials](android-avd-baseline.md) measure provisioning
and disposal separately from the prebooted fixture workloads.

Generate a disposable pair of flows using `python3 -B -m scripts.session_isolation --generate "$new_suite"`. Run the split command above with this new directory and a fresh output directory. Each owner writes a different field marker. One taps 100 times and the other 115. Every tap has a semantic assertion and an independent PNG readback. Budget several minutes for this check.

Run `python3 -B -m scripts.session_isolation --verify "$out" "$run_id" "$manifest_sha256"`. The ordinary suite can pass serially. The isolation check additionally requires distinct session, owner, boot and worker identities, overlapping intervals, the exact action sequence, a full series of pixel markers, and verified cleanup. Its `frames_after_first_release` field counts observations made after the earlier teardown finished. Older recordings without a monotonic clock return null for that field.

## Audit a proposed test selection

Use `python3 -B -m scripts.suite_impact --run "$out" "$run_id" "$manifest_sha256" --coverage coverage.json --changed changes.json --index 1` after a full test. Changes is a JSON array of repository-relative paths. The coverage file has `schema` equal to 1, the full `workload_sha256`, a `coverage` object mapping paths to arrays of case IDs and an optional `smoke` list. A digest mismatch, unknown path, project-wide change or tenth run requests everything. A missed failure returns exit 1, lists the affected case IDs and requires the full suite. This command audits the selection without removing tests from the run.


Add `--next-coverage "$out/coverage-next.json"` to write a new private map.
The audit adds each missed case to the changed paths and the mandatory smoke
list. It refuses to overwrite an existing file. The original audit still
exits 1 on a miss. Recheck the same complete results with the new file before
adopting the proposed mapping. Qualification always uses the full workload.

## Pin both APKs before execution

From the repository root, use the paths defined above. This generates a private launch request. The CLI checks the package and SHA-256 of each APK. Recreate the request after a rebuild.

```sh
request_dir=$(mktemp -d)
request="$request_dir/launch.json"
python3 - "$agent" "$app" "$suite" >"$request" <<'PY'
import hashlib, json, sys
from pathlib import Path

def apk(path, package):
    file = Path(path).resolve(strict=True)
    return {"path": str(file), "package": package,
            "sha256": hashlib.sha256(file.read_bytes()).hexdigest()}

print(json.dumps({
    "schema": 1, "backend": "adb", "api": 35, "abi": "x86_64",
    "requires": ["ui.tree", "ui.tap", "ui.screenshot", "ui.text"],
    "suite": str(Path(sys.argv[3]).resolve(strict=True)),
    "agent": apk(sys.argv[1], "dev.ashnazg.agent"),
    "app": apk(sys.argv[2], "dev.ashnazg.fixture"),
}))
PY
"$bin" run --plan "$request"
"$bin" run --execute "$request" --serial "$FIRST_TEST_EMULATOR" --output "$request_dir/result"
```

The dry run validates local inputs without claiming a guest. Only execution performs device preflight. This path uses the dedicated fixture lifecycle and releases each assignment after verification. A run receipt cannot be used to take control of a live session.

Use [a held launch](held-launch.md) to observe a single pinned flow before
allowing it to run. The supervisor can request another observation, continue
on the original lease or cancel without dispatching an action.

## Replaying a successful Android suite or reproducing a failure

Use a disposable, prebooted emulator and the original Native fixture APKs.
Keep the run ID and manifest digest from the original invocation. Supply the
approved suite independently. The runner compares its frozen plan and both
APK hashes with the pinned run before any installation. It also checks the
original assignments, outcomes, cleanup and recordings. Each invocation
requires a new output directory.

~~~sh
python3 -B -m scripts.android_rerun \
  --source "$FIRST_RUN" --run-id "$FIRST_RUN_ID" \
  --manifest-sha256 "$FIRST_MANIFEST_SHA256" --suite "$APPROVED_SUITE" \
  --agent "$AGENT_APK" --fixture "$FIXTURE_APK" --binary "$ASHNAZG_BIN" \
  --disposable-serial "$FIRST_TEST_EMULATOR" --output "$NEW_RUN"
~~~

The default performs only the comparison. Add `--execute` for a fresh run.
Supply one `--disposable-serial` per original worker. A clean match
returns `assertions_reproduced=true` and exit code 0. A reproduced failure
returns `assertions_reproduced=true` and the failing suite exit code 1. A changed
outcome exits 2. Each assertion must have the same identifier and result
in both runs. Frame hashes are evidence for review. Matching behavior
alone does not establish pixel equivalence.

## Dedicated Android control checks

These project tests require the current agent and Native fixture debug APKs,
a release CLI and an otherwise unused API 35 x86_64 emulator. They acquire
capacity, reinstall fixtures, clear fixture state and verify teardown. Keep
the working directory private. The viewport is specified in physical pixels.

~~~sh
umask 077
out=$(mktemp -d)
python3 -B -m scripts.android_control_probe \
  --disposable-serial "$FIRST_TEST_EMULATOR" --phases > "$out/controls.json"
python3 -B -m scripts.android_profiles \
  --disposable-serial "$FIRST_TEST_EMULATOR" --viewport 1080 2340 \
  --output "$out/profiles"
run_fixture_probe() {
  python3 -B -m "scripts.$1" --binary target/release/ashnazg \
    --disposable-serial "$FIRST_TEST_EMULATOR" \
    --agent agent-android/agent/build/outputs/apk/debug/agent-debug.apk \
    --fixture agent-android/fixture/build/outputs/apk/debug/fixture-debug.apk \
    "${@:2}"
}
run_fixture_probe android_generation > "$out/generation.json"
run_fixture_probe android_branch_probe --output "$out/comparison"
run_fixture_probe android_viewer_probe > "$out/viewer.json"
run_fixture_probe android_handoff --output "$out/handoff" --simulate-ack
~~~

The dispatch test exercises a stale numeric selector, a fixed test guest
that suppresses the exact Native reply after one accepted tap, and a moving counter.
A lost reply requires `unknown`. Both rejected targets require
`not_attempted`. Each check compares the semantic count with the pixel
marker. The phase test times ten additional snapshot, tap and screenshot
cycles on a monotonic host clock. Guest durations remain separate.

The profile check applies English and Brazilian Portuguese, two font scales
and light and dark themes to the fixture's own Views context. The activity
reports its applied resources and measured root dimensions. The runner
checks the PNG dimensions and background, bracketed by two independent
semantic captures. It saves one private frame per profile. A ninth control
removes the Continue button and must retain a failed assertion. Global
emulator settings stay unchanged.

The generation check rotates a private logical lease inside one physical
reservation. Both clients receive the same current selector. The old client
must be refused while the new one can tap exactly once. The branch check runs
the same fixture with two different expected counts and records the expected
failure. It saves the settled counter crops in the private comparison
directory and writes `comparison/report.json`. The viewer check interleaves
observation and semantic actions. Requested frame rates are pacing limits.
Use the observed frame and byte counts to describe actual traffic.

For a manual handoff, omit `--simulate-ack` and choose a fresh output
directory. Inspect the counter and run the printed acknowledgment command in
a second terminal within 60 seconds. The worker checks the current lease,
boot, complete snapshot and exact starting value before one input. It
consumes the acknowledgment before sending the tap. A lost reply therefore
requires investigation. The local worker gate covers only that worker's input.
It cannot stop an unrelated client or authenticate a human operator.
