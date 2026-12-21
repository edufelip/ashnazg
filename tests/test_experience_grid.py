import unittest
import tempfile
from pathlib import Path

from scripts.experience.grid import load_runner_grid, render_grid
from scripts.suite_io import encode, persist, sha


class GridTests(unittest.TestCase):
    def test_grid_is_sorted_and_contains_only_read_only_fields(self):
        rows = [
            {"worker_id": "w2", "owner_id": "o", "branch": "b", "step_id": "ready", "frame_id": "f2", "status": "waiting"},
            {"worker_id": "w1", "owner_id": "o", "branch": "a", "step_id": "enter", "frame_id": "f1", "status": "running", "generation": 2},
        ]
        result = render_grid(rows)
        self.assertEqual([row["worker_id"] for row in result["workers"]], ["w1", "w2"])
        self.assertEqual(set(result["workers"][0]), {"worker_id", "owner_id", "branch", "step_id", "frame_id", "status"})
        self.assertTrue(result["read_only"])
        self.assertIn("<table", result["html"])
        self.assertNotIn("generation", result["html"])

    def test_grid_marks_stale_generation_without_adopting_it(self):
        result = render_grid(
            [{"worker_id": "w1", "owner_id": "o", "branch": "main", "step_id": "x", "frame_id": "f", "status": "running", "generation": 2}],
            current_generations={"w1": 1},
        )
        self.assertEqual(result["workers"][0]["status"], "stale")

    def test_runner_directory_is_read_only_and_keeps_in_progress_records(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            persist(root / "manifest.json", encode({"schema": 1, "entries": [["case", 0]]}))
            before = sorted(path.name for path in root.iterdir())
            result = load_runner_grid(root)
            self.assertEqual(result["workers"][0]["status"], "pending")
            self.assertEqual(result["state"], "running")
            persist(root / "0.assigned", encode({"worker_id": "w1", "owner_id": "owner"}))
            persist(root / "0.result", encode({"status": "passed", "assertions": []}))
            self.assertEqual(load_runner_grid(root)["workers"][0]["status"], "pending_cleanup")
            self.assertEqual(before, ["manifest.json"])
            self.assertTrue(load_runner_grid(root)["read_only"])

    def test_runner_directory_locates_failure_stage_and_frame_from_real_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest_bytes = encode({"schema": 1, "run_id": "run1",
                                    "entries": [["fixture.ready", 0]]})
            manifest_sha = sha(manifest_bytes)
            persist(root / "manifest.json", manifest_bytes)
            persist(root / "identity.json", encode({"run_id": "run1", "manifest_sha256": manifest_sha}))
            identity = {"run_id": "run1", "manifest_sha256": manifest_sha, "case_id": "fixture.ready",
                        "replica": 0, "attempt": 1, "worker_id": "w0", "session_id": "s1",
                        "generation": 2, "backend": "mock", "mode": "replay"}
            persist(root / "0.assigned", encode({**identity, "owner_id": "owner"}))
            persist(root / "0.result", encode({**identity, "owner_id": "owner", "status": "failed",
                                                "failure_stage": "launch", "assertions": []}))
            persist(root / "0.cleanup", encode({**identity, "owner_id": "owner", "verified": True}))
            recording = root / "recordings" / "0"
            recording.mkdir(parents=True)
            persist(recording / "events.jsonl", encode({"index": 0, "kind": "frame",
                                                        "payload": {"id": "launch"}}))
            result = load_runner_grid(root, current_generations={"w0": 2})
            self.assertEqual(result["workers"][0]["status"], "failed")
            self.assertEqual(result["workers"][0]["step_id"], "launch")
            self.assertEqual(result["workers"][0]["frame_id"], "launch")
            self.assertEqual(result["mutations"], False)

    def test_orphan_result_is_inconclusive_instead_of_a_located_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            persist(root / "manifest.json", encode({"schema": 1, "entries": [["fixture.ready", 0]]}))
            persist(root / "0.result", encode({"status": "failed", "failure_stage": "launch"}))
            result = load_runner_grid(root)
            self.assertEqual(result["workers"][0]["status"], "inconclusive")
            self.assertIn("orphan_0_result", result["issues"])

    def test_manifest_identity_tampering_blocks_a_terminal_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest_bytes = encode({"schema": 1, "run_id": "run1",
                                     "entries": [["fixture.ready", 0]]})
            persist(root / "manifest.json", manifest_bytes)
            persist(root / "identity.json", encode({"run_id": "run1", "manifest_sha256": "0" * 64}))
            identity = {"run_id": "run1", "manifest_sha256": "0" * 64, "case_id": "fixture.ready",
                        "replica": 0, "attempt": 1, "worker_id": "w0", "session_id": "s1",
                        "generation": 1, "backend": "mock", "mode": "replay"}
            persist(root / "0.assigned", encode({**identity, "owner_id": "owner"}))
            persist(root / "0.result", encode({**identity, "owner_id": "owner", "status": "failed",
                                                "failure_stage": "launch", "assertions": []}))
            persist(root / "0.cleanup", encode({**identity, "owner_id": "owner", "verified": True}))
            result = load_runner_grid(root)
            self.assertEqual(result["workers"][0]["status"], "inconclusive")
            self.assertIn("runner_identity_mismatch", result["issues"])

    def test_malformed_result_is_inconclusive_not_running(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            persist(root / "manifest.json", encode({"schema": 1, "entries": [["fixture.ready", 0]]}))
            persist(root / "0.assigned", encode({"worker_id": "w0", "owner_id": "owner"}))
            (root / "0.result").write_text("{not-json}\n", encoding="utf-8")
            result = load_runner_grid(root)
            self.assertEqual(result["workers"][0]["status"], "inconclusive")
            self.assertIn("malformed_0.result", result["issues"])

