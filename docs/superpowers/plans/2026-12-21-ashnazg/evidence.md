# Evidence, comparisons and CI implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prove that every scheduled case actually ran with its required assertions, then compare performance only among eligible runs.

**Architecture:** Freeze intent independently of worker reports, keep a durable assignment log, and join both against terminal receipts. Separate integrity, correctness, comparability and promotion decisions. Keep the existing Android and iOS verifiers intact.

**Tech Stack:** Python 3.10+ standard library, JSON, JUnit XML, Linux cgroup v2, macOS footprint measurements and GitHub Actions.

---

[Program](../2026-12-21-ashnazg.md) · [Scheduling](scheduler.md) · [Android](android.md) · [iOS](ios.md)

## Files and boundaries

| New paths | Responsibility |
|---|---|
| `scripts/suite_evidence.py`, `tests/test_suite_evidence.py` | Immutable identities, completeness, first-attempt verdict and exit codes. |
| `scripts/compare_journeys.py`, `tests/test_compare_journeys.py` | Compare independent matched arms, explain disagreements, suspend unsafe routing. |
| `scripts/fleet_benchmark.py`, `tests/test_fleet_benchmark.py` | Latencies, resource accounting and workload summaries. |
| `scripts/suite_junit.py`, `tests/test_suite_junit.py` | Safe XML and artifact allowlist. |
| `scripts/suite_impact.py`, `tests/test_suite_impact.py` | Optional selective verification and audit. |
| `docs/suite-evidence.md`, `examples/suite-evidence/` | Schema, synthetic controls, interpretation and redaction. |
| `.github/workflows/suite-advisory.yml` | Future advisory pilot limited to trusted fixtures on isolated workers. No provider installs or private app uploads on public workflows. |

Each new Python module must pass its targeted discovery filter before `make harness-unit`. For a new filter first check the output names a test. Discovery with zero tests does not count. Run all examples from the repo root.

<a id="i57"></a>
<a id="i59"></a>
## Task E1 · Reject false passes

- [ ] Create a synthetic fixture with two case assignments. An assignment binds `run_id`, `manifest_sha256`, `case_id`, zero-based `replica`, one-based `attempt`, `worker_id`, `session_id`, `generation`, `backend` and `mode`. Freeze required assertion IDs before dispatch. Record assignment and digest before invoking any input. A canceled case with no assignment is still present in the manifest.
- [ ] Start with this offline acceptance test in `tests/test_suite_evidence.py`. Run `python3 -B -m unittest discover -s tests -p 'test_suite_evidence.py' -v`. Confirm missing module.

```python
import unittest
from scripts.suite_evidence import classify, belongs

class EvidenceTests(unittest.TestCase):
    def test_late_and_misrouted_results_cannot_match(self):
        assigned = dict(run_id="r1", manifest_sha256="a" * 64, case_id="home",
                        replica=0, attempt=1, worker_id="w1", session_id="s1",
                        generation=11, backend="redroid", mode="pool")
        row = dict(assigned, status="passed")
        self.assertTrue(belongs(assigned, row))
        for update in (dict(generation=10), dict(run_id="r2"), dict(mode="fresh"),
                       dict(worker_id="w2"), dict(manifest_sha256="b" * 64),
                       dict(attempt=True), dict(case_id=None)):
            self.assertFalse(belongs(assigned, dict(row, **update)))
        self.assertFalse(belongs(assigned, {}))

    def test_all_assertions_exactly_once_on_first_attempt(self):
        plan = {("home", 0): ("login", "feed")}
        ok = dict(case_id="home", replica=0, attempt=1, status="passed",
                  assertions=[dict(id=x, status="passed") for x in ("login", "feed")])
        self.assertEqual(classify(plan, [ok]), "passed")
        for rows in ([], [ok, ok], [dict(ok, assertions=ok["assertions"][:1])],
                     [dict(ok, assertions=ok["assertions"] * 2)],
                     [dict(ok, attempt=2)], [dict(ok, replica=False)]):
            self.assertEqual(classify(plan, rows), "incomplete")
        failed = dict(ok, status="failed")
        self.assertEqual(classify(plan, [failed, dict(ok, attempt=2)]), "failed")
        self.assertEqual(classify(plan, [dict(ok, status="unsupported")]), "unsupported")
```

- [ ] Add the following pure reduction in `scripts/suite_evidence.py`. Its input is one checked run and backend after assignment validation. Preserve each original record. A failed or blocked case can include the prefix of assertions that actually ran. It can never qualify.

```python
from collections import Counter

STATES = ("infrastructure_error", "canceled", "blocked", "unsupported",
          "inconclusive", "failed", "passed")

def belongs(assignment, row):
    fields = ("run_id", "manifest_sha256", "case_id", "replica", "attempt",
              "worker_id", "session_id", "generation", "backend", "mode")
    return all(k in assignment and k in row and type(row[k]) is type(assignment[k])
               and row[k] == assignment[k] for k in fields)

def classify(plan, rows):
    first, seen = {}, set()
    if not plan or any(not ids or len(set(ids)) != len(ids) for ids in plan.values()):
        return "incomplete"
    for row in rows:
        key = (row["case_id"], row["replica"])
        attempt = row["attempt"]
        if (type(key[1]) is not int or key not in plan or type(attempt) is not int
                or attempt < 1 or (key, attempt) in seen or row["status"] not in STATES):
            return "incomplete"
        seen.add((key, attempt))
        assertions = row["assertions"]
        got = Counter(a["id"] for a in assertions)
        if not got <= Counter(plan[key]):
            return "incomplete"
        if row["status"] == "passed" and (
                got != Counter(plan[key]) or any(a["status"] != "passed" for a in assertions)):
            return "incomplete"
        if attempt == 1:
            first[key] = row["status"]
    if first.keys() != plan.keys():
        return "incomplete"
    if any(n > 1 and (k, n - 1) not in seen for k, n in seen):
        return "incomplete"
    return next(state for state in STATES if state in first.values())
```

- [ ] Re-run the filter. Require green. Add the second fixture case and tests for out-of-order receipts, unknown assertions, an extra replica, unknown status, missing teardown, a stale lease and a swapped APK hash. Parse strictly before calling `classify`. Reject duplicate JSON keys, wrong types, negative indexes, unbounded inputs, nonfinite values and mismatched identities. Malformed input must produce `incomplete` with a reason and no stack trace containing app data.
- [ ] Join to [I17](scheduler.md#i17) and the authoritative assignment log. An unassigned cancellation receives a coordinator-owned tombstone and reason, never fabricated worker metadata. Compare asserted IDs with the original manifest even if the backend returned fewer capabilities. Require a verified cleanup receipt for every assigned lease. Report failed cleanup independently and deny eligibility even when all UI assertions passed.
- [ ] Separate first attempt, diagnostic reruns and current status. Reruns require an explicit new attempt on clean state. Never replay an ambiguous mutation. Return exit 0 only for a complete first-pass success with verified cleanup, 1 for a complete product failure and 2 for a blocked, unsupported, inconclusive, invalid or incomplete run. Keep mixed failures visible per case. Preserve historical verifier exit codes. Commit boundary — `feat(evidence): require every first-attempt assertion and cleanup receipt`.

<a id="i58"></a>
## Task E2 · Compare real behavior across runtimes

- [ ] Define two independent runs, linked via `comparison_id`. Pin the workload digest, app/test identities, bundle, mock responses, seeds, initial state, locale, profile, orientation, expected predicates and timeout policy. Keep OS, runtime versions, graphics, host architecture and renderer explicit. For a required ABI variation, record both APK digests, shared source and build recipe. Label it a variant pair, ineligible for a same-binary claim.
- [ ] Add `tests/test_compare_journeys.py`. Run `python3 -B -m unittest discover -s tests -p 'test_compare_journeys.py' -v`. Confirm the comparator is missing.

```python
import unittest
from scripts.compare_journeys import decide

class ComparisonTests(unittest.TestCase):
    def test_reference_disagreement(self):
        self.assertEqual(decide("passed", "failed", True), "suspend")
        self.assertEqual(decide("passed", "passed", False), "unmatched")
        self.assertEqual(decide("unsupported", "passed", True), "reference_only")
        self.assertEqual(decide("passed", "passed", True), "candidate")
```

- [ ] Implement the paired policy in `scripts/compare_journeys.py`. Feed it the joined status for each required assertion as well as the whole case. Check matching against a predeclared comparison policy, never retroactively filter failed arms.

```python
def decide(fast, reference, matched):
    if not matched:
        return "unmatched"
    if fast == "passed" and reference == "failed":
        return "suspend"
    if reference != "passed":
        return "investigate"
    return "candidate" if fast == "passed" else "reference_only"
```

- [ ] Re-run the filter. Add known divergences for wrong destinations, app-vs-OS link handling and a simulated permission dialog. Compare the first differing predicate and its evidence. A shared failure is unresolved. Unknown reference results convey no endorsement. Unmatched inputs or unavailable assertions prevent promotion.
- [ ] Record the affected app, flow, host, runtime version and mode in [I40](android.md#i40). Immediately suspend automatic use for a false pass. Keep explicit diagnostics available. Re-enable only after replaying the failure fixture and the entire affected reference set without disagreement. Always retain a reference-only route. Commit boundary — `feat(verify): compare paired journeys and suspend unsafe routes`.

<a id="i60"></a>
<a id="i61"></a>
## Task E3 · Measure the full cost of correct work

- [ ] Read `scripts/agent_session_benchmark.py`, especially `exercise_fixture`, `MemoryWindows` and `probe`, and `scripts/agent_session_report.py`. Preserve those interfaces. The historical API 35 and fixed resource checks must not be relaxed for the new arms. Add `tests/test_fleet_benchmark.py` and verify a missing module with `python3 -B -m unittest discover -s tests -p 'test_fleet_benchmark.py' -v`.

```python
import unittest
from scripts.fleet_benchmark import metrics

class FleetTests(unittest.TestCase):
    def test_shared_cost_and_incomplete_samples(self):
        self.assertEqual(metrics(8, 60, 1000, [1500, 1900]), (480.0, 900))
        self.assertEqual(metrics(8, 60, 1000, [None, 1900]), (480.0, None))
        self.assertEqual(metrics(8, 60, None, [1500, 1900]), (480.0, None))
        with self.assertRaises(ValueError):
            metrics(0, 0, 1000, [])
```

- [ ] Implement the arithmetic in `scripts/fleet_benchmark.py`. Input is a validated count of independent first-pass journeys, a single monotonic elapsed interval in seconds, baseline host usage and time-aligned host samples in bytes. Preserve negative differences for investigation.

```python
from math import isfinite

def metrics(count, seconds, baseline, samples):
    if type(count) is not int or count < 0 or not isfinite(seconds) or seconds <= 0:
        raise ValueError("invalid workload interval")
    delta = None
    if baseline is not None and samples and None not in samples:
        delta = max(samples) - baseline
    return count * 3600 / seconds, delta
```

- [ ] Re-run the filter. Extend with deterministic time series for interrupted startup, overlapping workers sharing one mock server, a disappearing cgroup, counter resets and crossed clock domains. A missing mandatory stream invalidates that metric. Failed or incomplete suites still show time spent and the failure denominator, and cannot win a speed comparison.
- [ ] Record timestamps for request, admission, provisioning, guest ready, install, bundle ready, first useful snapshot, dispatched input, confirmed state, fresh pixels, last assertion, cleanup and restored pool capacity. Record timeouts even when no other sample exists. Time first result and full makespan separately. Include the time to refill a pool for a steady-state comparison. Attribute provisioning and idle costs to the same declared observation interval.
- [ ] Sample the same host at rest for 30 seconds, then every 200 ms through one complete run and cooldown. Record Linux `MemTotal − MemAvailable`, swap, CPU and memory pressure, CPU throttling, per-worker cgroup current/anon/file/peak, and separately scoped shared services, GPU helpers and mock servers. Record macOS pressure and physical footprint separately. Never add nested groups or process PSS to the host total. Subtract the median idle baseline once. A sampled maximum is distinct from the kernel peak. Missing GPU data remains unknown.
- [ ] Run the following matrix only on an allocated host with known reserve and an explicit clean-state policy. Randomize paired order with a logged seed. Keep one host class per report. Begin with a single pilot, then ten independent paired starts per arm for descriptive medians and at least 30 independent suite batches before using p95 targets for a decision. Report sample count, p50, nearest-rank p95, ranges, failures, order and raw run IDs. Never pool cold, retained, Quick Boot, warm lease and relaunch measurements.

| Axis | Required cases |
|---|---|
| Runtime | Existing ReDroid and AVD full boot, Quick Boot and read-only copies, individually qualified lightweight adapters. Run macOS microVM and iOS separately on eligible hosts. |
| Workload | Fixture with one tap and matching decoded pixels. Compose and RN including Unicode, then frozen Meer mock login → Search → Home. Keep legacy Detox in-body timing separate. |
| Capacity | One, two, four and eight requested. Stop scaling when the budget refuses. Record queued, requested and observed concurrency. |
| Strategy | Same eight distinct flows split across workers, then the full eight repeated per replica. Compare like with like, account for all 8 or 8 × N results. |
| Denominator | Successful first-pass required journeys per occupied host-hour, first-result latency, aggregate CPU seconds per journey, peak incremental host memory and cleanup time. Include passing and failed attempts in the time window. |

- [ ] Validate archived controls unchanged with `python3 -B -m scripts.agent_session_report docs/evidence/agent-session-comparison-2026-11-19` and `python3 -B docs/evidence/meer-runtime-comparison-2026-11-18/audit.py docs/evidence/meer-runtime-comparison-2026-11-18`. Expect two valid pairs in each mode and 40 journey endpoints across eight boots. Commit boundary — `test(benchmark): measure verified throughput and shared host cost`.

<a id="i62"></a>
<a id="i63"></a>
## Task E4 · Preserve failed runs and expose CI results

- [ ] In `tests/test_suite_junit.py` test the following XML projection with an incomplete slot. Run `python3 -B -m unittest discover -s tests -p 'test_suite_junit.py' -v`. Confirm the missing import.

```python
import unittest
from scripts.suite_junit import project

class ProjectionTests(unittest.TestCase):
    def test_missing_case_is_an_error(self):
        suite = project([("home", "passed"), ("search", "incomplete")])
        self.assertEqual(suite.get("tests"), "2")
        self.assertEqual(suite.get("errors"), "1")
        self.assertEqual(suite.find("testcase/error").get("type"), "incomplete")
```

- [ ] In `scripts/suite_junit.py` generate output from the expected set after the E1 join. Feed one sanitized unique name per case and replica and one row per missing slot. Add a distinct suite error when integrity fails independently of missing slots.

```python
from xml.etree.ElementTree import Element, SubElement

def project(rows):
    cases = list(rows)
    suite = Element("testsuite", name="ashnazg", tests=str(len(cases)))
    for name, status in cases:
        case = SubElement(suite, "testcase", name=name)
        if status != "passed":
            SubElement(case, "failure" if status == "failed" else "error", type=status)
    suite.set("failures", str(len(suite.findall("testcase/failure"))))
    suite.set("errors", str(len(suite.findall("testcase/error"))))
    return suite
```

- [ ] Re-run the filter. Add XML-special characters, forbidden control bytes, omitted shard, empty plan and synthetic secret canaries across stdout, XML, metadata, screenshots and logs. Emit only allowlisted aggregate fields, sanitized IDs and reason codes in CI. Keep raw material private. Export separate diagnostic attempts and never overwrite the initial result.
- [ ] Add these deterministic fault injections in `tests/test_suite_runner.py` with the scheduling owner. Repeat on dedicated synthetic fixtures before enabling parallel CI. No global process-name cleanup, blind deletion or unexpected device acquisition.

| Inject | Expected sequence |
|---|---|
| Occupied listener or expired reservation | Decline before dispatch, external listener remains usable. |
| Worker exits after mutation, before receipt | Mark uncertain, drain owned resources, no second mutation. |
| Old generation emits late success | Reject the stale record and keep the current generation intact. |
| Reset fails or helper survives | Record failed cleanup, quarantine, exclude from admission and promotion. |
| Coordinator stops mid-shard | Close known attempts from durable log, expose exact missing IDs and preserve unrelated sibling work. |
| Stale owner PID reused by another process | Verify identity mismatch, refuse destructive recovery and retain diagnostics. |

- [ ] Add a dry-run advisory job for synthetic records before hardware-backed work. Require explicit trusted source and existing host policy for runtime pilots. Preserve `.github/workflows/quality.yml` and its required checks. Always run aggregation after shard failure, return nonzero for invalid evidence, allow only safe reports to leave the worker and mark the new check advisory at the workflow boundary. Test cancellation with durable local evidence because a canceled runner may skip final steps. Commit boundary — `test(ci): keep incomplete shards and cleanup failures visible`.

<a id="i64"></a>
## Task E5 · Audit impact-based selection

- [ ] Introduce `tests/test_suite_impact.py` with a narrow path, an unknown path, an empty path set and a shared contract change. Use `python3 -B -m unittest discover -s tests -p 'test_suite_impact.py' -v`. Confirm the missing function before adding `scripts/suite_impact.py`.

```python
import unittest
from scripts.suite_impact import select

class ImpactTests(unittest.TestCase):
    def test_uncertain_changes_run_every_case(self):
        all_cases = {"rpc", "ui"}
        mapped = {"fixtures/counter": {"ui"}, "src/guest.rs": all_cases}
        self.assertEqual(select({"fixtures/counter"}, mapped, all_cases), {"ui"})
        for paths in ({"unknown"}, set(), {"src/guest.rs"}, {"fixtures/counter", "unknown"}):
            self.assertEqual(select(paths, mapped, all_cases), all_cases)
```

- [ ] Add this selection rule to `scripts/suite_impact.py`. Treat any intentionally unmapped or empty entry as a full-suite trigger.

```python
def select(changed, coverage, all_cases):
    universe = set(all_cases)
    if not changed or any(not coverage.get(p) for p in changed):
        return universe
    selected = set().union(*(coverage[p] for p in changed))
    return selected if selected and selected <= universe else universe

```

- [ ] Re-run discovery. Add an explicit always-full set for schema, dependencies, CI, runtime and shared driver changes. Treat missing diff bases, deletes, renames and stale maps conservatively. Include transitive prerequisites and required smoke cases. Freeze both the full and selected manifests.
- [ ] Run selection in shadow mode against full results first. Every tenth eligible run and each runtime upgrade gets a complete comparison after adoption. Report missed failures by path and case. Any missed regression restores full mode and extends the failing fixture. No impact selection in release or fresh-device qualification. Commit boundary — `feat(ci): audit selective suites against complete runs`.

**Rollback.** Stop selection and experimental assignment, keep the existing required lane, retain original artifacts and mark any unresolved run ineligible. Recompute reports offline from immutable inputs without invoking devices.
