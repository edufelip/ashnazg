# aglose APKSim research trial

This directory records an isolated comparison arm for the JVM project
[`aglose/apksim`](https://github.com/aglose/apksim). The source is pinned to

```
ecef6887e70aec5956236e31c6fa78b61a5208f5
```

The trial is research-only. It is not registered with Ashnazg's backend
registry, does not change `BackendCapabilities`, and cannot be selected by an
`ExecutionGate`. A successful version probe is therefore not a production
compatibility result.

## Inputs and safety boundary

`scripts/aglose_apksim_experiment.py` validates one regular fixture APK before
building a command. It records the package, byte count, SHA-256, source commit,
host identity, JVM/API fields and workload ID. It rejects an APK package that
does not match the selected workload, duplicate or unsafe ZIP members, a
missing manifest, and files over the 512 MiB offline inspection bound.

The wrapper writes one private `experiment.json` receipt under the requested
output directory. Missing source, missing fixture, an unpinned checkout, or a
missing explicit host-execution approval produce `status: blocked`. A command
failure remains `status: failed`; it is never represented as zero latency or a
supported backend. The injected `runner` used by unit tests is labelled
`execution: synthetic` and must not be cited as a live run.

The real command is an explicit, offline Gradle invocation from a private copy
under the receipt directory (the original checkout is never the Gradle working
directory):

```text
<source>/gradlew --no-daemon --offline <task> --args '{"apk":"<fixture>","package":"<package>"}'
```

The default task is `run`; use `--gradle-task` when the pinned checkout's JVM
entry point names it differently. The CLI does not run this command unless
`--allow-execution` is present. It never invokes `adb install`, starts the
Ashnazg guest agent, or writes into the source checkout.

## Pairing with a reference arm

`pair_receipts(reference, experiment)` is the evidence bridge. It requires the
same workload ID, fixture SHA-256, package and host ID, and requires both arms
to have passed. The aglose source commit remains an arm-specific fact; matching
it to the reference does not establish parity. Missing or mismatched evidence
returns `status: blocked` and a reason list.

Example offline receipt generation:

```sh
python3 -B scripts/aglose_apksim_experiment.py \
  --output artifacts/private/aglose-trial \
  --source /private/aglose-checkout \
  --fixture /private/fixtures/fixture-debug.apk \
  --package dev.ashnazg.fixture
```

Without `--allow-execution`, this command performs validation and records why
the host trial is blocked. Running the JVM and any real APK remains an
explicitly approved acceptance-phase operation.
