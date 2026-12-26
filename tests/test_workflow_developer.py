"""Offline contract tests for the review-gated developer workflows."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import threading
import time
import unittest

from scripts.workflows import developer


ROOT = Path(__file__).resolve().parents[1]


class DeveloperWorkflowTests(unittest.TestCase):
    def test_init_is_offline_and_emits_review_required_config(self):
        report = developer.init_project(ROOT / "examples/adoption/project-profile-gradle",
                                       variant="northTrialDebug")
        self.assertEqual(report["live_execution"], "not_performed")
        self.assertFalse(report["config"]["reviewed"])
        self.assertEqual(report["config"]["commands"], {})
        self.assertEqual(report["project_profile"]["selection"]["status"], "selected")
        self.assertEqual(report["external_calls"], 0)

    def test_test_rejects_unreviewed_config_without_starting_a_process(self):
        result = developer.test_project({"schema": 1, "reviewed": False,
                                         "root": str(ROOT), "commands": {}, "watch": {}})
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reason"], "review_required")
        self.assertEqual(result["live_execution"], "not_performed")

    def test_init_discovers_repo_runners_without_running_them(self):
        report = developer.init_project(ROOT)
        names = {row["name"] for row in report["discovery"]["runners"]}
        self.assertTrue({"maestro", "detox", "agent-device"}.issubset(names))
        paths = {path for row in report["discovery"]["runners"] for path in row["entries"]}
        self.assertIn("fixtures/maestro/counter-increments.yaml", paths)
        self.assertIn("fixtures/detox/counter.test.js", paths)
        self.assertIn("examples/flows/flow-import-agent-device.ad", paths)
        self.assertEqual(report["config"]["commands"], {})

    def test_reviewed_test_executes_argv_and_writes_non_overwriting_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = {
                "schema": 1,
                "reviewed": True,
                "root": str(root),
                "commands": {"test": {"argv": [sys.executable, "-c", "print('developer-fixture-pass')"],
                                      "timeout_seconds": 10}},
                "watch": {},
            }
            receipt_path = root / "receipt.json"
            result = developer.test_project(config, receipt_path=receipt_path, execute=True)
            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["command"]["executable"], Path(sys.executable).name)
            self.assertIn("developer-fixture-pass", result["output_tail"])
            self.assertEqual(result["live_execution"], "performed")
            saved = json.loads(receipt_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["config_sha256"], result["config_sha256"])
            with self.assertRaises(FileExistsError):
                developer.write_receipt(receipt_path, result)

    def test_reviewed_config_still_needs_command_line_execution_approval(self):
        config = {"schema": 1, "reviewed": True, "root": str(ROOT),
                  "commands": {"test": {"argv": [sys.executable, "-c", "print('must not run')"]}}, "watch": {}}
        result = developer.test_project(config)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reason"], "execution_approval_required")
        self.assertEqual(result["live_execution"], "not_performed")

    def test_shell_command_is_rejected_even_when_reviewed(self):
        config = {"schema": 1, "reviewed": True, "root": str(ROOT),
                  "commands": {"test": {"argv": ["sh", "-c", "echo unsafe"]}}, "watch": {}}
        result = developer.test_project(config)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reason"], "unsafe_command")

    def test_output_is_bounded_and_timeout_stops_the_process_group(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            noisy = {"schema": 1, "reviewed": True, "root": str(root), "watch": {},
                     "commands": {"test": {"argv": [sys.executable, "-c", "print('x' * 100000)"],
                                           "timeout_seconds": 5}}}
            result = developer.test_project(noisy, execute=True)
            self.assertEqual(result["status"], "passed")
            self.assertLessEqual(len(result["output_tail"]), developer.MAX_OUTPUT_TAIL)
            self.assertTrue(result["process_group_stopped"])

            child_script = root / "spawn-child.py"
            child_script.write_text(
                "import subprocess, sys, time\n"
                "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(4)'])\n"
                "time.sleep(4)\n",
                encoding="utf-8",
            )
            timed = {"schema": 1, "reviewed": True, "root": str(root), "watch": {},
                     "commands": {"test": {"argv": [sys.executable, str(child_script)],
                                           "timeout_seconds": 1}}}
            result = developer.test_project(timed, execute=True)
            self.assertEqual((result["status"], result["reason"]), ("failed", "timed_out"))
            self.assertTrue(result["process_group_stopped"])
            self.assertLess(result["duration_ms"], 4_000)

    def test_existing_receipt_is_rejected_before_the_command_starts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "started"
            receipt = root / "receipt.json"
            receipt.write_text("existing", encoding="utf-8")
            config = {"schema": 1, "reviewed": True, "root": str(root), "watch": {},
                      "commands": {"test": {"argv": [sys.executable, "-c",
                                                         f"from pathlib import Path; Path({str(marker)!r}).write_text('yes')"]}}}
            with self.assertRaises(FileExistsError):
                developer.test_project(config, receipt_path=receipt, execute=True)
            self.assertFalse(marker.exists())
            self.assertEqual(receipt.read_text(encoding="utf-8"), "existing")

    def test_config_schema_and_root_are_strict(self):
        base = {"schema": 1, "reviewed": True, "root": str(ROOT), "commands": {}, "watch": {}}
        unknown = developer.test_project({**base, "unexpected": 1})
        self.assertEqual(unknown["status"], "blocked")
        self.assertIn("unknown keys", unknown["reason"])
        bad_root = developer.test_project({**base, "root": 42})
        self.assertEqual(bad_root["status"], "blocked")
        self.assertIn("root", bad_root["reason"])

    def test_init_cli_accepts_a_symlinked_parent_temp_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory) / "real-parent"
            parent.mkdir()
            project = parent / "project"
            project.mkdir()
            alias = Path(directory) / "alias-parent"
            os.symlink(parent, alias, target_is_directory=True)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = developer.main(["init", str(alias / "project")])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output.getvalue())["live_execution"], "not_performed")
            completed = subprocess.run([sys.executable, "-m", "scripts.workflows", "init", str(alias / "project")],
                                       cwd=ROOT, capture_output=True, text=True, timeout=20)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(json.loads(completed.stdout)["live_execution"], "not_performed")

    def test_watch_reuses_edit_selection_and_marks_stale_fast_refresh_for_full_fallback(self):
        config = {
            "schema": 1,
            "reviewed": True,
            "root": str(ROOT),
            "commands": {},
            "watch": {
                "workspace_id": "fixture",
                "source_roots": ["src"],
                "build_covers": "restart",
                "refresh": {"argv": [sys.executable, "-c", "print('refresh')"], "timeout_seconds": 5},
                "full": {"argv": [sys.executable, "-c", "print('full')"], "timeout_seconds": 5},
                "test": {"argv": [sys.executable, "-c", "print('test')"], "timeout_seconds": 5},
                "poll_ms": 50,
                "quiet_ms": 50,
                "max_seconds": 5,
                "stop_when_settled": False,
                "simulation": {
                    "files": {"fixture": {"src/components/Label.js": "v0"}},
                    "events": [
                        {"at_ms": 100, "workspace_id": "fixture", "save": {"src/components/Label.js": "v1"}},
                        {"at_ms": 400, "workspace_id": "fixture", "save": {"src/components/Label.js": "v2"}},
                        {"at_ms": 410, "workspace_id": "fixture", "save": {"src/components/Label.js": "v1"}},
                    ],
                    "commands": [
                        {"workspace_id": "fixture", "generation": 1, "step": "build", "duration_ms": 300,
                         "exit_code": 0},
                        {"workspace_id": "fixture", "generation": 1, "step": "test", "duration_ms": 100,
                         "exit_code": 0},
                        {"workspace_id": "fixture", "generation": 2, "step": "build", "duration_ms": 100,
                         "exit_code": 0},
                        {"workspace_id": "fixture", "generation": 2, "step": "test", "duration_ms": 100,
                         "exit_code": 0},
                    ],
                    "end_ms": 1200,
                },
            },
        }
        result = developer.watch_project(config, dry_run=True)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["fast_refresh"], "stale")
        self.assertEqual(result["fallback"]["mode"], "full")
        self.assertEqual(result["fallback"]["status"], "planned")
        self.assertTrue(any(row["status"] == "stale" for row in result["report"]["workspaces"][0]["history"]))
        self.assertTrue(result["report"]["cleanup_verified"])

    def test_native_edit_is_not_labeled_as_fast_refresh(self):
        config = {
            "schema": 1,
            "reviewed": True,
            "root": str(ROOT),
            "commands": {},
            "watch": {
                "workspace_id": "fixture",
                "source_roots": ["src", "android"],
                "build_covers": "restart",
                "refresh": {"argv": [sys.executable, "-c", "print('refresh')"], "timeout_seconds": 5},
                "test": {"argv": [sys.executable, "-c", "print('test')"], "timeout_seconds": 5},
                "simulation": {
                    "files": {"fixture": {"src/components/Label.js": "v0", "android/app/build.gradle": "v0"}},
                    "events": [{"at_ms": 100, "workspace_id": "fixture",
                                "save": {"android/app/build.gradle": "v1"}}],
                    "commands": [],
                    "end_ms": 500,
                },
            },
        }
        result = developer.watch_project(config, dry_run=True)
        self.assertEqual(result["edit_mode"], "native_rebuild")
        self.assertNotEqual(result["fast_refresh"], "passed")

    def test_live_watch_runs_reviewed_edit_and_test_without_a_shell(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src" / "components").mkdir(parents=True)
            source = root / "src" / "components" / "Component.js"
            source.write_text("initial", encoding="utf-8")
            config = {
                "schema": 1,
                "reviewed": True,
                "root": str(root),
                "commands": {},
                "watch": {
                    "workspace_id": "live-fixture",
                    "source_roots": ["src"],
                    "build_covers": "restart",
                    "poll_ms": 25,
                    "quiet_ms": 25,
                    "max_seconds": 3,
                    "refresh": {"argv": [sys.executable, "-c", "print('live refresh')"], "timeout_seconds": 5},
                    "test": {"argv": [sys.executable, "-c", "print('live test')"], "timeout_seconds": 5},
                },
            }
            box = {}

            def run_watch():
                box["result"] = developer.watch_project(config, live=True, execute=True)

            thread = threading.Thread(target=run_watch)
            thread.start()
            time.sleep(0.15)
            source.write_text("edited", encoding="utf-8")
            thread.join(5)
            self.assertFalse(thread.is_alive())
            result = box["result"]
            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["live_execution"], "performed")
            self.assertEqual(result["report"]["workspaces"][0]["status"], "passed")

    def test_live_watch_requires_command_line_approval(self):
        config = {"schema": 1, "reviewed": True, "root": str(ROOT), "commands": {},
                  "watch": {"workspace_id": "fixture", "source_roots": ["src"],
                            "refresh": {"argv": [sys.executable, "-c", "print('refresh')"]},
                            "test": {"argv": [sys.executable, "-c", "print('test')"]},
                            "simulation": {"files": {"fixture": {"src/App.js": "v0"}},
                                           "events": [], "commands": [], "end_ms": 50}}}
        result = developer.watch_project(config, live=True)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reason"], "execution_approval_required")

    def test_live_stale_refresh_runs_full_fallback_and_rechecks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src" / "components").mkdir(parents=True)
            source = root / "src" / "components" / "Component.js"
            source.write_text("initial", encoding="utf-8")
            full = [sys.executable, "-c",
                    "from pathlib import Path; Path('full-ran').write_text('yes')"]
            test = [sys.executable, "-c",
                    "from pathlib import Path; p=Path('test-calls'); p.write_text(p.read_text() + 'x' if p.exists() else 'x')"]
            config = {
                "schema": 1, "reviewed": True, "root": str(root), "commands": {},
                "watch": {
                    "workspace_id": "fallback-fixture", "source_roots": ["src"],
                    "build_covers": "restart", "poll_ms": 25, "quiet_ms": 25, "max_seconds": 4,
                    "refresh": {"argv": [sys.executable, "-c", "import time; time.sleep(.4)"],
                                "timeout_seconds": 5},
                    "full": {"argv": full, "timeout_seconds": 5},
                    "test": {"argv": test, "timeout_seconds": 5},
                },
            }
            box = {}

            def run_watch():
                box["result"] = developer.watch_project(config, live=True, execute=True)

            thread = threading.Thread(target=run_watch)
            thread.start()
            time.sleep(0.15)
            source.write_text("edit-1", encoding="utf-8")
            time.sleep(0.25)
            source.write_text("edit-2", encoding="utf-8")
            thread.join(8)
            self.assertFalse(thread.is_alive())
            result = box["result"]
            self.assertEqual(result["fast_refresh"], "stale")
            self.assertEqual(result["fallback"]["status"], "passed")
            self.assertEqual(result["fallback"]["recheck"]["status"], "passed")
            self.assertTrue((root / "full-ran").is_file())
            self.assertGreaterEqual(len((root / "test-calls").read_text(encoding="utf-8")), 2)


if __name__ == "__main__":
    unittest.main()
