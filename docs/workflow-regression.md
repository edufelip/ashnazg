# Regression search workflow

`python3 -B -m scripts.workflows regression` performs a bounded, review-gated
search for the first failing revision. It is a local diagnostic: it does not
start a device, submit a remote job, or mutate the repository supplied in the
request.

Start from the reviewable example and replace its placeholder revision IDs,
build command, check command, and repository path:

```sh
python3 -B -m scripts.workflows regression examples/workflows/regression.json
```

The default invocation never starts a command. The example is intentionally
unreviewed and reports `review_required`; set `reviewed` to `true` to inspect
the generated plan, then opt in to execution explicitly:

```sh
python3 -B -m scripts.workflows regression request.json --execute \
  --output artifacts/regression.json
```

The request has schema 1. `revisions` is an oldest-to-newest ordered list;
`good` and `bad` identify the verified endpoints. For local Git searches,
provide the complete first-parent chain. The runner pins refs to commit IDs
and leaves a gap unresolved if any first-parent transition is missing. A request may also provide
`range: {"revisions": [...], "good": ..., "bad": ...}`. `build` and `check`
contain an argv array and an operation timeout. `check` is repeated twice by
default; set `repetitions` from 1 through 5. `max_builds` is from 2 through 9,
so the workflow always stays below ten build attempts. A build failure,
timeout, provenance mismatch, or mixed check result is inconclusive and can
never be selected as the first bad revision. The search records a remaining
interval and probes immediate neighbors when a midpoint is inconclusive.

Declare a fixed fixture digest when the check depends on a fixture:

```json
"fixture": {"path": "fixtures/example/state.json", "sha256": "<64 hex chars>"}
```

The local adapter verifies every revision as a commit in the trusted local
repository, checks the ordered ancestry, and clones each tested revision into
the caller's `TMPDIR`. It runs only reviewed argv arrays, with
`GIT_TERMINAL_PROMPT=0`, a minimal environment, bounded/redacted output, and a
new process group that is torn down after each operation. The source checkout
is never checked out, reset, or written. Shell executables and credential-like
request values are rejected.

The JSON receipt includes `last_good`, `first_bad`, `unresolved_interval`,
`builds_used`, repeated check evidence, cleanup status, the predicate, and the
monotonicity assumption. `first_bad` is populated only when the endpoints and
all selected evidence are conclusive, the supplied range has no declared gap,
and no non-monotonic result was observed. A result with `status: inconclusive`
is a diagnostic boundary, not proof that an untested commit is safe or bad.

The algorithm can be exercised without any checkout or subprocess through the
offline `RecordingRegressionAdapter` in the focused tests:

```sh
python3 -B -m unittest -v tests.test_workflow_regression
```
