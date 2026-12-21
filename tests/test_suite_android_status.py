import tempfile
import unittest
from pathlib import Path

from scripts.session_status import produce_android_status
from scripts.suite_evidence import verify
from scripts.suite_io import decode, encode, sha
from scripts.suite_runner import run_suite


def manifest():
    flow = {
        "schema": 1,
        "case_id": "case",
        "requires": ["ui.tree"],
        "steps": [{"id": "visible", "op": "assert_visible",
                   "target": {"testId": "count"}}],
    }
    case = {"flow": flow, "flow_sha256": sha(encode(flow)), "assertions": ["visible"],
            "locks": [], "needs": [], "estimate_ms": 1}
    workload = {"platform": "android", "cases": {"case": case},
                "inputs": {"backend": "adb", "mode": "relaunch"}}
    return {**workload, "schema": 1, "strategy": "split", "workers": 1,
            "workload_sha256": sha(encode(workload)), "entries": [["case", 0]]}


class StatusWorker:
    def acquire(self, index, case):
        return {"session_id": "session-1", "generation": 1, "owner_id": "owner-1",
                "backend": "adb", "mode": "relaunch"}

    def perform(self, case, cancelled):
        return "passed", [{"id": "visible", "status": "passed"}]

    def release(self):
        return True

    def normalized_status(self):
        return produce_android_status(
            {"session_id": "session-1", "generation": 1, "owner_id": "owner-1",
             "mode": "relaunch"},
            agent={"state": "ready", "target": "emulator-5554", "checked_at": "123"},
            reserve={"admitted": True},
            cleanup={"state": "clean", "device_empty": True, "helpers_empty": True},
        )

    def timing_snapshot(self):
        return {"clock": "monotonic_ns", "events": {"request": 10, "cleanup": 20},
                "unmeasured": ["guest_ready"]}


class RunnerStatusSidecarTests(unittest.TestCase):
    def test_status_sidecar_is_bound_without_changing_verifier_receipts(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "run"
            result = run_suite(manifest(), output, [StatusWorker()])
            self.assertEqual(result["status"], "passed")
            sidecar = decode((output / "0.status.json").read_bytes())
            self.assertEqual(sidecar["case_id"], "case")
            self.assertEqual(sidecar["replica"], 0)
            self.assertEqual(sidecar["status"]["session_id"], "session-1")
            self.assertEqual(sidecar["status"]["readiness"]["state"], "ready")
            self.assertEqual(sidecar["status"]["cleanup"]["state"], "clean")
            timing = decode((output / "0.timing.json").read_bytes())
            self.assertEqual(timing["case_id"], "case")
            self.assertEqual(timing["timing"]["clock"], "monotonic_ns")
            self.assertEqual(timing["timing"]["events"]["cleanup"], 20)
            self.assertEqual(verify(output, result["run_id"], result["manifest_sha256"])["status"],
                             "passed")


if __name__ == "__main__":
    unittest.main()
