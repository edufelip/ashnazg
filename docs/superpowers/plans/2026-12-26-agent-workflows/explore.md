# Deterministic Checkpoint, Branch, Exploration and Replay Workflows

> **For agentic workers:** this plan is scoped to the local workflow adapter. It
> uses the existing disposable experience fixtures and does not authorize a
> device, network, hosted job, credential, or source-control operation.

**Goal:** Give a developer four small, composable operations for time-traveling
through a verified mock checkpoint, creating independent branches, exploring a
fixture toward a goal under a hard action budget, and replaying/minimizing a
reproducible failure. Every operation emits a bounded schema-1 JSON receipt and
is runnable with Python's standard library.

**Architecture:** `scripts/workflows/explore.py` is a thin workflow facade over
the already reviewed `scripts.experience.checkpoints`, `scripts.frontier`,
`scripts.experience.exploration_fixture`, `scripts.experience.replay`, and
`scripts.experience.minimize` modules. Checkpoints and forks copy only verified
disposable state. Exploration uses the fixture's explicit allow-list and the
existing frontier planner; a live adapter is accepted only when it carries the
explicit `live_backend=True`, `offline_only=False`, and zero-network-safe
metadata required by the frontier contract. Replay is offline-only and invokes
the same deterministic predicate twice before accepting a minimized failure.

## Scope and file map

This slice owns only the following paths:

- Create `scripts/workflows/explore.py` with `main(argv) -> int`, the four
  subcommands, strict validation, JSON output, and safety boundaries.
- Create `tests/test_workflow_explore.py` with contract, CLI, deterministic
  example, isolation, budget, goal, replay, minimization and false-positive
  tests.
- Create `examples/workflows/explore-seed/` and
  `examples/workflows/explore-fixture.json` as small, synthetic, runnable
  examples. No example may contain a credential, absolute path, device ID, or
  network URL.
- This plan is the only documentation file owned by this slice. Package
  dispatch wiring, if needed, remains with the workflow integration owner.

The existing `scripts/experience` implementation remains the source of truth;
do not copy its private state logic or weaken its checks. No operation may
write outside an explicitly supplied output path. `checkpoint` and `fork`
never invoke an adapter. `explore` defaults to the offline fixture and rejects
live-looking inputs unless a future caller supplies an explicit, bounded live
adapter. `replay` never contacts a URL or opens a device.

## Public command contract

The workflow package dispatcher calls `explore.main([verb, ...args])`. Direct
module use is equivalent to `python3 -m scripts.workflows.explore ...`.

```text
python3 -m scripts.workflows checkpoint STATE --output CHECKPOINT_DIR
python3 -m scripts.workflows fork CHECKPOINT_DIR --output BRANCH_DIR \
  --name branch-a --seed 7 [--parent-sha256 HEX] [--parent-generation N]
python3 -m scripts.workflows explore FIXTURE --goal SCREEN_OR_TEST_ID \
  --budget 8 [--output REPORT.json] [--seed 7]
python3 -m scripts.workflows replay FAILURE.json [--max-runs 64] \
  [--output MINIMIZED.json]
```

The checkpoint input is either a directory containing `checkpoint.json` plus
the listed files, or a synthetic state JSON object. For a JSON object, the
command creates `checkpoint.json`, `data.json`, and `screen.json` in the new
directory with a generated manifest. Existing checkpoint manifests are
verified byte-for-byte by `branch_from_seed`; `fork` is therefore always
independent and never hard-links or symlinks state.

`explore` accepts the existing schema-1 exploration fixture (`start`,
`screens`, `allowed`, `changed_screens`, `allow_back`, optional `hints`). The
goal is a declared screen or a declared test ID. The report contains the path,
steps, graph, frontier, budget, and `goal` status. A goal that is not reached
is `inconclusive`, never a pass. Budget is capped at the existing frontier
maximum (256), and every attempted action consumes one move, including a
failed or lost response.

`replay` accepts a schema-1 failure case with `environment: "disposable-mock"`,
an integer seed, a flow, and a failure contract. It validates the failure
twice, invokes the existing bounded minimizer, and returns the minimized case
plus `reproductions`, `runs`, `failure`, and `false_positive: false`. A wrong
seed, wrong final assertion, changed category/screen, nondeterministic
predicate, credential-like value, or live environment fails closed.

## Implementation tasks and tests

### 1. Freeze the command and receipt boundary

- Add an argparse parser with exactly `checkpoint`, `fork`, `explore`, and
  `replay`; reject unknown verbs, missing paths, booleans where integers are
  required, negative budgets, and outputs that are symlinks or directories
  when a file is expected.
- Return `0` for a completed operation, `1` for a valid but inconclusive
  exploration/goal or non-reproducing replay, and `2` for invalid input or a
  safety violation. JSON is stdout; diagnostics go to stderr.
- Add tests for `main(["unknown"]) == 2`, strict budget/seed validation, stable
  schema-1 output, and no output file on a failed operation.

### 2. Implement verified checkpoint creation and independent forks

- Normalize the JSON-state shortcut to safe relative names and write with the
  existing `suite_io.persist` discipline. Reject symlinked inputs, credential
  names/content, absolute/traversal paths, oversized state, and destination
  collisions before publishing.
- Delegate branch copying and parent identity checks to
  `branch_from_seed`. Test two branches from one seed concurrently in the
  same process: both retain the starting assertion, writes to one do not alter
  the other or the seed, wrong parent digest/generation publishes nothing, and
  live-session markers are refused.
- The acceptance fixture must be reproducible from a clean checkout with one
  command and must show a common `state_sha256` but different `branch_sha256`
  values.

### 3. Implement goal-directed autonomous exploration

- Load only an offline `ExplorationFixture`, construct its validated policy,
  and call the existing bounded frontier planner. Order actions deterministically
  from policy hints, changed-screen priority and semantic test ID; never infer
  hidden routes or tap controls outside `allowed`.
- Stop at a reached goal, exhausted frontier, or budget boundary. Include
  `goal`, `goal_reached`, `goal_kind`, `moves`, and `stop_reason` in the report.
  A missing goal is an input error; an unreachable goal is a valid
  `inconclusive` result with the unexplored frontier.
- Test a six-state fixture, a cycle, a same-screen semantic state, an
  unreachable goal, and a budget of zero. Assert that repeated runs with the
  same seed are byte-for-byte stable and that no network/device call occurs.

### 4. Implement reproducible replay and minimization

- Build the failure predicate from the original failure contract using
  `predicate_for_failure`, run `_stable_failure` semantics twice, and delegate
  reduction to `minimize_case` with a caller-supplied cap (2–256 runs).
- Preserve the original seed, final failure identity, category, and optional
  screen. Emit the shortest accepted flow and a relative artifact path only;
  do not edit the input case. Test a planted failure with irrelevant steps,
  an altered seed, a wrong assertion, a nondeterministic predicate, and a
  credential-shaped field.
- Include an explicit `false_positive` field. It is `false` only after two
  identical predicate results; inconclusive or rejected candidates must never
  be reported as a reproduced failure.

### 5. Acceptance and evidence gates

Run:

```bash
GIT_TERMINAL_PROMPT=0 python3 -B -m unittest tests.test_workflow_explore -v
python3 -m scripts.workflows checkpoint examples/workflows/explore-seed/state.json \
  --output /tmp/ashnazg-explore-checkpoint
python3 -m scripts.workflows fork /tmp/ashnazg-explore-checkpoint \
  --output /tmp/ashnazg-explore-branch --name demo --seed 7
python3 -m scripts.workflows explore examples/workflows/explore-fixture.json \
  --goal Results --budget 8
python3 -m scripts.workflows replay tests/fixtures/experience/failing-case.json \
  --max-runs 32
```

The focused suite must establish:

- at least 95% of deterministic planted fixture failures reproduce twice from
  a clean state (the suite uses a fixed corpus and reports the numerator and
  denominator; no nondeterministic trial is counted as a pass);
- at least 80% of planted defects are found by budgeted goal exploration,
  while recording false positives separately. A defect is “caught” only when
  the returned path reaches its declared failing screen/control and the
  replay predicate reproduces the same failure identity twice;
- zero false-positive success reports for malformed, unreachable,
  wrong-seed, wrong-assertion, credential, live-backend, or nondeterministic
  cases;
- zero external/device calls, zero writes outside caller outputs, and no
  residue from temporary examples.

The receipt must distinguish `passed`, `inconclusive`, `invalid`, and
`blocked`; missing observations are never converted into a green result. These
are local synthetic workflow results, not Android, iOS, hosted-CI, or release
qualification.

## Handoff checklist

- `python3 -B -m unittest tests.test_workflow_explore -v` passes.
- Every example command above runs from the repository root and prints valid
  JSON.
- `git diff --check` is clean for owned files.
- Report exact reproducibility/catch-rate counts and any inconclusive cases to
  the parent agent. Do not commit, push, dispatch, start a device, or perform
  external work in this slice.
