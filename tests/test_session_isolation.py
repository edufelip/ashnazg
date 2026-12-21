import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from scripts.session_isolation import assess, generate, workload
from scripts.suite_io import decode, encode, sha
from scripts.suite_plan import freeze


class IsolationTests(unittest.TestCase):
    def test_independent_markers_and_exact_bounded_plans(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "fixtures"
            generate(root)
            plan = freeze(root, 2, "split", platform="android", inputs={})
            self.assertEqual(len(plan["entries"]), 2)
            self.assertEqual([len(c["assertions"]) for c in plan["cases"].values()], [111, 128])
            self.assertEqual(len({f["steps"][0]["value"] for f in workload()}), 2)
            with self.assertRaises(FileExistsError):
                generate(root)

    def test_overlap_boot_identity_and_frame_sequence_are_independently_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            generate(root / "flows")
            manifest = freeze(root / "flows", 2, "split", platform="android",
                              inputs={"cleanup_protocol": "adb-v1"})
            data = encode(manifest)
            (root / "manifest.json").write_bytes(data)
            for i, flow in enumerate(workload()):
                directory = root / "recordings" / str(i)
                directory.mkdir(parents=True)
                sequence = [{"kind": "action", "payload": {"id": s["id"]}} for s in flow["steps"]]
                count = sum(s["op"] == "tap" for s in flow["steps"])
                frames = [{"kind": "frame", "payload": {"seq": n, "sha256": sha(encode(n))}}
                          for n in range(count + 1)]
                (directory / "events.jsonl").write_bytes(b"".join(map(encode, sequence + frames)))
            def write(i, boot, start, duration=100):
                (root / f"{i}.cleanup").write_bytes(encode(dict(worker_id=f"w{i}", owner_id=f"o{i}",
                    session_id=f"s{i}", started_ns=start, finished_ns=start+duration, cleanup_ns=10,
                    teardown={"boot_sha256": boot})))
            write(0, "a", 1)
            with patch("scripts.session_isolation.verify", return_value={"status": "passed"}):
                for boot, start in (("a", 5), ("b", 92)):
                    write(1, boot, start)
                    with self.assertRaises(ValueError):
                        assess(root, "test", sha(data))
                write(1, "b", 6)
                legacy = assess(root, "test", sha(data))
                self.assertEqual(legacy["overlap_ns"], 85)
                self.assertIsNone(legacy["frames_after_first_release"])
                for i in range(2):
                    write(i, "ab"[i], 1 + 5*i, 1000 + 200*i)
                    path = root / "recordings" / str(i) / "events.jsonl"
                    events = [decode(line) for line in path.read_bytes().splitlines()]
                    for event in events:
                        if event["kind"] == "frame":
                            payload = event["payload"]
                            payload["observed_ns"] = 10 + (9 + i) * payload["seq"]
                    path.write_bytes(b"".join(map(encode, events)))
                self.assertEqual(assess(root, "test", sha(data))["frames_after_first_release"], 16)
                for invalid_time in (0, True, 1150, 1300):
                    events[-1]["payload"]["observed_ns"] = invalid_time
                    path.write_bytes(b"".join(map(encode, events)))
                    with self.assertRaisesRegex(ValueError, "frame time"):
                        assess(root, "test", sha(data))
                (directory / "events.jsonl").write_bytes(b"")
                with self.assertRaises(ValueError):
                    assess(root, "test", sha(data))
