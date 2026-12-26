# Autonomous mobile diagnosis workflow

## Goal

Turn an existing local mobile-run recording into a bounded, evidence-backed
diagnosis. The workflow is read-only: it does not contact a device, network,
remote Git, or mutate the repository. It should identify the first divergence,
separate observed facts from hypotheses, and attribute a likely cause when the
recording contains enough evidence. A curated set of ten deterministic defects
must reach at least 80% correct root-cause attribution; insufficient evidence
must be reported as `uncertain` rather than guessed.

## Scope and ownership

- `scripts/workflows/diagnose.py` owns the stdlib-only parser, evidence
  correlator, first-divergence selector, local Git attribution/bisect planning,
  minimal-reproduction reducer, uncertainty accounting, and CLI.
- `tests/test_workflow_diagnose*.py` owns deterministic unit and curated defect
  coverage.
- `examples/workflows/diagnose*` owns sanitized receipts and source maps used by
  the tests and the documented command examples.
- This lane does not launch an emulator, run ADB, call a network endpoint, run a
  remote Git operation, edit application code, or write a commit.

## Existing evidence contract to consume

Prefer the repository's existing recording shape:

1. `manifest.json` for run/case/flow identity and optional source-map metadata.
2. `recordings/<index>/receipt.json` for the joined attempt identity, status and
   assertion statuses (validated by `scripts.experience.contracts`).
3. `recordings/<index>/events.jsonl` for ordered `action`, `network`, `log`, and
   `frame` observations (the flight recorder's bounded, redacted format).
4. Optional `recordings/<index>/source-map.json` or manifest `source_map` for
   stack frame mapping. A source map is only trusted when its `source_sha256`
   agrees with the supplied build/source identity.
5. Optional `git.json`/request metadata for a local worktree, base and candidate
   revisions. Git commands are planning-only by default; `--bisect` emits a
   bounded command plan and never runs a checkout or remote fetch.

Raw credentials, URLs with query strings, arbitrary logs, and full frame bytes
are not copied into the diagnosis. Only redacted references, hashes, status,
timings and bounded snippets are retained.

## Implementation tasks

1. Define a strict schema loader for a recording directory or a JSON request.
   Validate receipt identity, event sequence, timestamps/clock domains,
   relative artifact paths, bounded payloads and source-map hashes. Preserve
   `unknown`/`inconclusive` when required evidence is absent or contradictory.
2. Correlate ordered action/assertion/frame/network events. Select the first
   semantic divergence (failed assertion, missing/changed postcondition, crash,
   network failure, or missing proof) before cosmetic frame differences. Return
   both the selected divergence and the evidence rows that support it.
3. Attribute causes using independent signals: failed request status/timeout,
   request-to-action linkage, symbolicated stack frame and source-map lookup,
   crash/log markers, build/branch/flow identity, and local `git blame`/bounded
   `git bisect` command evidence. A single correlated signal is a hypothesis;
   two independent signals are `likely`; contradictory or missing signals stay
   `uncertain`.
4. Produce a minimal reproduction by removing irrelevant ordered actions from a
   disposable deterministic fixture while preserving the selected failure
   contract. Use a bounded run budget and report `not_attempted` when the
   fixture is not explicitly disposable or the failure is unstable.
5. Emit a stable JSON report and concise text summary. Include first divergence,
   cause candidates, evidence references, uncertainty reasons, Git attribution,
   reproduction status, and explicit evidence limits. Never claim live/device
   execution from a local receipt.
6. Add curated examples covering: failed API response, timeout with no stack,
   JS crash with source map, native crash, stale bundle identity, UI assertion
   mismatch, missing observer evidence, cleanup failure, contradictory events,
   and a stable minimal fixture.

## Tests and commands

Run the focused tests:

```sh
python3 -m unittest discover -s tests -p 'test_workflow_diagnose*.py' -v
```

Run the module with the supplied verb convention (the dispatcher passes
`diagnose` as `argv[0]`, which the module strips):

```sh
python3 -m scripts.workflows diagnose --recording examples/workflows/diagnose-api-failure
python3 -m scripts.workflows diagnose --request examples/workflows/diagnose-source-map.json --format text
python3 -m scripts.workflows diagnose --recording examples/workflows/diagnose-api-failure --bisect --repo .
```

The focused suite must verify schema rejection, no network/subprocess/device
side effects, first semantic divergence ordering, network/stack/source-map
correlation, stale identity handling, Git plan bounds, deterministic minimizer,
credential/path redaction, stable JSON output, and every curated diagnosis.

## Acceptance

- At least 8 of 10 curated defects have the expected root-cause family and no
  curated defect is silently called passed when required evidence is missing.
- First divergence is deterministic and points to the earliest semantic failure,
  not a later screenshot or cleanup symptom.
- API, stack/source-map, and Git evidence are labeled by strength and references;
  the output distinguishes observed facts, likely attribution, and uncertainty.
- All tests pass using Python stdlib only, with network and subprocess calls
  patched to fail in pure-analysis tests.
- Commands and output remain bounded; the workflow never changes a checkout or
  executes a device/external job.

