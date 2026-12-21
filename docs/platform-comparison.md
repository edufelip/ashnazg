# Retained platform comparison

`python3 -m scripts.experience compare-retained` is a bounded, offline report
for one retained Android suite observation and one independent iOS observation.
It reads JSON and runner artifacts only. It does not start a device, simulator,
runtime, process, or network request, and it never writes a report or mutates
the supplied artifacts.

## Usage

For an Android `scripts.suite_runner` result directory and an iOS record that
was retained by an independent qualification flow:

```bash
python3 -m scripts.experience compare-retained \
  /path/to/android-suite \
  /path/to/ios-record.json \
  --flow examples/flows/guest-home.json \
  --case guest.home \
  --replica 0
```

The Android directory must contain the normal `manifest.json`, assignment,
result, cleanup, and `recordings/<index>/receipt.json` files. The loader runs
the existing `scripts.suite_evidence.verify` checks before using a receipt.
An iOS input may be a `record.json`, `observation.json`, or `receipt.json`.
When a suite has more than one case, `--case` selects the case explicitly.

The accepted iOS record is a qualification-compatible observation with:

- `platform: "ios"`, an accepted `source_kind`, `retained_observation: true`,
  and independently verified cleanup;
- `case_id`, the original flow `flow_sha256`, and a non-empty observed
  `assertions`/`actions`/`checkpoints` list of `{id, status}` objects; and
- optional strict `tree` and `frame` evidence.

The legacy x86Sim qualifier's `visible_targets` and lifecycle `stages` are not
assertion receipts. A record containing only those fields is reported as
`blocked`, even if its qualification flag is true.

## Producing an iOS action receipt from an x86Sim trial

The built-in signed-out x86Sim profiles write a `result.json` and a matching
`journey-evidence.json`, but their rows use legacy `tap_id` target names rather
than the shared flow step IDs. The offline adapter maps one already-completed
trial to the shared contract only when every row matches the explicitly
supplied schema-1 iOS flow in order, operation, target, name, status, and
bounded observation details:

```bash
python3 -m scripts.experience.ios_observation \
  /path/to/x86sim-trial-directory \
  --flow examples/flows/profile-housegains.json \
  > /path/to/ios-record.json
```

The command is read-only. It does not start x86Sim, inspect a live session, or
write into the trial directory. `compare-retained` can also receive the trial
directory directly with `--flow`; the loader invokes the same adapter in
memory. It requires the profile's bundle and executable hashes, exact
`result.json`/`journey-evidence.json` agreement, all shared steps, and ordered
`test_ready` → `flow_done` → `stopped` → `cleaned` stages. A missing, truncated,
reordered, or target-mismatched row is rejected; no action is inferred from
`visible_targets` or a lifecycle summary. Non-passing rows are retained as
non-passing and cannot qualify a comparison.

The adapter currently covers the signed-out profile action set (`assert_visible`
and `tap`) and validates optional legacy absence, text, and retained PNG rows;
unsupported flow operations are rejected. The resulting action receipt proves
the shared action IDs and statuses, not a semantic tree. A real matched
Android+iOS comparison still needs an independently retained iOS tree and,
for visual comparison, a retained frame whose bytes are rechecked by the
comparison loader.

## Report semantics

The report has no score, winner, or platform ranking. It retains the evidence
boundaries as separate fields:

- `asserted_actions` is `passed` only when the case, original flow digest, and
  exact asserted action IDs and statuses match. Missing IDs, different flow
  digests, or a platform-specific action set are `blocked`.
- `semantic_equivalence` compares only `testId`, role, visibility, and enabled
  state. Missing or malformed trees are `inconclusive`; duplicate IDs are
  `blocked`.
- `presentation` reports bounds and allowlisted label hashes as `same` or
  `different`. A different layout, font, label styling, or platform-specific
  geometry is not treated as a semantic failure.
- `visual` reports frame dimensions, SHA-256 identity, and an optional bounded
  pixel diff when both frame files are retained. A changed frame is visual
  evidence (`failed` in this field), not by itself a semantic failure. Missing
  frame evidence keeps the overall report `inconclusive`.

- `run_outcomes` repeats the status of both runs and of the Android suite. A
  suite with another failing case did not pass, so it also blocks a `passed`.

The top-level `status` is therefore a semantic/action claim: `passed` means
both runs passed and their action contract and semantic tree match, while
presentation differences remain visible. Two matching runs that did not pass
are `inconclusive`. `failed`, `inconclusive`, and `blocked` are never converted to
zero or a passing default.

## Current evidence boundary

The checked-in [retained comparison](evidence/2026-12-21-waves/retained-comparison.json)
contains Android runner artifacts only. The signed-out cross-platform flows in
[`docs/flows.md`](flows.md) and `scripts/flow_spec.py` define portable intent
for HouseGains, MyChampions, Comradia, and EasyPolitics, but this repository
does not currently contain a matched retained Android+iOS receipt with the
same observed action IDs. The existing audit consequently remains partial for
I79 and I72; this command reports that missing iOS receipt as a gate rather
than qualifying the flow from its definition alone.
