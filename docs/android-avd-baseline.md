# Read-only Android Emulator baseline

`scripts/avd_baseline.py` records a cold-boot or an inventoried Quick Boot
baseline without opening the configured AVD writable. It is deliberately a
receipt tool, not a replacement for the existing project benchmark.

## Command model

Cold boot uses:

```text
emulator -avd <private-staged-name> -read-only -no-snapshot-load -no-window -no-audio -no-boot-anim \
  -no-snapshot-save -no-metrics -gpu swiftshader_indirect -grpc-use-token \
  -port <console> -grpc <grpc>
```

Quick Boot lists tags with the SDK's `qemu-img snapshot -l` on the staged
userdata overlay and checks the matching RAM file and snapshot metadata.
Some SDK releases continue through graphics initialization when asked to list
snapshots via the emulator. Disk inspection keeps inventory separate from
launch. The launch uses the exact confirmed name.

```text
emulator -avd <private-staged-name> -read-only -snapshot <inventoried-name> \
  -no-window -no-audio -no-boot-anim -no-snapshot-save -no-metrics \
  -gpu swiftshader_indirect -grpc-use-token -port <console> -grpc <grpc>
```

The tool refuses an assumed `quickboot` snapshot, an unowned/symlinked AVD
directory, an absent Quick Boot inventory entry, an invalid port allocation, or
a source/config hash change. It records `config.ini` and system-image hashes,
API, ABI, RAM, GPU/renderer values, snapshot names, command exit codes and
bounded logs. Readiness requires `sys.boot_completed`, package-manager
readiness and a selected serial. A row with incomplete readiness is `blocked`,
not a cold-boot substitute.

One and four instances are separate rows. A four-instance plan must receive
four distinct console/ADB/gRPC allocations from the parent session authority;
the tool does not allocate or take over ports itself. All four instances must
be ready and drained before a four-instance row can pass.

## Offline and acceptance modes

The normal CLI is guarded:

```sh
python3 -B scripts/avd_baseline.py --output artifacts/private/avd \
  --avd AshnazgAgentBenchmark --avd-dir "$ANDROID_AVD_HOME/AshnazgAgentBenchmark.avd" \
  --mode cold
```

Without `--allow-execution`, it writes a blocked receipt and starts no
emulator. Unit tests inject a runner and use synthetic logs; those rows are
labelled `execution: synthetic` and are not device evidence. The parent
acceptance phase owns the actual emulator process, ADB serial selection and
resource/leakage observations. A source mutation or cleanup failure invalidates
the baseline and is retained as a diagnostic.

The guarded live parent runner requires explicit source and authority-owned
ports. It never launches the configured source AVD. It copies the source into a
private temporary `ANDROID_AVD_HOME` using bounded GNU `cp --sparse=always`,
creates one isolated copy per instance, and removes that home only after every
owned process and port has been proven stopped:

```sh
python3 -B scripts/avd_baseline.py --allow-execution \
  --output artifacts/private/avd-cold-1 \
  --avd AshnazgAgentBenchmark \
  --source-avd-dir "$ANDROID_AVD_HOME/AshnazgAgentBenchmark.avd" \
  --sdk-root "$ANDROID_SDK_ROOT" \
  --mode cold --instances 1 --port-set 5554,5555,8554
```

For four instances, repeat `--port-set` four times. Quick Boot confirms the
inventory on the first private copy even when `--snapshot` is provided. A
single verified `--snapshot` may be reused by all four isolated copies;
multiple names are consumed in instance order:

```sh
python3 -B scripts/avd_baseline.py --allow-execution \
  --output artifacts/private/avd-quick-4 \
  --avd AshnazgAgentBenchmark \
  --source-avd-dir "$ANDROID_AVD_HOME/AshnazgAgentBenchmark.avd" \
  --sdk-root "$ANDROID_SDK_ROOT" \
  --mode quick_boot --instances 4 \
  --snapshot clean --snapshot seeded --snapshot trial-a --snapshot trial-b \
  --port-set 5554,5555,8554 --port-set 5556,5557,8555 \
  --port-set 5558,5559,8556 --port-set 5560,5561,8557
```

For a Linux trial with owned scopes and a capacity ledger, invoke
`python3 -B -m scripts.avd_baseline` with the same arguments and
`--ashnazg-bin "$PWD/target/release/ashnazg"`. Each slot reserves its
serial and all three ports. The ordinary ADB lease covers work on a guest
that has already booted. While holding the boot permit the launcher samples
capacity again. A new emulator needs the full scope limit in spare memory
above the protected floor and a negative pressure signal. Missing data
blocks startup. The receipt records the sample as `startup_headroom_bytes`
and the requirement as `scope_limit_bytes`. The older measurements in
[the startup trials](evidence/2026-12-21-waves/avd-trials.json) predate this
additional check. Startup is staggered. The first guest stays
alive while subsequent guests wait for admission. Each user scope has a
4,608 MiB ceiling and zero swap allowance. These limits belong to this
experiment. They do not define a general worker budget. Each guest reports
its process memory and cgroup memory both at readiness and when all are
ready. An exited sibling invalidates the trial. A missing disposal proof
keeps the reservation charged pending [reconciliation](sessions.md#admission-reconciliation).

Only the exact staged name may be returned by the live emulator console.
The Android boot property may retain the original template name after
Quick Boot. The emulator must also confirm a successful load of the selected
snapshot and show no fallback. Cold boots require the staged property.

The live receipt records the staged command and descriptor identities, exact
serial readiness (`get-state`, `sys.boot_completed`, package-manager output and
staged AVD identity), boot timing, bounded emulator logs, `/proc` RSS/HWM/peak
and cgroup observations, staged file-write telemetry, source tree/config/image
identity before and after, and post-stop process/console/adjacent-ADB/gRPC-port/
serial leakage. Console, adjacent ADB and gRPC ports are all preflighted before
launch. Quick Boot also requires a matching successful snapshot-load log line;
fallback or load-error lines block the row. A row is
`blocked` when any readiness, identity, cleanup, or nonmutation check is
incomplete; one healthy instance never makes a four-instance row pass. The
source AVD is not used as a writable fallback, and no cold result substitutes
for a missing Quick Boot result.

## Verify startup alongside an active worker

Use the [parallel test setup](parallel-testing.md) to define `bin`, `agent`,
`app` and an explicit `FIRST_TEST_EMULATOR`. The active run must use a
dedicated guest. Use a different staged AVD, separate ports and the same
capacity ledger for the cold boot. Keep both experiments on the same Linux
host and boot. These monotonic timestamps have no meaning across hosts or
reboots.

```sh
umask 077
work=$(mktemp -d)
python3 -B -m scripts.session_isolation --generate "$work/pair"
mkdir "$work/one"
cp "$work/pair/isolation.left.json" "$work/one/"
"$bin" test "$work/one" --execute --workers 1 --split --api 35 --abi x86_64 \
  --serial "$FIRST_TEST_EMULATOR" --agent "$agent" --fixture "$app" \
  --output "$work/active" > "$work/result.json"
```

Once counter frames start appearing, run the single cold trial in a
second terminal with `--ashnazg-bin` as described above. Save the
coordinator's run ID and manifest SHA-256. After both complete, pass the
cold trial's `baseline.json` as the last argument.

```sh
python3 -B -m scripts.startup_overlap "$work/active" "$run_id" "$manifest_sha256" "$cold_receipt"
```

The verifier checks the original 100-tap workload, assignments, action
sequence, verified cleanup, frame order and the full cold receipt. It
requires counter observations before admission and after readiness. It
counts only observations inside the measured startup interval, excluding
queue time and one second at either edge. At least two consecutive counts
must fall inside it. A pass establishes that the active case progressed
during startup. It does not estimate latency overhead or queue throughput.

For the complete one- and four-guest matrix, pass all four private receipts
to `python3 -B -m scripts.avd_summary`. The checker requires an admitted,
released and leak-free guest for each expected slot. See the
[measured trials](evidence/2026-12-21-waves/README.md#read-only-android-startup).
