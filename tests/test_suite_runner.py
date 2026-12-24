import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from scripts.suite_evidence import verify
from scripts.suite_io import decode, encode, sha
from scripts.suite_runner import run_suite


def suite(count=8, replicas=1):
    cases = {}
    for i in range(count):
        name = f"case{i}"
        flow = {"schema": 1, "case_id": name, "requires": ["ui.tree"],
                "steps": [{"id": "visible", "op": "assert_visible", "target": {"testId": "count"}}]}
        cases[name] = dict(flow=flow, flow_sha256=sha(encode(flow)), assertions=["visible"],
                           locks=["account"] if i < 2 else [], needs=[], estimate_ms=10-i)
    workload = dict(platform="android", cases=cases, inputs={"backend": "adb", "mode": "relaunch"})
    return dict(workload, schema=1, strategy="repeat" if replicas > 1 else "split",
                workers=replicas if replicas > 1 else 4, workload_sha256=sha(encode(workload)),
                entries=[[case, r] for r in range(replicas) for case in cases])


class Worker:
    def __init__(self, shared, error=None):
        self.shared = shared
        self.error = error

    def acquire(self, index, case):
        self.shared["calls"].append(index)
        return {"session_id": f"s{index}", "generation": 1}

    def perform(self, case, cancelled):
        with self.shared["mutex"]:
            if self.shared["busy"].intersection(case["locks"]):
                raise AssertionError("overlapping account")
            self.shared["busy"].update(case["locks"])
        time.sleep(.005)
        self.shared["busy"].difference_update(case["locks"])
        if self.error == "lost":
            raise TimeoutError()
        if self.error == "skip":
            return "passed", []
        state = "failed" if self.error == "failure" else "passed"
        return state, [{"id": x, "status": state} for x in case["assertions"]]

    def release(self):
        return self.error != "dirty"


class RunnerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "results"
        self.shared = dict(busy=set(), mutex=threading.Lock(), calls=[])

    def run_cases(self, manifest, error=None, cancel=None):
        return run_suite(manifest, self.out, [Worker(self.shared, error) for _ in range(4)], cancel)

    def test_all_slots_and_exclusions(self):
        result = self.run_cases(suite(replicas=4))
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["passed"], 32)
        self.assertEqual(sorted(self.shared["calls"]), list(range(32)))
        self.assertTrue(1 < result["peak_workers"] <= 4)
        self.assertTrue((self.out / "junit.xml").is_file())

    def test_failure_stops_dependent_case(self):
        manifest = suite(2)
        manifest["cases"]["case1"]["needs"] = ["case0"]
        manifest["workload_sha256"] = sha(encode({k: manifest[k] for k in ("platform", "cases", "inputs")}))
        result = self.run_cases(manifest, "failure")
        self.assertEqual(result["cases"], {"case0#0": "failed", "case1#0": "blocked"})
        self.assertEqual(self.shared["calls"], [0])
        self.assertEqual(result["blocked_by"], {"case1#0": ["case0#0"]})
        path = self.out / "1.assigned"
        path.write_bytes(encode(dict(decode(path.read_bytes()), blocked_by=["case0#1"])))
        self.assertEqual(verify(self.out, result["run_id"], result["manifest_sha256"])["status"],
                         "incomplete")

    def test_unavailable_worker_is_not_a_failed_dependency(self):
        result = run_suite(suite(2), self.out, [Worker(self.shared, "lost")])
        self.assertEqual(result["cases"]["case1#0"], "infrastructure_error")
        self.assertEqual(result["blocked_by"], {})

    def test_no_replay_when_reply_lost(self):
        result = self.run_cases(suite(1), "lost")
        self.assertEqual(result["status"], "inconclusive")
        self.assertEqual(self.shared["calls"], [0])

    def test_private_backend_reasons_are_absent_from_both_receipts(self):
        worker = Worker(self.shared)
        worker.perform = lambda *_: ("failed", [
            {"id": "visible", "status": "failed", "reason": "private-fixture-input"}])
        result = run_suite(suite(1), self.out, [worker])
        self.assertEqual(result["status"], "failed")
        for file in self.out.rglob("*"):
            if file.is_file():
                self.assertNotIn(b"private-fixture-input", file.read_bytes())

    def test_dirty_disposal_is_not_success(self):
        self.assertEqual(self.run_cases(suite(1), "dirty")["status"], "infrastructure_error")

    def test_assertion_suppression(self):
        self.assertEqual(self.run_cases(suite(1), "skip")["status"], "incomplete")

    def test_stale_or_lost_or_duplicated_receipt(self):
        r = self.run_cases(suite(2))
        def check():
            return verify(self.out, r["run_id"], r["manifest_sha256"])["status"]
        self.assertEqual(check(), "passed")
        path = self.out / "0.result"
        data = path.read_bytes()
        path.write_bytes(encode(dict(decode(data), generation=2)))
        self.assertEqual(check(), "incomplete")
        path.write_bytes(data)
        extra = self.out / "999.result"
        extra.write_bytes(data)
        self.assertEqual(check(), "incomplete")
        extra.unlink()
        path.unlink()
        self.assertEqual(check(), "incomplete")

    def test_pre_dispatch_cancel(self):
        cancel = threading.Event()
        cancel.set()
        r = self.run_cases(suite(), cancel=cancel)
        self.assertEqual(r["status"], "canceled")
        self.assertEqual(self.shared["calls"], [])

    def test_existing_directory_not_overwritten(self):
        self.out.mkdir()
        with self.assertRaises(FileExistsError):
            self.run_cases(suite())
        self.assertFalse(self.shared["calls"])

    def test_duplicate_json_keys_and_nonfinite(self):
        for value in (b'{"x": 1, "x": 2}', b'[NaN]', b'{"x":1e999}'):
            with self.assertRaises(ValueError):
                decode(value)

    def test_no_results_allowed_for_never_assigned_work(self):
        cancel = threading.Event()
        cancel.set()
        r = self.run_cases(suite(1), cancel=cancel)
        (self.out / "0.result").write_bytes(b"{}")
        self.assertEqual(verify(self.out, r["run_id"], r["manifest_sha256"])["status"], "incomplete")

    def test_time_to_first_verified_result_and_cleanup_recorded(self):
        r = self.run_cases(suite(2))
        self.assertTrue(0 < r["first_result_ns"] <= r["elapsed_ns"])
        self.assertEqual(r["peak_workers"], 1)
        self.assertTrue(0 < r["worker_busy_ns"] <= r["elapsed_ns"])
        self.assertEqual(r["reset_mode"], "relaunch")
        self.assertIsNone(r["refill_ns"])
        row = decode((self.out / "0.cleanup").read_bytes())
        self.assertGreaterEqual(row["cleanup_ns"], 0)
        self.assertGreaterEqual(row["finished_ns"], row["started_ns"])

    def test_previous_run_is_only_eligible_with_verified_profile(self):
        from scripts.suite_queue import history
        manifest = suite(2)
        manifest["inputs"]["profile"] = "api-35"
        manifest["workload_sha256"] = sha(encode({k: manifest[k] for k in ("platform", "cases", "inputs")}))
        r = self.run_cases(manifest)
        source = (self.out, r["run_id"], r["manifest_sha256"])
        self.assertTrue((self.out / "history.json").is_file())
        times = history(manifest, source)
        self.assertEqual(set(times), {"case0", "case1"})
        self.assertTrue(all(ms > 0 for ms in times.values()))
        self.assertEqual(history(manifest, [source, (self.out, r["run_id"], "bad")]), times)
        self.assertEqual(history(manifest, (self.out, r["run_id"], "bad")), {})
        manifest["inputs"]["profile"] = "different"
        self.assertEqual(history(manifest, source), {})

    def test_recording_tied_to_issued_identity_and_evidence(self):
        result = self.run_cases(suite(1))
        bundle = self.out / "recordings" / "0"
        receipt = decode((bundle / "receipt.json").read_bytes())
        self.assertEqual(receipt["status"], "passed")
        self.assertEqual(receipt["run_id"], result["run_id"])
        self.assertEqual(receipt["assertions"], [{"id": "visible", "status": "passed"}])
        self.assertEqual(decode((self.out / "workers.json").read_bytes())["workers"][0]["status"], "passed")
        (bundle / "receipt.json").write_bytes(b"{}")
        self.assertEqual(verify(self.out, result["run_id"], result["manifest_sha256"])["status"],
                         "incomplete")

    def test_admission_timeout_is_recorded_before_dispatch(self):
        class Unavailable(Worker):
            def acquire(self, index, case):
                self.capacity_refused = True
                raise TimeoutError()
        r = run_suite(suite(1), self.out, [Unavailable(self.shared)])
        self.assertEqual(r["status"], "infrastructure_error")
        self.assertEqual(r["peak_workers"], 0)
        self.assertEqual(self.shared["calls"], [])
        self.assertEqual(r["host"]["refused_admissions"], 1)
        self.assertEqual(r["host"]["capacity_shadow"]["source"], "host_sample")

    def test_failed_setup_releases_only_after_verified_teardown(self):
        class FailsOnce(Worker):
            def __init__(self, shared):
                super().__init__(shared)
                self.acquires = 0

            def acquire(self, index, case):
                self.acquires += 1
                if self.acquires == 1:
                    self.shared["calls"].append(index)
                    raise TimeoutError()
                return super().acquire(index, case)

        manifest = suite(2)
        manifest["cases"]["case0"]["locks"] = ["account"]
        manifest["cases"]["case1"]["locks"] = ["account"]
        worker = FailsOnce(self.shared)
        result = run_suite(manifest, self.out, [worker])
        self.assertEqual(result["cases"]["case0#0"], "infrastructure_error")
        self.assertEqual(result["cases"]["case1#0"], "passed")
        self.assertEqual(self.shared["calls"], [0, 1])

    def test_stalled_worker_does_not_migrate_or_duplicate_dispatch(self):
        started = set()
        case2_started = threading.Event()
        overlapped = []

        class Stall(Worker):
            def perform(self, case, cancelled):
                case_id = case["flow"]["case_id"]
                started.add(case_id)
                if case_id == "case2":
                    case2_started.set()
                elif case_id == "case0":
                    # Stay stalled until case2 starts. A slow disk gets up to 10 s.
                    overlapped.append(case2_started.wait(10))
                return super().perform(case, cancelled)

        result = run_suite(suite(3), self.out, [Stall(self.shared), Stall(self.shared)])
        self.assertEqual(result["status"], "passed")
        self.assertEqual(sorted(self.shared["calls"]), [0, 1, 2])
        self.assertEqual(started, {"case0", "case1", "case2"})
        # case0 holds the account lock and is deliberately stalled; case2 has no
        # lock and must use the other worker without waiting for that stall.
        self.assertEqual(overlapped, [True])

    def test_worker_process_crash_recovers_journal_without_retry_or_sidecar_loss(self):
        class CrashesAfterJournal(Worker):
            def __init__(self, shared, output):
                super().__init__(shared)
                self.output = Path(output)
                self.recorder = None
                self.action_calls = 0
                self.release_calls = 0

            def set_recorder(self, recorder):
                self.recorder = recorder

            def normalized_status(self):
                return {"state": "unknown", "source": "crash-test"}

            def perform(self, case, cancelled):
                self.action_calls += 1
                self.stage = "password=private-token"
                self.recorder.event("action", {"id": "enter", "op": "tap",
                                                "target": {"testId": "count"}})
                child = subprocess.run(
                    [sys.executable, "-c", "import os; os._exit(17)"], check=False)
                self.assert_child_crashed = child.returncode == 17
                raise SystemExit("worker child crashed")

            def release(self):
                self.release_calls += 1
                return True

        worker = CrashesAfterJournal(self.shared, self.out)
        result = run_suite(suite(1), self.out, [worker])
        recording = self.out / "recordings" / "0"
        receipt = decode((recording / "receipt.json").read_bytes())
        recovered_result = decode((self.out / "0.result").read_bytes())
        sidecar = decode((self.out / "0.status.json").read_bytes())

        self.assertEqual(result["status"], "incomplete")
        self.assertTrue(worker.assert_child_crashed)
        self.assertEqual(worker.action_calls, 1)
        self.assertEqual(worker.release_calls, 1)
        self.assertEqual(len((recording / "events.jsonl").read_text().splitlines()), 1)
        self.assertEqual(receipt["status"], "failed_to_record")
        self.assertEqual(receipt["failure_code"], "worker_process_crash")
        self.assertEqual(recovered_result["status"], "inconclusive")
        self.assertEqual(recovered_result["recording_status"], "failed_to_record")
        self.assertEqual(recovered_result["failure_stage"], "dispatch")
        self.assertEqual(sidecar["status"], {"state": "unknown", "source": "crash-test"})
        self.assertTrue(decode((self.out / "0.cleanup").read_bytes())["verified"])
        self.assertEqual(verify(self.out, result["run_id"], result["manifest_sha256"])["status"],
                         "incomplete")
        for path in self.out.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"private-token", path.read_bytes())

    def test_crash_after_complete_receipt_does_not_overwrite_existing_evidence(self):
        class CrashesAfterReceipt(Worker):
            def __init__(self, shared, output):
                super().__init__(shared)
                self.output = Path(output)
                self.recorder = None
                self.action_calls = 0
                self.receipt_before = None

            def set_recorder(self, recorder):
                self.recorder = recorder

            def normalized_status(self):
                return {"state": "clean", "source": "crash-test"}

            def perform(self, case, cancelled):
                self.action_calls += 1
                self.recorder.event("action", {"id": "enter", "op": "tap",
                                                "target": {"testId": "count"}})
                manifest_bytes = (self.output / "manifest.json").read_bytes()
                identity = {
                    "run_id": decode(manifest_bytes)["run_id"],
                    "manifest_sha256": sha(manifest_bytes),
                    "case_id": case["flow"]["case_id"], "replica": 0, "attempt": 1,
                    "worker_id": "w0", "session_id": "s0", "generation": 1,
                    "backend": "adb", "mode": "relaunch",
                }
                self.recorder.add_assertion("visible", "failed")
                self.recorder.finish(identity=identity, status="failed")
                self.receipt_before = (self.output / "recordings" / "0" / "receipt.json").read_bytes()
                subprocess.run([sys.executable, "-c", "import os; os._exit(17)"], check=False)
                raise SystemExit("worker child crashed after receipt")

        worker = CrashesAfterReceipt(self.shared, self.out)
        result = run_suite(suite(1), self.out, [worker])
        receipt_path = self.out / "recordings" / "0" / "receipt.json"
        receipt = decode(receipt_path.read_bytes())

        self.assertEqual(result["status"], "failed")
        self.assertEqual(worker.action_calls, 1)
        self.assertEqual(receipt_path.read_bytes(), worker.receipt_before)
        self.assertEqual(receipt["status"], "failed")
        self.assertNotIn("failure_code", receipt)
        self.assertEqual(decode((self.out / "0.result").read_bytes())["status"], "failed")
        self.assertEqual(decode((self.out / "0.status.json").read_bytes())["status"],
                         {"state": "clean", "source": "crash-test"})
