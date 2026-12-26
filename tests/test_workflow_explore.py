"""Deterministic contract tests for the local exploration workflow facade."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.workflows import explore


ROOT = Path(__file__).parents[1]
EXAMPLE_FIXTURE = ROOT / "examples/workflows/explore-fixture.json"
EXAMPLE_STATE = ROOT / "examples/workflows/explore-seed/state.json"
FAILURE = ROOT / "examples/workflows/replay-failure.json"
LEGACY_FAILURE = ROOT / "tests/fixtures/experience/failing-case.json"


class WorkflowExploreTests(unittest.TestCase):
    def _run(self, argv):
        output = io.StringIO()
        errors = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = explore.main(argv)
        value = json.loads(output.getvalue()) if output.getvalue() else None
        return code, value, errors.getvalue()

    def test_checkpoint_and_two_forks_are_independent_and_pinned(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkpoint = root / "checkpoint"
            code, result, error = self._run(["checkpoint", str(EXAMPLE_STATE), "--output", str(checkpoint)])
            self.assertEqual((code, error), (0, ""))
            self.assertEqual(result["manifest"]["generation"], 0)
            parent_pin = hashlib.sha256((checkpoint / "checkpoint.json").read_bytes()).hexdigest()
            options = ["--seed", "7", "--parent-sha256", parent_pin,
                       "--parent-generation", "0", "--expect-screen", "home",
                       "--expect-visible", "counter"]
            left = root / "left"
            right = root / "right"
            self.assertEqual(self._run(["fork", str(checkpoint), "--output", str(left), "--name", "left", *options])[0], 0)
            self.assertEqual(self._run(["fork", str(checkpoint), "--output", str(right), "--name", "right", *options])[0], 0)
            left_data = left / "data.json"
            left_data.write_text('{"count": 1}\n', encoding="utf-8")
            self.assertEqual(json.loads(left_data.read_text())["count"], 1)
            self.assertEqual(json.loads((right / "data.json").read_text())["count"], 0)
            self.assertEqual(json.loads((checkpoint / "data.json").read_text())["count"], 0)
            self.assertNotEqual(
                json.loads((left / "checkpoint.json").read_text())["branch_sha256"],
                json.loads((right / "checkpoint.json").read_text())["branch_sha256"],
            )

    def test_checkpoint_rejects_bad_parent_without_publishing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkpoint = root / "checkpoint"
            self.assertEqual(self._run(["checkpoint", str(EXAMPLE_STATE), "--output", str(checkpoint)])[0], 0)
            branch = root / "branch"
            code, _, error = self._run(["fork", str(checkpoint), "--output", str(branch), "--name", "b",
                                        "--seed", "1", "--parent-generation", "3"])
            self.assertEqual(code, 2)
            self.assertIn("generation", error)
            self.assertFalse(branch.exists())

    def test_goal_exploration_is_budgeted_deterministic_and_offline(self):
        first = explore.explore_fixture_file(EXAMPLE_FIXTURE, goal="Results", budget=8, seed=11)
        second = explore.explore_fixture_file(EXAMPLE_FIXTURE, goal="Results", budget=8, seed=11)
        self.assertEqual(first, second)
        self.assertEqual(first["status"], "passed")
        self.assertTrue(first["goal_reached"])
        self.assertEqual(first["path"], ["Home", "Search", "Results"])
        self.assertEqual(first["moves"], 2)
        self.assertFalse(first["live_backend"])
        self.assertEqual(first["network_calls"], 0)
        self.assertEqual(first["external_calls"], 0)

    def test_unreachable_goal_is_inconclusive_and_zero_budget_never_passes(self):
        payload = json.loads(EXAMPLE_FIXTURE.read_text(encoding="utf-8"))
        payload["screens"]["Hidden"] = []
        payload["allowed"]["Hidden"] = []
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "fixture.json"
            fixture.write_text(json.dumps(payload), encoding="utf-8")
            report = explore.explore_fixture_file(fixture, goal="Hidden", budget=8)
            self.assertEqual(report["status"], "inconclusive")
            self.assertFalse(report["goal_reached"])
            self.assertEqual(report["stop_reason"], "goal_unreachable")
            code, _, error = self._run(["explore", str(fixture), "--goal", "Hidden", "--budget", "0"])
            self.assertEqual(code, 1)
            self.assertEqual(error, "")

    def test_replay_reproduces_twice_and_minimizes_irrelevant_steps(self):
        result = explore.replay_failure(FAILURE, max_runs=32)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["command_status"], "passed")
        self.assertFalse(result["false_positive"])
        self.assertEqual(result["reproductions"], 2)
        self.assertEqual([step["id"] for step in result["flow"]["steps"]], ["enter", "submit", "original-failure"])
        self.assertFalse(result["live_backend"])
        self.assertEqual(result["network_calls"], 0)

    def test_replay_rejects_live_or_credential_inputs_and_live_cli_requires_fence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            live = root / "live.json"
            live.write_text(json.dumps({"environment": "android", "seed": 1, "flow": {"steps": []}}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "disposable mock"):
                explore.replay_failure(live)
            secret = root / "secret.json"
            secret.write_text(json.dumps({"environment": "disposable-mock", "seed": 1,
                                          "flow": {"steps": [{"id": "x", "op": "assert_visible",
                                                               "target": {"testId": "x"}}]},
                                          "value": "password=fixture-only"}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "credential"):
                explore.replay_failure(secret)
            code, value, error = self._run(["explore", str(EXAMPLE_FIXTURE), "--goal", "Results", "--budget", "1", "--live"])
            self.assertEqual(code, 2)
            self.assertIsNone(value)
            self.assertIn("--live requires", error)

    def test_repaired_fixture_does_not_reproduce_a_declared_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            case = json.loads(FAILURE.read_text())
            case["fixture"]["screens"]["Results"][1]["visible"] = True
            path = Path(directory) / "repaired.json"
            path.write_text(json.dumps(case))
            report = explore.replay_failure(path)
            self.assertEqual(report["reproductions"], 0)
            self.assertEqual(report["command_status"], "inconclusive")

    def test_replay_requires_an_observed_failure_declaration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            case = json.loads(FAILURE.read_text(encoding="utf-8"))
            case.pop("failure")
            missing = root / "missing.json"
            missing.write_text(json.dumps(case), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "observed failure"):
                explore.replay_failure(missing)
            case["failure"] = {"id": "original-failure", "category": "assertion", "observed": False}
            unobserved = root / "unobserved.json"
            unobserved.write_text(json.dumps(case), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "observed failure"):
                explore.replay_failure(unobserved)
            with self.assertRaisesRegex(ValueError, "observed failure"):
                explore.replay_failure(LEGACY_FAILURE)

    def test_screen_goal_does_not_match_same_named_control_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan, state, log, host, proof = self._live_plan_fixture(root)
            payload = json.loads(plan.read_text(encoding="utf-8"))
            payload["screens"]["Home"]["taps"]["Done"] = payload["screens"]["Home"]["taps"].pop("extra")
            plan.write_text(json.dumps(payload), encoding="utf-8")
            with mock.patch.dict("os.environ", {"FAKE_HOST_STATE": str(state), "FAKE_HOST_LOG": str(log)}, clear=False):
                report = explore.explore_live_plan(
                    plan, goal="Done", budget=0, **self._live_kwargs(host, proof)
                )
            self.assertEqual(report["goal_kind"], "screen")
            self.assertFalse(report["goal_reached"])
            self.assertEqual(report["status"], "inconclusive")

    def test_report_output_refuses_to_replace_existing_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "report.json"
            output.write_text("original\n", encoding="utf-8")
            code, value, error = self._run([
                "explore", str(EXAMPLE_FIXTURE), "--goal", "Results", "--budget", "8",
                "--output", str(output),
            ])
            self.assertEqual(code, 2)
            self.assertIsNone(value)
            self.assertIn("refusing to overwrite", error)
            self.assertEqual(output.read_text(encoding="utf-8"), "original\n")

    def test_live_adapter_path_requires_markers_and_preserves_live_evidence(self):
        class LiveAdapter:
            live_backend = True
            offline_only = False

            def __init__(self):
                self.screen = "Home"

            def observe(self):
                return {"screen": self.screen, "nodes": [
                    {"testId": "open", "visible": True, "enabled": True, "clickable": True}
                ] if self.screen == "Home" else []}

            def tap(self, test_id):
                if test_id != "open":
                    raise ValueError("unexpected target")
                self.screen = "Done"

            def back(self):
                raise ValueError("back is not part of the live contract")

        report = explore.explore_live(
            {"budget": 1, "allowed": {"Home": ["open"], "Done": []},
             "changed_screens": [], "allow_back": False},
            LiveAdapter(), goal="Done", seed=9,
        )
        self.assertTrue(report["goal_reached"])
        self.assertTrue(report["live_backend"])
        self.assertEqual(report["live_execution"], "performed")
        self.assertEqual(report["evidence_scope"], "owner_fenced_android")
        with self.assertRaisesRegex(ValueError, "explicit live adapter"):
            explore.explore_live({"budget": 0, "allowed": {"Home": []}}, object(), goal="Home")

    def _live_plan_fixture(self, root: Path) -> tuple[Path, Path, Path, Path, Path]:
        plan = {
            "schema": 1,
            "package": "com.example.fixture",
            "screens": {
                "Home": {"marker": "com.example.fixture:id/home",
                          "taps": {"go": "com.example.fixture:id/go",
                                   "extra": "com.example.fixture:id/extra"}},
                "Done": {"marker": "com.example.fixture:id/done", "taps": {}},
            },
            "changed_screens": ["Done"],
            "hints": {"Home": {"go": "Done"}},
        }
        plan_path = root / "plan.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        state = root / "state"
        state.write_text("Home", encoding="utf-8")
        log = root / "host.log"
        host = root / "fake-host.py"
        host.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, pathlib, sys\n"
            "log = pathlib.Path(os.environ['FAKE_HOST_LOG'])\n"
            "log.open('a', encoding='utf-8').write(' '.join(sys.argv[1:]) + '\\n')\n"
            "if os.environ.get('FAKE_HOST_FAIL') == '1': sys.exit(7)\n"
            "state = pathlib.Path(os.environ['FAKE_HOST_STATE'])\n"
            "args = sys.argv\n"
            "if '--tap' in args:\n"
            "    state.write_text('Done', encoding='utf-8')\n"
            "    print(json.dumps({'dispatch': {'outcome': 'accepted'}, 'settled': True}))\n"
            "else:\n"
            "    counter = pathlib.Path(str(state) + '.counter')\n"
            "    value = int(counter.read_text()) + 1 if counter.exists() else 1\n"
            "    counter.write_text(str(value), encoding='utf-8')\n"
            "    screen = state.read_text(encoding='utf-8')\n"
            "    marker = 'com.example.fixture:id/' + screen.lower()\n"
            "    nodes = [{'testId': marker, 'enabled': True, 'clickable': True, 'password': False}]\n"
            "    if screen == 'Home':\n"
            "        nodes.extend([{'testId': 'com.example.fixture:id/go', 'enabled': True, 'clickable': True, 'password': False}, {'testId': 'com.example.fixture:id/extra', 'enabled': True, 'clickable': True, 'password': False}])\n"
            "    print(json.dumps({'observation': '123e4567-e89b-42d3-a456-' + format(value, '012x'), 'truncated': False, 'nodes': nodes}))\n",
            encoding="utf-8",
        )
        host.chmod(0o700)
        proof = root / "proof"
        proof.write_text("fixture-proof", encoding="utf-8")
        return plan_path, state, log, host, proof

    def _live_kwargs(self, host, proof, **extra):
        return dict(ashnazg=host, session_id="a" * 32,
                    generation=1, owner_id="workflow-test", proof_file=proof, **extra)

    def _workflow_live_args(self, plan, host, proof, goal="Done", output=None):
        args = ["explore", str(plan), "--goal", goal, "--budget", "5", "--live",
                "--ashnazg", str(host), "--session-id", "a" * 32, "--generation", "1",
                "--owner-id", "workflow-test", "--proof-file", str(proof)]
        if output is not None:
            args.extend(["--output", str(output)])
        return args

    def test_live_plan_stops_before_dispatch_when_screen_or_control_goal_is_initially_visible(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan, state, log, host, proof = self._live_plan_fixture(root)
            with mock.patch.dict("os.environ", {"FAKE_HOST_STATE": str(state), "FAKE_HOST_LOG": str(log)}, clear=False):
                screen = explore.explore_live_plan(plan, goal="Home", budget=5,
                                                   **self._live_kwargs(host, proof))
            self.assertTrue(screen["goal_reached"])
            self.assertEqual(screen["moves"], 0)
            self.assertEqual(len(log.read_text().splitlines()), 1)
            self.assertNotIn("--tap", log.read_text())

            log.write_text("", encoding="utf-8")
            state.write_text("Home", encoding="utf-8")
            with mock.patch.dict("os.environ", {"FAKE_HOST_STATE": str(state), "FAKE_HOST_LOG": str(log)}, clear=False):
                control = explore.explore_live_plan(plan, goal="go", budget=5,
                                                    **self._live_kwargs(host, proof))
            self.assertTrue(control["goal_reached"])
            self.assertEqual(control["moves"], 0)
            self.assertNotIn("--tap", log.read_text())

    def test_live_plan_stops_after_goal_tap_and_does_not_try_additional_options(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan, state, log, host, proof = self._live_plan_fixture(root)
            with mock.patch.dict("os.environ", {"FAKE_HOST_STATE": str(state), "FAKE_HOST_LOG": str(log)}, clear=False):
                report = explore.explore_live_plan(plan, goal="Done", budget=5,
                                                   **self._live_kwargs(host, proof))
            self.assertTrue(report["goal_reached"])
            self.assertEqual(report["moves"], 1)
            lines = log.read_text().splitlines()
            taps = [line for line in lines if "--tap" in line]
            self.assertEqual(len(taps), 1)
            self.assertIn("com.example.fixture:id/go", taps[0])
            self.assertNotIn("com.example.fixture:id/extra", "\n".join(taps))

            state.write_text("Home", encoding="utf-8")
            log.write_text("", encoding="utf-8")
            with mock.patch.dict("os.environ", {"FAKE_HOST_STATE": str(state), "FAKE_HOST_LOG": str(log)}, clear=False):
                code, result, error = self._run(self._workflow_live_args(plan, host, proof))
            self.assertEqual((code, error), (0, ""))
            self.assertEqual(result["moves"], 1)
            self.assertTrue(result["goal_reached"])

    def test_live_plan_rejects_goal_and_output_before_host_dispatch_and_failed_host_is_inconclusive(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan, state, log, host, proof = self._live_plan_fixture(root)
            with mock.patch.dict("os.environ", {"FAKE_HOST_STATE": str(state), "FAKE_HOST_LOG": str(log)}, clear=False):
                with self.assertRaisesRegex(ValueError, "goal"):
                    explore.explore_live_plan(plan, goal="Missing", budget=5,
                                              **self._live_kwargs(host, proof))
            self.assertFalse(log.exists())

            output_link = root / "report.json"
            output_link.symlink_to(root / "missing-report.json")
            with mock.patch.dict("os.environ", {"FAKE_HOST_STATE": str(state), "FAKE_HOST_LOG": str(log)}, clear=False):
                code, value, error = self._run([
                    "explore", str(plan), "--goal", "Done", "--budget", "5", "--live",
                    "--ashnazg", str(host), "--session-id", "a" * 32, "--generation", "1",
                    "--owner-id", "workflow-test", "--proof-file", str(proof),
                    "--output", str(output_link),
                ])
            self.assertEqual(code, 2)
            self.assertIsNone(value)
            self.assertIn("symlink", error)
            self.assertFalse(log.exists())

            log.write_text("", encoding="utf-8")
            with mock.patch.dict("os.environ", {"FAKE_HOST_STATE": str(state), "FAKE_HOST_LOG": str(log),
                                                 "FAKE_HOST_FAIL": "1"}, clear=False):
                report = explore.explore_live_plan(plan, goal="Done", budget=5,
                                                   **self._live_kwargs(host, proof))
            self.assertEqual(report["status"], "inconclusive")
            self.assertFalse(report["goal_reached"])
            self.assertEqual(report["stop_reason"], "observation_failed")
            with mock.patch.dict("os.environ", {"FAKE_HOST_STATE": str(state), "FAKE_HOST_LOG": str(log),
                                                 "FAKE_HOST_FAIL": "1"}, clear=False):
                code, result, error = self._run(self._workflow_live_args(plan, host, proof))
            self.assertEqual(code, 1)
            self.assertEqual(error, "")
            self.assertEqual(result["status"], "inconclusive")

    def test_acceptance_corpus_reproduction_and_goal_catch_rates(self):
        """Keep the requested quality gates executable on synthetic inputs."""
        reproducible = 0
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = json.loads(FAILURE.read_text(encoding="utf-8"))
            for index in range(20):
                case = json.loads(json.dumps(original))
                case["seed"] = index
                path = root / f"failure-{index}.json"
                path.write_text(json.dumps(case), encoding="utf-8")
                result = explore.replay_failure(path, max_runs=16)
                reproducible += int(result.get("reproductions") == 2 and result.get("false_positive") is False)
        self.assertGreaterEqual(reproducible / 20, 0.95)

        payload = json.loads(EXAMPLE_FIXTURE.read_text(encoding="utf-8"))
        planted = [
            (payload, "Results", True),
            ({**payload, "screens": {**payload["screens"], "Unused": []},
              "allowed": {**payload["allowed"], "Unused": []}}, "Results", True),
            ({**payload, "hints": {"Home": {"open-help": "Help"}}}, "Results", True),
            ({**payload, "screens": {"Home": payload["screens"]["Home"], "Search": payload["screens"]["Search"],
                                      "Results": payload["screens"]["Results"], "Help": payload["screens"]["Help"]}},
             "show-results", True),
            (payload, "Search", True),
            ({**payload, "screens": {**payload["screens"], "Broken": []},
              "allowed": {**payload["allowed"], "Broken": []}}, "Broken", False),
        ]
        caught = 0
        false_positives = 0
        for fixture, goal, expected in planted:
            report = explore._goal_report(fixture, goal, budget=8, seed=3)
            caught += int(report["goal_reached"] == expected)
            false_positives += int(not expected and report["goal_reached"])
        self.assertGreaterEqual(caught / len(planted), 0.80)
        self.assertEqual(false_positives, 0)


if __name__ == "__main__":
    unittest.main()
