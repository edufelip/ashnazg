# I80 · Runtime ownership decision

**2026-12-21 · Defer the prototype.** Keep the device backends in service. Neither Google APKSim nor the independent aglose engine has qualified on a pair of maintained app builds here. A missing executable or unsupported host cannot establish a reproducible engine failure. No qualified baseline establishes a speedup and no maintenance owner has been assigned.

The first observations to retain are the oversized multi-ABI Meer development APK, unavailable platform components in an empty x86Sim home, and competition for memory when provisioning workers. All three have existing avenues for investigation. A single-ABI build can be measured against the native installer limit. Read-only runtime staging can restore the missing simulator assets. Admission and queue deadlines affect the third. These observations do not establish the required ranking by lost host-hours across maintained applications.

## Reopening criteria

1. Link verified inputs, receipts and lost host-hours for at least two independent, maintained app/build combinations. Distinguish an engine limitation from missing test data, provider failure and coverage gaps.
2. Reproduce the same unmet requirement on both engines with pinned versions. Test alternatives in existing runtimes, mocks and the device worker pool. Record a named maintainer and credible distribution, licensing and compatibility plans.
3. Evaluate `scripts/runtime_decision.py`. Four explicit true answers allow at most one subsystem, one fixture, one real workload and ten engineer-days outside production routing.
4. Require identical journey assertions, no false passes, no isolation failures and at least 1.25 times the best eligible verified journeys per occupied host-hour. Include provisioning, reset, maintenance and failures. Unknown or nonfinite values cannot qualify. Even a successful prototype needs an independent design review.

Run `python3 -B -m unittest tests.test_runtime_decision` to exercise the boundaries. The threshold is a decision rule and does not describe observed performance.
