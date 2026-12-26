# Control recovery and source lookup

`ashnazg workflow repair` and `ashnazg workflow locate` are offline,
review-gated helpers for UI drift. They consume a saved Ashnazg snapshot and
never start a device, call a service, or edit a flow/source file. Reports and
generated indexes written by the CLI are new files with mode `0600`.

## Repair a drifted selector

```sh
python3 -B -m scripts.workflows repair examples/workflows/controls-repair.json
```

The snapshot may contain `target` (or `selector`), `operation`, `nodes`,
`assertions`, `snapshotId`, and `build`. Nodes can be flat or nested. A node
is considered only when it is visible; the evaluator ranks, in order of
importance, stable semantic role, exact label and nearby labels, the ancestor
chain, route/handler context, and coarse visual context. Coordinates and
mutable values are not identities.

The result includes the old selector, proposed selector, all plausible
alternatives, confidence and margin, and `assertions_preserved`. The original
failure and assertion list are never rewritten. A single candidate must score
at least `0.82` and beat the next plausible candidate by `0.12` before a
repair can be considered confident. The replacement ID must be unique across
visible nodes. A pinned snapshot or build must match, and disabled actions
require review.

Only observational operations (`assert_visible`, `assert_enabled`, `observe`,
`read`, `inspect`, `verify_visible`, `snapshot`, `focus`, and `scroll`) may be
auto-recovered. Ambiguous or low-confidence candidates return `status:
review`/`unresolved`; `tap`, `click`, `save`, navigation, input, delete, and
other interactions require review by default. An interaction can be considered
only with an explicit `allow_interaction_recovery: true` (or
`auto_recover_interaction: true`) plus `risk: "low"`; the report records the
opt-in. The caller must also declare `side_effects: false`. Destructive
operations always require review.

Two equally plausible controls under the same ancestor therefore produce no
`proposed_selector` and `auto_applied: false`:

```sh
python3 -B -m scripts.workflows repair examples/workflows/controls-ambiguous.json
```

## Locate a visible control

Use a development-only source index supplied by instrumentation, or generate
one from a local checkout. The generated index keeps the build identity
provided by instrumentation. A plain text scan cannot prove a build match.

```sh
python3 -B -m scripts.workflows locate \
  --snapshot examples/workflows/controls-locate-snapshot.json \
  --repo /path/to/app \
  --write-index /tmp/controls-index.json
```

For a checked-in index, use `--index` instead of `--repo`:

```sh
python3 -B -m scripts.workflows locate \
  --snapshot examples/workflows/controls-locate-snapshot.json \
  --index examples/workflows/controls-source-index.json
```

Index entries have a relative `source` path and one-based `line` (optional
`column`), plus `testId`, role, label, component, route, handler, ancestry and
`recent_commits`. `build_digest`, `bundle_digest`, `source_sha256`, or
`manifest_sha256` bind an index to the snapshot when present. A mismatch is
`stale_build` and cannot return a location. Missing source files are
`stale_source`; duplicate source entries are `ambiguous`. No source path is
opened unless it is a regular file below the selected checkout root.

When no instrumentation map is present, checkout generation scans bounded
source extensions for React Native/Android/iOS-style `testID`, role, label,
route and handler properties. It skips `.git`, dependency, build, target and
artifact trees. Recent commits come from local read-only `git log`; no fetch or
network operation is performed. Absolute paths and production bundle paths are
discarded.

## JSON and exit status

Both verbs print one JSON report. `--output` writes the same report to a new
private file and refuses to overwrite. `--help` is available at each verb.

* Exit `0`: unchanged selector, auto-recovered low-risk selector, or unique
  current source location.
* Exit `1`: review, ambiguity, unresolved target, or stale build/source.
* Exit `2`: malformed input, missing required input, unsafe path, or another
  blocked operation.

The workflow is deliberately evidence-limited: it does not claim a live UI
change, source-map freshness, or a safe interaction solely from a visual
match. See the focused offline suite:

```sh
python3 -B -m unittest -v tests.test_workflow_controls
```
