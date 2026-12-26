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

- [x] Exercise unknown and missing commands and every help path. Unknown commands must exit 2 without importing an arbitrary module.
- [x] Map fixed command names to seven handlers. Preserve handler exit codes and keep command arguments opaque to the Rust wrapper.
- [x] Add `workflow` alongside `test` and `run`. Use an explicit embedded source list, private directory and isolated Python.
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

## Implementation evidence

The six plans describe the intended implementation and the larger qualification experiments. Use [the command guide](../../workflows.md) for the shipped syntax. The following results separate local checks from platform acceptance.

| Improvement | Implemented and exercised locally | Still requires a controlled run |
| --- | --- | --- |
| 1. Warm guests | Local prewarming and 1,000 worker directory cleanup cycles. The ReDroid wrapper uses the existing Rust pool authority and has simulated acquisition, job failure and release tests. | Time actual guest acquisition and test cross-job leakage over 1,000 guest cycles. |
| 2. Routing | Matched shadow outcomes, controls and backend qualification constrain cost selection. | Show 50% savings with zero false passes on matched real workloads. |
| 3. Diagnosis | Replay curated evidence and rank causes with optional local Git history. | Measure top-cause accuracy against held-out incidents. |
| 4. Edit loop | Simulate edits mid-build and test stale refresh fallback. | Measure verified save-to-screen latency on a running app. |
| 5. Linux iOS | Validate admission, probe receipts, reliability calculations and refusal paths. | Run x86Sim recovery with host reserve and count at least 995 successful attempts per 1,000. |
| 6. Parallel agents | Eight local processes overlapped on distinct ports, then released their resources. The mobile path delegates to the Android suite. | Run eight actual React Native jobs and verify their devices, bundles and cleanup. |
| 7. Onboarding | Generate project configuration and execute a separately reviewed check. | Time fresh projects through the first verified mobile result. |
| 8. Branching | Fork disposable fixture state and replay a planted failure. | Measure reproduction over the supported case set. No device memory snapshots are claimed. |
| 9. Exploration | Exercise bounded goal search, ambiguous actions and policy stops. | Measure defect discovery on an unseen planted set. |
| 10. Agent benchmark | Exercise 50 synthetic tasks with a real model process and a separate deterministic reference. | Repeat across agents and devices before generalizing. |

The local model trial used Qwen2.5-0.5B-Instruct Q4_K_M with llama.cpp b13721, seed 11 for the task world, eight calls and 120 seconds per task. It verified 3 of 50 tasks and made 34 false completion claims. Two policy violations and one crashed run remain in the denominator. The process reported 30,692 input and 1,079 output tokens. Cost and peak memory are unknown. This exercises the scorer on semantic state only. It does not establish mobile agent performance.
