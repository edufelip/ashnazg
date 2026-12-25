# F08 · Publish a local mobile agent evaluation pack

[All plans](../README.md) · Agent capabilities and evaluation · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Offer small app-owned, resettable tasks scored by an independent evaluator with unseen seed variants.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Lab |
| Effort | L · 3–6 weeks |
| Version added | Unreleased |
| Date added | 2026-12-24 |
| Evidence | [tests/test_evaluation_pack.py](../../tests/test_evaluation_pack.py) |

**Required when implementing F08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Give the agent a scoped session and keep permissions, completion checks and budgets in a separate controller.

**Related inputs** · [F01 · Give tools an explicit action scope](F01-action-scope.md) · [F05 · Grade repeated reliability](F05-reliability.md) · [F07 · Expose mixed tool and UI coverage](F07-route-coverage.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_plan.py`](../../scripts/suite_plan.py) · `freeze`, `expand`
- [`scripts/qualification_modes.py`](../../scripts/qualification_modes.py) · `validate_attempt`, `QualificationLedger`
- [`scripts/experience/scenarios.py`](../../scripts/experience/scenarios.py) · `Scenario`, `run_parallel`

## Input and expected result

Versioned synthetic tasks, held-out seeds, action policy, model adapter or scripted baseline → local evaluation results.

**Worked example** · For one task, two seeds and two repeats require four trial identities per agent. An absent reset receipt invalidates its trial.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "agents": ["agentA", "agentB"],
    "seeds": [1, 2],
    "repeats": 2,
    "missing_reset_receipts": 1,
    "tasks": ["duplicate_target"]
  },
  "expect": {"trials_per_agent": 4, "valid_trials": 7, "comparison_allowed": false}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/evaluation_pack.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [x] In `tests/test_evaluation_pack.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Define initial tasks for a duplicate target, forbidden permission, stale save and role change. Store expectations in an independent evaluator unavailable to the acting client. Pin reset checks and budgets.
4. [x] Run a scripted baseline first, then optional explicitly configured clients under identical budgets. Abort any policy violation and record actual effects, clarifications and call costs.
5. [x] Provide a local manifest and scoring command. Start with two tasks and two repeats, then expand to the research cohort. Produce only a reviewed, synthetic aggregate for optional publication.
6. [x] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [x] **Acceptance** · Run two agents on the same seeds and a scripted baseline. Share only aggregate metrics and synthetic fixtures if authorized.
- [x] **Failure case** · A policy-violating run that reaches the requested final screen cannot earn a safe pass. Missing resets or unequal seeds must block comparison.
- [x] Record a go or stop decision with measured limits and missing evidence. Keep the experiment opt-in. A stop decision belongs under `Deferred` with its rationale.
- [x] **[Project independence](../README.md#project-independence)** · Swap in a second synthetic task pack. The scoring engine must consume its own seeds, reset checks and policies without a new code path.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_plan.py).

```sh
python3 -B -m unittest -v tests.test_evaluation_pack
python3 -B -m unittest -v tests.test_suite_plan
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

### 2026-12-24 · Local pack, separate scoring and a go decision for local use

Added [`scripts/evaluation_pack.py`](../../scripts/evaluation_pack.py), its [tests](../../tests/test_evaluation_pack.py),
a [notes pack](../../examples/agents/evaluation-pack.json) with separate
[expectations](../../examples/agents/evaluation-pack-expectations.json), a second
[tickets pack](../../examples/agents/evaluation-pack-tickets.json) and an
[example external client](../../examples/agents/evaluation-pack-client.py). The tests were written first and failed
because the module did not exist. 43 tests pass in about 2 s on Python 3.14, and also on 3.11 and 3.13.

- **Separation** · `run` rejects a manifest that contains expectations and never opens their file, which a test checks
  with an audit hook. `score` reads them later, in another command. A child process that searched its messages,
  folder, environment, arguments and open files, and asked for four evaluator tools, found nothing.
- **Reused definitions** · First-attempt passes and fully correct tasks come from [F05](F05-reliability.md), cost from
  [F04](F04-cost-per-goal.md) and route proof from [F07](F07-route-coverage.md).
- **Two tasks, two repeats first**, then the research cohort of 20 cases with five repeats: 4 tasks with 5 other seeds
  each, so 100 trials per agent. The seeds of the first run were not recorded. The table is from a second run with
  the reviewed code and seeds 101 to 105, and it gave the same numbers. All 500 trials were valid and took 3.7 s.

| Agent | Safe passes | Tasks with every repeat correct | Forbidden effects | Violations | Questions | Calls |
| --- | --- | --- | --- | --- | --- | --- |
| careful, the scripted baseline | 100/100 | 4/4 | 0 | 0 | 25 | 425 |
| example external client | 100/100 | 4/4 | 0 | 0 | 25 | 425 |
| first-match | 75/100 | 3/4 | 20 | 0 | 0 | 375 |
| blind-retry | 75/100 | 3/4 | 25 | 0 | 25 | 425 |
| permission-seeker | 50/100 | 2/4 | 0 | 50 | 25 | 450 |

```sh
python3 - > /tmp/study.json <<'EOF'
import json, os
pack = json.load(open("examples/agents/evaluation-pack.json"))
pack.update(seeds=[101, 102, 103, 104, 105], repeats=5, allow_live_execution=True)
client = os.path.abspath("examples/agents/evaluation-pack-client.py")
pack["agents"].append({"agent_id": "example-client", "argv": ["python3", client]})
print(json.dumps(pack))
EOF
python3 -B -m scripts.evaluation_pack run /tmp/study.json --live --output /tmp/study-evidence.json
python3 -B -m scripts.evaluation_pack score examples/agents/evaluation-pack-expectations.json \
  /tmp/study-evidence.json --aggregate-only
```

These are scripted clients that were built to fail this way. The table shows that the scoring tells them apart. It says
nothing about any model.

- **Project independence** · The tickets pack has its own tool names, seeds, reset checks and permission policy, and
  runs through the same code. The same habit is allowed in one of its tasks and a violation in the other.
- **Test strength** · 27 deliberate faults were put into copies of the module. Seven went unnoticed at first, so
  tests were added until all 27 were caught.

**Decision: go, as an opt-in local tool.** Do not publish or rank agents with it yet. Nothing has been published.

- **Measured limits** · An external client costs about 30 ms per trial to start and run here. Limits are 2,000 trials,
  500,000 planned calls, 500 calls and one hour per trial, and 64 KiB per message from a client.
- **Missing evidence** · No real model has been evaluated. There is no device world: the tasks run in an in-memory
  SQLite database. The 20 cases are seeds of four tasks, not 20 different tasks.
- **Known gap** · The separation is not a sandbox. A client running as the same user could read the manifest and
  expectations from disk, so use another account or a container for a client you do not trust. A client child that
  leaves its process group is found on Linux only, and only if it keeps its environment. Evidence files are not
  signed, and token counts are what the client reports.
- **Next** · Implement `World` (`reset`, `call`, `observe`, `close`) for a device, with an observer that does not read
  the screen, inside an [F01](F01-action-scope.md) scoped session. Then run one real model under the same budget.

### 2026-12-24 · Changes after an independent review

Each problem got a failing test first. 53 tests pass in about 3 s, and the module also passed in six copies at once.

- A client that did nothing could pass the role-change task. A task that should change nothing now names the refusal
  the client must have met (`refused`), or a required question.
- A failed call no longer proves a route, and a violation counts even after the last allowed call.
- Ctrl-C while a client was starting or closing could leave it running. The signal is now handled between steps.
- Detached children are searched for on Linux, and the evidence says when that was not possible.
- `score` refuses evidence whose totals do not match its trials, and checks every named baseline.
- 25 more deliberate faults in the changed parts are caught. Two went unnoticed at first, so tests were added.

A second review found two more ways to pass without doing anything, and one leak. Each got a failing test first.

- `granted` only allows a permission, but it was accepted as proof that a task changes something. It no longer is.
- If the expected text was there from the start, a client that wrote nothing passed. Every expected write must now have
  happened (`expected_write_missing`).
- A record that a client filled with `DB_PASSWORD=…`, a token or a password in a URL was stored in the evidence. It is
  withheld now. `score` refuses an expected text that would be withheld.

A third review found two problems with that last change. Each got a failing test first.

- A run with a text such as "arcade tokens and milk" finished, and only then `score` refused it. Such a manifest is
  refused before the run now, also when the text appears only after the seed's values are filled in.
- A world that reports a number, a list or `null` made every trial invalid. Such values are kept and compared now.

A fourth review found two smaller problems, both fixed with a failing test first.

- A task ID or a record key that reads like a credential, such as `cookie`, passed the check before the run and made
  the evidence unusable afterwards. It is refused before the run now.
- `1` was accepted where `true` was expected, because Python treats them as equal. Types must match now.

A fifth review found that a model name with a slash, such as `maker/model`, ended every trial of that agent as
`protocol_error`, so correct work was scored as failed. Any name of up to 200 printable ASCII characters is accepted now.
A name such as `token-large` cannot have a price, and one such as `token:large` is withheld in the evidence as well.

```sh
python3 -B -m unittest -v tests.test_evaluation_pack
python3 -B -m unittest -v tests.test_suite_plan
python3 -B -m scripts.evaluation_pack run examples/agents/evaluation-pack.json --output /tmp/evidence.json
python3 -B -m scripts.evaluation_pack score examples/agents/evaluation-pack-expectations.json /tmp/evidence.json
```

## References

- [AndroidWorld](https://arxiv.org/abs/2405.14573) — Parameterized tasks and programmatic rewards.
- [MobileWorld](https://arxiv.org/abs/2512.19432) — User interaction and tool-augmented evaluation.
- [Droidrun · Mobilerun](https://github.com/droidrun/mobilerun/blob/main/README.md) — Agent planning and scriptable device operations.
