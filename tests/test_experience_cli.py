import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.experience.__main__ import main
from scripts.experience.flight_recorder import FlightRecorder
from scripts.suite_io import encode, persist, read, sha


class ExperienceCliTests(unittest.TestCase):
    def test_self_audit_is_offline_and_machine_readable(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(["self-audit"]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["schema"], 1)
        self.assertEqual(result["status"], "passed")
        self.assertFalse(result["live_backend"])
        self.assertEqual(result["network_calls"], 0)

    def test_replay_failure_returns_nonzero_without_later_actions(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(["replay", "tests/fixtures/experience/guest-home.json", "--seed", "17"]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["assertions"][0]["status"], "failed")
        self.assertEqual(len(result["events"]), 1)

    def test_runner_artifact_replay_cli_verifies_evidence_before_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            flow = {"schema": 1, "case_id": "fixture.title", "requires": ["ui.tree"],
                    "steps": [{"id": "title", "op": "assert_visible",
                               "target": {"text": "Ashnazg fixture"}}]}
            cases = {"fixture.title": {"flow": flow, "flow_sha256": sha(encode(flow)),
                                        "assertions": ["title"], "needs": [], "locks": [],
                                        "estimate_ms": 1}}
            workload = {"cases": cases, "inputs": {"backend": "mock", "mode": "replay"},
                        "platform": "android"}
            manifest = {"schema": 1, "run_id": "run1", **workload,
                        "workload_sha256": sha(encode(workload)), "strategy": "split",
                        "workers": 1, "entries": [["fixture.title", 0]]}
            manifest_bytes = encode(manifest)
            manifest_sha = sha(manifest_bytes)
            persist(root / "manifest.json", manifest_bytes)
            persist(root / "identity.json", encode({"run_id": "run1", "manifest_sha256": manifest_sha}))
            recording = root / "recordings" / "0"
            recorder = FlightRecorder(recording)
            identity = {"run_id": "run1", "manifest_sha256": manifest_sha,
                        "case_id": "fixture.title", "replica": 0, "attempt": 1,
                        "worker_id": "w0", "session_id": "session1", "generation": 1,
                        "backend": "mock", "mode": "replay"}
            recorder.add_assertion("title", "passed")
            receipt = recorder.finish(identity=identity, status="passed")
            hashes = {name: sha(read(recording / name))
                      for name in ("receipt.json", "events.jsonl", "manifest.json")}
            persist(root / "0.assigned", encode({**identity, "owner_id": "owner"}))
            persist(root / "0.result", encode({**identity, "owner_id": "owner",
                                                "status": receipt["status"],
                                                "assertions": receipt["assertions"],
                                                "recording": hashes}))
            persist(root / "0.cleanup", encode({**identity, "owner_id": "owner", "verified": True}))

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = main(["replay", str(root), "--runner-artifact", "--case", "fixture.title",
                             "--platform", "android", "--visible", "Ashnazg fixture"])
            result = json.loads(output.getvalue())
            self.assertEqual(code, 0)
            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["execution_kind"], "deterministic_verified_runner_replay")
            self.assertTrue(result["evidence_verified"])
            self.assertEqual(result["live_execution"], "not_performed")

    def test_ci_planning_commands_map_outcomes_to_exit_codes(self):
        examples = Path(__file__).resolve().parent.parent / "examples" / "ci"
        with tempfile.TemporaryDirectory() as directory:
            invalid = Path(directory) / "invalid.json"
            invalid.write_text('{"schema": 1, "unknown_field": 1}', encoding="utf-8")
            for command, expected in (("feature-selection", 0), ("lab-import", 1),
                                      ("overflow-plan", 1), ("retry-debt", 1)):
                with self.subTest(command=command):
                    output, errors = io.StringIO(), io.StringIO()
                    with contextlib.redirect_stdout(output):
                        code = main([command, str(examples / f"{command}.json")])
                    result = json.loads(output.getvalue())
                    self.assertEqual(code, expected)
                    self.assertEqual(result["outcome"] == "passed", expected == 0)
                    self.assertEqual(result["live_execution"], "not_performed")
                    with contextlib.redirect_stderr(errors):
                        self.assertEqual(main([command, str(invalid)]), 2)
                    self.assertEqual(json.loads(errors.getvalue())["error"],
                                     f"invalid {command} request")

    def test_adoption_commands_map_outcomes_to_exit_codes_and_save_only_complete_results(self):
        maestro = ["--from", "maestro-yaml", "--source-version", "2.14.0", "--case-id", "parcels.add"]
        cases = [
            (["project-profile", "examples/adoption/project-profile-gradle", "--variant", "northTrialDebug"], 0, "inputs"),
            (["project-profile", "examples/adoption/project-profile-expo"], 1, None),
            (["import-flow", "examples/flows/flow-import-maestro.yaml", *maestro], 0, "steps"),
            (["import-flow", "examples/flows/flow-import-blocked.yaml", *maestro], 1, None),
        ]
        with tempfile.TemporaryDirectory() as directory:
            for number, (arguments, code, key) in enumerate(cases):
                target = Path(directory) / f"{number}.json"
                with self.subTest(arguments=arguments), contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(main([*arguments, "--out", str(target)]), code)
                    self.assertEqual(json.loads(output.getvalue())["outcome"] == "passed", code == 0)
                    self.assertEqual(target.exists(), code == 0)
                if key is not None:
                    before = target.read_bytes()
                    self.assertIn(key, json.loads(before))
                    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                        self.assertEqual(main([*arguments, "--out", str(target)]), 2)
                    self.assertEqual(target.read_bytes(), before)

    def test_ci_planning_commands_reject_a_fifo_without_waiting(self):
        with tempfile.TemporaryDirectory() as directory:
            fifo = Path(directory) / "request.json"
            os.mkfifo(fifo)
            for command in ("feature-selection", "lab-import", "overflow-plan", "retry-debt"):
                with self.subTest(command=command):
                    result = subprocess.run(
                        [sys.executable, "-B", "-m", "scripts.experience", command, str(fifo)],
                        cwd=Path(__file__).resolve().parent.parent, capture_output=True, timeout=20)
                    self.assertEqual(result.returncode, 2)
