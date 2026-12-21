import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.fleet_accounting import MAX_DURATION_SECONDS, RootSpec, observe, process_identity


ROOT_CODE = r"""
import subprocess
import sys
import time
from pathlib import Path

child_code = r'''
import os
import sys
import time

path = sys.argv[1]
data = b"x" * 8192
end = time.monotonic() + 2.5
while time.monotonic() < end:
    with open(path, "ab", buffering=0) as stream:
        stream.write(data)
        stream.flush()
    with open(path, "rb", buffering=0) as stream:
        stream.read()
    sum(range(20000))
'''

child = subprocess.Popen([sys.executable, "-c", child_code, sys.argv[2]])
marker = Path(sys.argv[1])
pending = marker.with_suffix(".pending")
pending.write_text(str(child.pid), encoding="ascii")
pending.replace(marker)
data = bytearray(1024 * 1024)
end = time.monotonic() + 2.5
while time.monotonic() < end:
    data[0] = (data[0] + 1) % 255
    sum(range(10000))
    time.sleep(.005)
child.wait()
"""

SHORT_CHILD_ROOT_CODE = r"""
import subprocess
import sys
import time
from pathlib import Path

child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(.15)"])
marker = Path(sys.argv[1])
pending = marker.with_suffix(".pending")
pending.write_text(str(child.pid), encoding="ascii")
pending.replace(marker)
child.wait()
time.sleep(.8)
"""


class FleetAccountingTests(unittest.TestCase):
    def _worker(self, code=ROOT_CODE):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        marker = root / "child.pid"
        payload = root / "payload.bin"
        worker = subprocess.Popen(
            [sys.executable, "-c", code, str(marker), str(payload)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, cwd=root,
        )
        def stop_worker():
            try:
                os.killpg(worker.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                worker.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(worker.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                worker.wait(timeout=3)
        self.addCleanup(stop_worker)
        deadline = time.monotonic() + 2
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(marker.exists())
        child_pid = int(marker.read_text(encoding="ascii"))
        root_identity = process_identity(worker.pid)
        child_identity = process_identity(child_pid)
        self.assertIsNotNone(root_identity)
        self.assertIsNotNone(child_identity)
        return worker, RootSpec("worker", worker.pid, root_identity["start_time"]), \
            RootSpec("child-service", child_pid, child_identity["start_time"])

    def test_collects_real_tree_cpu_memory_and_io_counters(self):
        worker, root, _ = self._worker()
        result = observe([root], duration_s=.25, interval_s=.05)
        self.assertEqual(result["status"], "observed")
        sample = result["samples"][-1]
        self.assertGreaterEqual(sample["groups"]["worker"]["member_count"], 2)
        self.assertGreater(sample["totals"]["cpu_ns"], 0)
        self.assertGreater(sample["totals"]["rss_bytes"], 0)
        self.assertGreater(sample["totals"]["rchar_bytes"], 0)
        self.assertGreater(sample["totals"]["wchar_bytes"], 0)
        self.assertTrue(any(process["known"] for process in sample["processes"]))
        worker.wait(timeout=3)

    def test_shared_processes_are_deduplicated_across_owned_and_shared_groups(self):
        worker, root, shared = self._worker()
        result = observe([root], shared=[shared], duration_s=.15, interval_s=.05)
        self.assertEqual(result["status"], "observed")
        sample = result["samples"][-1]
        self.assertEqual(sample["groups"]["child-service"]["kind"], "shared")
        self.assertGreaterEqual(sample["deduplicated_processes"], 1)
        member_total = sum(group["member_count"] for group in sample["groups"].values())
        self.assertGreater(member_total, sample["totals"]["process_count"])
        child = next(process for process in sample["processes"] if process["pid"] == shared.pid)
        self.assertEqual(set(child["groups"]), {"worker", "child-service"})
        worker.wait(timeout=3)

    def test_missing_or_reused_start_identity_is_unknown(self):
        worker, root, _ = self._worker()
        worker.terminate()
        worker.wait(timeout=3)
        result = observe([root], duration_s=0)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["samples"][0]["groups"]["worker"]["status"], "unknown")
        self.assertTrue(result["samples"][0]["groups"]["worker"]["missing_members"])

    def test_vanished_descendant_keeps_later_sample_unknown(self):
        worker, root, _ = self._worker(SHORT_CHILD_ROOT_CODE)
        result = observe([root], duration_s=.35, interval_s=.05)
        self.assertEqual(result["status"], "unknown")
        self.assertTrue(any(sample["groups"]["worker"]["missing_members"]
                            for sample in result["samples"][1:]))
        worker.wait(timeout=3)

    def test_standalone_command_emits_json_and_nonzero_for_unknown_group(self):
        worker, root, _ = self._worker()
        command = [sys.executable, "-m", "scripts.fleet_accounting",
                   "--group", f"worker={root.pid}:{root.start_time}",
                   "--duration", "0", "--interval", ".02"]
        completed = subprocess.run(command, check=False, capture_output=True, text=True)
        self.assertEqual(completed.returncode, 0)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "observed")
        worker.terminate()
        worker.wait(timeout=3)
        completed = subprocess.run(command, check=False, capture_output=True, text=True)
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(json.loads(completed.stdout)["status"], "unknown")

    def test_observation_duration_is_bounded_before_procfs_access(self):
        root = RootSpec("owned", 1, 1)
        with patch("scripts.fleet_accounting._sample") as sample:
            with self.assertRaises(ValueError):
                observe([root], duration_s=MAX_DURATION_SECONDS + 1, interval_s=1)
            sample.assert_not_called()


if __name__ == "__main__":
    unittest.main()
