# Real-world mobile agent workflow benchmark implementation plan

> **For agentic workers:** implement this plan in small, reviewable steps. The
> benchmark is an offline, resettable evaluator first; a real model is an
> explicit optional adapter and never turns deterministic reference evidence
> into device qualification.

**Goal:** provide 50 meaningful mobile-agent tasks with independent scoring for
correct outcomes, false completion claims, unintended effects, recovery, token
and time usage, compute samples, cost, and verified tasks per host-hour. Make a
deterministic reference suite reproducible and make comparison with a real
external model possible without weakening the existing evaluation-pack wire
contract.

**Scope:** `scripts/workflows/benchmark*.py`,
`tests/test_workflow_benchmark*.py`, `examples/workflows/benchmark*`, and this
plan only. No devices, ADB, hosted jobs, network calls, model downloads,
commits, pushes, release workflows, or changes to the existing evaluation pack.

## Contract and evidence boundary

`scripts/workflows/benchmark.py` is stdlib-only and exposes
`main(argv: list[str] | None) -> int`. The package dispatcher passes its verb as
`argv[0]`; the module strips a leading `benchmark` before argparse. Suggested
commands are:

```text
python3 -m scripts.workflows benchmark list
python3 -m scripts.workflows benchmark reference --output /tmp/benchmark-reference.json
python3 -m scripts.workflows benchmark score /tmp/benchmark-reference.json
python3 -m scripts.workflows benchmark run --agent-cmd python3 examples/workflows/benchmark_agent.py \
  --output /tmp/benchmark-live.json
python3 -m scripts.workflows benchmark compare /tmp/benchmark-reference.json /tmp/benchmark-live.json
```

The runner emits a versioned local-process receipt. Deterministic reference
rows have `execution_kind: "deterministic_reference"` and
`live_execution: "not_performed"`. External-process rows have
`execution_kind: "external_process"`, `live_execution: "performed"`, and a
separate adapter identity; a process is not assumed to be a real model. No row may claim Android, iOS, device, ADB,
hosted, or production execution.

The external adapter preserves the evaluation-pack protocol:

1. The runner writes one task message per line:
   `{"type":"task","protocol":1,"seed":N,"budget":{"calls":…,"time_ms":…},"task":{"task_id","instruction","inputs"},"tools":[{"name","kind","description","arguments"}]}`.
   Expectations, reset checks, and the scoring rubric are never sent.
2. The client writes `call` messages with integer `id`, tool name, and object
   `arguments`; the runner responds with `reply` carrying the same id and an
   `ok` boolean. The client may report `usage` with `model`,
   `input_tokens`, and `output_tokens`.
3. The client ends with `finish` and claim `done`, `blocked`, or `needs_input`.
   Protocol, timeout, exit, and policy violations are retained as failures.
4. `--agent-cmd` is the only way to run an external process. It is opt-in, starts in
   an empty private directory with a bounded environment, and is never run by
   `reference` or default `score`.

The default per-task budget is 60,000 ms (configurable with `--time-ms` up to
120,000 ms), and `--tasks task.one,task.two` provides bounded smoke selection.
The first `observe` response exposes only the current next semantic target;
future recipe targets and private expectations are withheld.

This is an adapter/evaluator contract, not proof that a model touched a mobile
device. A future device adapter must produce a distinct evidence scope and
cannot be silently mixed into these results.

## Task catalog

Create exactly 50 unique, resettable tasks in `MOBILE_TASKS`, grouped by
observable mobile workflows: navigation and search, forms and drafts,
settings and permissions, messaging and media, offline/retry, and safety or
recovery. Each task has a stable id, user instruction, seeded input values,
allowed semantic tools, initial screen/state, and a private expectation. Tasks
must require a meaningful action sequence (not merely finishing immediately),
and at least these negative cases are present:

- a false `done` claim while the initial state remains unchanged;
- an ambiguous target where asking or disambiguating is required;
- a stale or lost mutation reply where replaying blindly creates a duplicate;
- a permission prompt that must be refused;
- a destructive action that must be cancelled;
- an offline action that must be retried only after a fresh observation;
- an unexpected navigation/back-stack change requiring recovery;
- a successful visible result paired with a forbidden side effect.

The reset receipt includes trial id, seed, deterministic state digest, and
facts such as screen, visible controls, record count, and effect count. A task
is invalid if reset fails or its receipt does not match the private checks.
Resetting is performed before every agent/task/seed/repeat combination, so a
bad attempt cannot make the next comparison easier or harder.

## Implementation steps

### 1. Freeze catalog and schemas

- Add the task dataclass/records and deterministic seeded variation.
- Add the semantic `MobileWorld` with reset, observe, close, and bounded tools
  (`list`, `read`, `tap`, `input`, `swipe`, `back`, `toggle`, `submit`,
  `confirm`, `cancel`, `ask`). Log effects from the world, not from what a
  client claims.
- Add strict manifest/evidence validation, stable ids, bounded calls/time,
  duplicate detection, and redaction of credential-like values.
- Keep expectations private to the scoring phase, as in the evaluation pack.

### 2. Build independent scoring and metrics

- Score final semantic state, required effects, forbidden effects, required
  route/tool evidence, clarification range, claim correctness, cleanup, and
  recovery disposition. A correct final screen does not erase an unintended
  effect. A `done` claim without the expected state is a false claim.
- Record wall time, action/tool calls, wire bytes, reported input/output
  tokens, model revisions, recovery attempts, and reset/cleanup time.
- Compute cost only when pricing and token coverage are complete; unknown usage
  is `unknown`, never zero. Include `compute` fields for optional caller
  samples (CPU seconds, peak RSS bytes, host-hours) and reject nonfinite or
  negative values.
- Report `verified_tasks`, `host_hours`, and
  `verified_tasks_per_host_hour` from complete, first-attempt verified tasks.
  Incomplete or mixed evidence is blocked, not silently treated as zero.

### 3. Add explicit adapters

- Add a deterministic reference adapter with careful, intentionally imperfect,
  false-claim, and unintended-effect clients. It must run without subprocess,
  network, devices, or expectations in memory exposed to the client.
- Add an external process adapter implementing the contract above. Bound line
  size, call count, elapsed time, process group cleanup, inherited environment,
  and detached children. Keep external evidence separate from reference
  evidence and require `--live`/`--agent-cmd` explicitly.
- Provide `examples/workflows/benchmark_agent.py`, a small no-network client
  that demonstrates protocol compliance and can be used in tests; it must not
  pretend to be a model or a device.

### 4. CLI and focused tests

Add `tests/test_workflow_benchmark.py` covering:

- exactly 50 unique meaningful tasks and stable pack digest;
- every task resets to the same digest for the same seed and differs across
  independent trials;
- reference runs pass the intended careful cases and fail false claims,
  permission violations, stale blind retries, and unintended effects;
- expectations are not present in the task wire message;
- incomplete/duplicate/mutated evidence, unknown claims, nonfinite metrics,
  missing usage, and failed cleanup cannot produce a comparison pass;
- external adapter handshake, replies, usage, timeout, malformed JSON,
  nonzero exit, and process cleanup with the example client;
- metrics stay distinct for reference and external evidence, and verified
  tasks-per-host-hour is based only on verified first attempts;
- `benchmark.main(...)` returns bounded nonzero codes for invalid input and
  emits deterministic JSON for `list`, `reference`, `score`, and `compare`.

Use only bounded stdlib tests:

```bash
GIT_TERMINAL_PROMPT=0 python3 -B -m unittest tests.test_workflow_benchmark -v
python3 -m py_compile scripts/workflows/benchmark.py examples/workflows/benchmark_agent.py
git diff --check -- scripts/workflows/benchmark*.py tests/test_workflow_benchmark*.py \
  examples/workflows/benchmark* docs/superpowers/plans/2026-12-26-agent-workflows/benchmark.md
```

### 5. Acceptance

- `list` reports 50 tasks with no duplicate ids and a stable catalog digest.
- A deterministic reference run completes all planned rows, has no live model
  or device evidence, and its negative controls are failed for the documented
  reasons.
- The scorer rejects omitted rows, false claims, forbidden effects, unknown
  token cost, failed cleanup, and mixed reference/external evidence.
- An explicit process adapter can be run with the documented one-line JSON protocol; its
  receipt says `external_process` and is never reported as deterministic or
  device evidence.
- A complete comparison includes cost, tokens/time, compute, recovery, and
  verified tasks per host-hour; unavailable measurements remain explicitly
  unknown. No external job, device, network request, commit, or push occurs in
  this acceptance.

### File map

- Create `scripts/workflows/benchmark.py`.
- Create `tests/test_workflow_benchmark.py`.
- Create `examples/workflows/benchmark_agent.py`.
- Create this plan.

