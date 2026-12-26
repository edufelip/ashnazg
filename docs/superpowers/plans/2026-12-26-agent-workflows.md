# Mobile agent workflows implementation plan

> **For agentic workers:** Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task by task. Steps use checkbox syntax for tracking.

**Goal:** Give agents a reproducible path from a checkout to verified mobile work, including diagnosis and replay.

**Architecture:** Extend the existing Rust CLI with an isolated Python entry point. Share implementations with the source checkout and retain existing runtime admission and evidence boundaries.

**Tech Stack:** Rust, clap, Python 3.10+ standard library, Android, ReDroid, x86Sim and optional local model processes.

---

## Work breakdown

Each link specifies the files, algorithms, tests and operational acceptance criteria. Targets are prospective. A fixture test cannot qualify a mobile backend.

1. [Onboard a project and retest edits (#7, #4)](2026-12-26-agent-workflows/developer.md). Start from a clean project, review generated configuration before execution, run one check, edit a JS file, then invalidate Fast Refresh. Time discovery to first verified result and edit to current result separately.
2. [Establish the agent baseline (#10)](2026-12-26-agent-workflows/benchmark.md). Freeze tasks and expectations before comparing agents. Retain failures in the denominator and separate the decision maker from the scorer.
3. [Provision environments and schedule workers (#1, #6)](2026-12-26-agent-workflows/fleet.md). Test one worker before concurrent ones. Check separation of state, progress and cleanup on success, failure and interruption before increasing density.
4. [Select an eligible runtime and recover iOS workers (#2, #5)](2026-12-26-agent-workflows/routing.md). Compare matched workloads and hosts. Respect iOS admission gates independently of performance and retain failed attempts.
5. [Find the first failing action (#3)](2026-12-26-agent-workflows/diagnose.md). Reconcile failing observations with control data and local source evidence. Test known causes and missing evidence separately.
6. [Branch state, explore and replay (#8, #9)](2026-12-26-agent-workflows/explore.md). Compare each branch to a clean replay. Exercise ambiguous and irreversible operations before enabling broader exploration.

## Integration task

**Files:** Create `scripts/workflows/__main__.py`, `src/workflow.rs`, `tests/test_workflow_cli.py` and `docs/workflows.md`. Extend `src/main.rs` and share isolated bundle plumbing in `src/suite.rs`.

- [ ] Exercise unknown and missing commands and every help path. Unknown commands must exit 2 without importing an arbitrary module.
- [ ] Map fixed command names to six modules. Preserve handler exit codes and keep command arguments opaque to the Rust wrapper.
- [ ] Add `workflow` alongside `test` and `run`. Use an explicit embedded source list, private directory and isolated Python.
- [ ] In a clean directory with a fake `scripts` package, run the production bootstrap for each verb. Check for unexpected imports and missing dependencies.
- [ ] Run a non-help fixture from the release binary outside the checkout and compare its verdict with the source command. Document hardware and model evidence separately.

```sh
python3 -B -m unittest discover -s tests -p 'test_workflow*.py'
python3 -B -m unittest discover -s tests
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo test --locked
cargo build --release --locked
git diff --check
```

Expect zero exits. Record missing prerequisites and the exact validation boundary. Use one branch and PR against main, review the combined diff independently, resolve actionable issues and rerun checks. Leave merging to the owner.

## Acceptance and rollback

Measure verified work per occupied host-hour including setup, retries and teardown. Count only the intended outcome, no forbidden effects and verified cleanup. A model-only trial on synthetic state is a separate metric. Preserve app, workload, backend, machine, parallelism, sample size and failure counts. Never convert missing observations to zero.

To roll back, return to individual commands. Preserve incomplete receipts. Remove a worker through the owning backend after verifying its identity. No schema migration or automatic backend promotion is required.
