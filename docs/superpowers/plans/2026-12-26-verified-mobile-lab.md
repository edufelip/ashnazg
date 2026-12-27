# Verified mobile lab implementation plan

> **For agentic workers:** Use subagent-driven development. Each track owns its implementation, examples and tests. The integration owner handles shared dispatch and CI.

**Goal:** Check whether an agent actually completed a mobile task and provide repeatable ways to debug failure.

**Architecture:** Keep the default MCP contract stable. Enable an independent goal checker only with a host-supplied contract. Extend the existing isolated CLI bundle with Python standard-library handlers. Require explicit opt-in for live operations. Separate local fixture outcomes from device results.

**Tech Stack:** Rust, rmcp, Python 3.10+, Android instrumentation, optional user-provided worker and device adapters.

---

## Tracks

For each track write a failing control, exercise a valid path and apply the same check to deliberately damaged input. Reject missing evidence. Keep each new CLI module in scripts/workflows with its unittest counterpart in tests/test_workflow_NAME.py and a standalone guide in docs/workflow-NAME.md.

- [x] 11. In src/goal.rs, src/mcp.rs and src/main.rs bind a trusted contract at launch. Require a fresh UI snapshot, a reopened durable observer and a complete effect ledger with no unrelated mutation. Test 500 corruptions plus transport and configuration failures.
- [x] 12. In devicepack.py build a 100-task catalog and separate the acting adapter from reset and verification evidence. Measure time, failures, cost and identity. Exercise a disposable CI fixture and keep other hardware gates explicit.
- [x] 13. In backend.py capture sanitized traffic on loopback and replay against disposable state. Test clock resets, wrong requests, reordered effects, failures and concurrent runs.
- [x] 14. In controls.py rank replacement selectors from observations. Check benign drift, ambiguous ties, destructive targets and stale evidence.
- [x] 15. In regression.py bound and repeat builds on isolated commits. Use a temporary test repository with deterministic regressions, broken revisions and flaky outcomes.
- [x] 16. In controls.py connect UI identifiers to indexed source, navigation, handlers and history. Exercise repeated identifiers and stale artifacts.
- [x] 17. In console.py join redacted telemetry with a live view. Expire control epochs on handoff and reject old queued commands. Verify exclusive ownership and return.
- [x] 18. In hybrid.py fence native and app-owned web operations to the session and approved contexts. Exercise redirects and Back. Reject a changed identity or origin.
- [x] 19. In visual.py analyze frame timing, image content and geometry. Contrast positive controls with known-good journeys and incomplete evidence.
- [x] 20. In grid.py schedule compatible resources and isolate job state. Verify cache identities, bounded recovery and concurrent local workers. Require an owned host before claiming remote capacity.

## Integration and delivery

- [x] Register commands in scripts/workflows/__main__.py, embed explicit dependencies in src/workflow.rs and exercise rust-tests/workflow_bundle.rs outside the checkout.
- [x] Run Python discovery, cargo fmt --check, cargo clippy --locked --all-targets -- -D warnings, cargo test --locked, cargo build --release --locked and git diff --check.
- [ ] Open one PR against main. Review the combined changes and failed checks, group fixes by round and recheck the latest commit.

Do not treat synthetic rates as platform targets. Record which adapter, reset state, device, workload and observation channel each claim covers. Hardware acceptance remains separate for the Android/iOS matrix, multi-host concurrency and real-world selector, source, visual and reliability targets.
