from __future__ import annotations

import contextlib
import copy
import io
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import shared_preflight


REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples" / "ci"


class RecordingAdapter:
    def __init__(
        self,
        facts: dict | None = None,
        *,
        offline_only: bool = True,
        fail_on: str | None = None,
        close_result=True,
    ) -> None:
        self.offline_only = offline_only
        self.facts = copy.deepcopy(facts if facts is not None else {})
        self.fail_on = fail_on
        self.close_result = close_result
        self.calls: list[tuple] = []
        self.build_calls = 0
        self.host_mutations = 0
        self.closed_workspaces: list[str] = []
        self.unrelated_sentinel = {"owner": "other-job", "alive": True}

    def setup_workspace(self, run_id: str) -> dict:
        self.calls.append(("setup_workspace", run_id))
        if self.fail_on == "setup_workspace":
            raise RuntimeError("setup boom")
        return {"workspace_id": f"ws-{run_id}", "run_id": run_id}

    def probe_runner(self, profile_id: str, requirements: dict, workspace: dict) -> dict:
        self.calls.append(("probe_runner", profile_id, workspace["workspace_id"]))
        if self.fail_on == "probe_runner":
            raise RuntimeError("probe boom")
        return copy.deepcopy(self.facts)

    def run_build(self, profile_id: str, workspace: dict) -> dict:
        self.calls.append(("run_build", profile_id, workspace["workspace_id"]))
        if self.fail_on == "run_build":
            raise RuntimeError("build boom")
        self.build_calls += 1
        return {"profile_id": profile_id, "status": "ok"}

    def close_workspace(self, workspace: dict) -> bool:
        ws_id = workspace.get("workspace_id", "unknown")
        self.calls.append(("close_workspace", ws_id))
        if self.fail_on == "close_workspace":
            raise RuntimeError("close boom")
        if self.close_result is True:
            self.closed_workspaces.append(ws_id)
        return self.close_result


class SharedPreflightTests(unittest.TestCase):
    def _worked_request(self, *, dry_run: bool = True) -> dict:
        return {
            "schema": 1,
            "run_id": "run-worked-001",
            "dry_run": dry_run,
            "profiles": {
                "alpha": {"requires_binder": True, "private_ports": [5555]},
                "beta": {"requires_binder": True, "private_ports": [5557]},
                "gamma": {"requires_binder": False, "private_ports": [5559]},
            },
            "triggers": {"push": {"branches": ["develop"]}},
        }

    def test_worked_example_blocks_only_binder_profiles_with_zero_builds(self):
        request = self._worked_request(dry_run=True)
        original = copy.deepcopy(request)
        adapter = RecordingAdapter({"binder": False, "ports_in_use": []})

        report = shared_preflight.run(request, adapter)

        self.assertEqual(report["schema"], 1)
        self.assertEqual(report["run_id"], "run-worked-001")
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["live_execution"], "not_performed")
        self.assertEqual(report["blocked"], ["alpha", "beta"])
        self.assertEqual(report["ready"], ["gamma"])
        self.assertEqual(report["unknown"], [])
        self.assertEqual(report["outcome"], "blocked")
        self.assertEqual(report["exit_code"], 1)
        self.assertEqual(report["build_calls"], 0)
        self.assertEqual(adapter.build_calls, 0)
        self.assertEqual(report["host_mutations"], 0)
        self.assertEqual(adapter.host_mutations, 0)
        self.assertTrue(report["triggers_unchanged"])
        self.assertEqual(report["cleanup"], "ok")
        self.assertEqual(request, original)
        self.assertEqual(adapter.closed_workspaces, ["ws-run-worked-001"])

    def test_missing_binder_and_port_conflict_block_before_build(self):
        request = self._worked_request(dry_run=False)
        original = copy.deepcopy(request)
        adapter = RecordingAdapter({"binder": False, "ports_in_use": [5559]})

        report = shared_preflight.run(request, adapter)

        self.assertEqual(report["blocked"], ["alpha", "beta", "gamma"])
        self.assertEqual(report["ready"], [])
        self.assertEqual(report["build_calls"], 0)
        self.assertEqual(adapter.build_calls, 0)
        self.assertEqual(report["host_mutations"], 0)
        self.assertTrue(report["triggers_unchanged"])
        self.assertEqual(request, original)
        self.assertIn("binder_unavailable", report["profiles"]["alpha"]["reasons"])
        self.assertIn("port_conflict", report["profiles"]["gamma"]["reasons"])
        self.assertNotIn("binder_unavailable", report["profiles"]["gamma"]["reasons"])

    def test_non_dry_run_builds_only_ready_profiles(self):
        request = self._worked_request(dry_run=False)
        adapter = RecordingAdapter({"binder": False, "ports_in_use": []})

        report = shared_preflight.run(request, adapter)

        self.assertEqual(report["blocked"], ["alpha", "beta"])
        self.assertEqual(report["ready"], ["gamma"])
        self.assertEqual(report["build_calls"], 1)
        self.assertEqual(adapter.build_calls, 1)
        build_calls = [c for c in adapter.calls if c[0] == "run_build"]
        self.assertEqual(build_calls, [("run_build", "gamma", "ws-run-worked-001")])

    def test_unknown_facts_do_not_block_or_build(self):
        request = {
            "schema": 1,
            "run_id": "run-unknown-001",
            "dry_run": False,
            "profiles": {
                "binder_job": {"requires_binder": True, "private_ports": [5555]},
                "plain_job": {"requires_binder": False},
            },
        }
        adapter = RecordingAdapter({})

        report = shared_preflight.run(request, adapter)

        self.assertEqual(report["blocked"], [])
        self.assertEqual(report["unknown"], ["binder_job"])
        self.assertEqual(report["ready"], ["plain_job"])
        self.assertEqual(report["outcome"], "unknown")
        self.assertEqual(report["exit_code"], 1)
        self.assertIn("binder_unknown", report["profiles"]["binder_job"]["reasons"])
        self.assertIn("port_probe_unavailable", report["profiles"]["binder_job"]["reasons"])
        self.assertEqual(
            [c for c in adapter.calls if c[0] == "run_build"],
            [("run_build", "plain_job", "ws-run-unknown-001")],
        )

    def test_duplicate_private_port_within_profile_is_conflict(self):
        request = {
            "schema": 1,
            "run_id": "run-dup-port",
            "dry_run": True,
            "profiles": {
                "svc": {"private_ports": [5555, 5555]},
            },
        }
        adapter = RecordingAdapter({"ports_in_use": []})

        report = shared_preflight.run(request, adapter)

        self.assertEqual(report["blocked"], ["svc"])
        self.assertIn("port_conflict", report["profiles"]["svc"]["reasons"])

    def test_cross_profile_private_port_collision_blocks_both_profiles(self):
        request = {
            "schema": 1,
            "run_id": "run-cross-port",
            "dry_run": False,
            "profiles": {
                "alpha": {"private_ports": [5555]},
                "beta": {"private_ports": [5555]},
            },
        }
        adapter = RecordingAdapter({"ports_in_use": []})

        report = shared_preflight.run(request, adapter)

        self.assertEqual(report["blocked"], ["alpha", "beta"])
        self.assertEqual(report["ready"], [])
        self.assertEqual(report["build_calls"], 0)
        self.assertEqual(adapter.build_calls, 0)
        self.assertIn("port_conflict", report["profiles"]["alpha"]["reasons"])
        self.assertIn("port_conflict", report["profiles"]["beta"]["reasons"])

    def test_cli_rejects_symlink_and_oversized_json_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            secret = "CLI_FILE_SECRET_SENTINEL_98765"
            target = tmp_path / "target.json"
            target.write_text(
                json.dumps({
                    "schema": 1,
                    "run_id": "r1",
                    "dry_run": True,
                    "profiles": {"a": {}},
                    "triggers": {"note": secret},
                }),
                encoding="utf-8",
            )
            link = tmp_path / "link.json"
            link.symlink_to(target)

            stderr_link = io.StringIO()
            with contextlib.redirect_stderr(stderr_link):
                rc_link = shared_preflight.main([str(link)])
            self.assertEqual(rc_link, 2)
            self.assertNotIn(secret, stderr_link.getvalue())

            oversized = tmp_path / "oversized.json"
            payload = (
                '{"schema": 1, "run_id": "r1", "dry_run": true, "profiles": {"a": {}}, '
                f'"triggers": {{"note": "{secret}", "pad": "'
                + ("x" * (1024 * 1024))
                + '"}}'
            )
            oversized.write_text(payload, encoding="utf-8")

            stderr_big = io.StringIO()
            with contextlib.redirect_stderr(stderr_big):
                rc_big = shared_preflight.main([str(oversized)])
            self.assertEqual(rc_big, 2)
            self.assertNotIn(secret, stderr_big.getvalue())

    def test_project_independence_renamed_jobs_and_backend_requirements(self):
        request = {
            "schema": 1,
            "run_id": "run-renamed-001",
            "dry_run": True,
            "profiles": {
                "android_smoke": {
                    "architecture": "x86_64",
                    "compiler": "clang-18",
                    "supervisor_revision": "rev-a",
                    "requires_binder": True,
                    "requires_docker": True,
                    "private_ports": [6001],
                },
                "ios_ui": {
                    "architecture": "arm64",
                    "compiler": "swift-6",
                    "supervisor_revision": "rev-a",
                    "requires_binder": False,
                    "requires_docker": False,
                    "private_ports": [6002],
                },
                "web_lint": {
                    "architecture": "x86_64",
                    "requires_binder": False,
                    "requires_docker": True,
                },
            },
        }
        adapter = RecordingAdapter({
            "architecture": "x86_64",
            "compiler": "gcc-13",
            "supervisor_revision": "rev-b",
            "binder": True,
            "docker": False,
            "ports_in_use": [],
        })

        report = shared_preflight.run(request, adapter)

        self.assertEqual(report["blocked"], ["android_smoke", "ios_ui", "web_lint"])
        self.assertEqual(
            report["profiles"]["android_smoke"]["reasons"],
            ["compiler_mismatch", "docker_unavailable", "supervisor_revision_mismatch"],
        )
        self.assertEqual(
            report["profiles"]["ios_ui"]["reasons"],
            ["architecture_mismatch", "compiler_mismatch", "supervisor_revision_mismatch"],
        )
        self.assertEqual(report["profiles"]["web_lint"]["reasons"], ["docker_unavailable"])

    def test_green_and_broken_consumer_fixtures_from_examples(self):
        alpha = json.loads((EXAMPLES_DIR / "preflight-alpha.json").read_text(encoding="utf-8"))
        beta = json.loads((EXAMPLES_DIR / "preflight-beta.json").read_text(encoding="utf-8"))
        gamma = json.loads((EXAMPLES_DIR / "preflight-gamma.json").read_text(encoding="utf-8"))
        worked = json.loads((EXAMPLES_DIR / "preflight-worked.json").read_text(encoding="utf-8"))

        self.assertIn("alpha", alpha["profiles"])
        self.assertTrue(alpha["profiles"]["alpha"]["requires_binder"])
        self.assertIn("beta", beta["profiles"])
        self.assertTrue(beta["profiles"]["beta"]["requires_binder"])
        self.assertIn("gamma", gamma["profiles"])
        self.assertFalse(gamma["profiles"]["gamma"]["requires_binder"])
        self.assertEqual(sorted(worked["profiles"]), ["alpha", "beta", "gamma"])

        with tempfile.TemporaryDirectory() as tmp:
            facts_green = Path(tmp) / "green-facts.json"
            facts_broken = Path(tmp) / "broken-facts.json"
            facts_green.write_text(json.dumps({"binder": True, "ports_in_use": []}), encoding="utf-8")
            facts_broken.write_text(json.dumps({"binder": False, "ports_in_use": [5559]}), encoding="utf-8")

            stdout_green = io.StringIO()
            with contextlib.redirect_stdout(stdout_green):
                rc_green = shared_preflight.main([
                    str(EXAMPLES_DIR / "preflight-alpha.json"),
                    str(EXAMPLES_DIR / "preflight-beta.json"),
                    str(EXAMPLES_DIR / "preflight-gamma.json"),
                    "--facts", str(facts_green),
                    "--dry-run",
                ])
            self.assertEqual(rc_green, 0)
            green_report = json.loads(stdout_green.getvalue())
            self.assertEqual(green_report["ready"], ["alpha", "beta", "gamma"])
            self.assertEqual(green_report["build_calls"], 0)

            stdout_broken = io.StringIO()
            with contextlib.redirect_stdout(stdout_broken):
                rc_broken = shared_preflight.main([
                    str(EXAMPLES_DIR / "preflight-worked.json"),
                    "--facts", str(facts_broken),
                    "--dry-run",
                ])
            self.assertEqual(rc_broken, 1)
            broken_report = json.loads(stdout_broken.getvalue())
            self.assertEqual(broken_report["blocked"], ["alpha", "beta", "gamma"])
            self.assertEqual(broken_report["build_calls"], 0)

    def test_adapter_failure_after_setup_preserves_reason_and_cleans_only_own_workspace(self):
        request = self._worked_request(dry_run=True)
        adapter = RecordingAdapter({"binder": False, "ports_in_use": []}, fail_on="probe_runner")

        report = shared_preflight.run(request, adapter)

        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "adapter_error")
        self.assertEqual(report["exit_code"], 1)
        self.assertEqual(report["cleanup"], "ok")
        self.assertEqual(report["build_calls"], 0)
        self.assertEqual(
            adapter.calls,
            [
                ("setup_workspace", "run-worked-001"),
                ("probe_runner", "alpha", "ws-run-worked-001"),
                ("close_workspace", "ws-run-worked-001"),
            ],
        )
        self.assertEqual(adapter.closed_workspaces, ["ws-run-worked-001"])
        self.assertTrue(adapter.unrelated_sentinel["alive"])

    def test_non_bool_close_workspace_marks_cleanup_failed_without_masking_error(self):
        request = {
            "schema": 1,
            "run_id": "run-close-nonbool",
            "dry_run": True,
            "profiles": {"gamma": {"requires_binder": False}},
        }
        adapter_ok = RecordingAdapter({}, close_result="yes")
        report_ok = shared_preflight.run(request, adapter_ok)
        self.assertEqual(report_ok["cleanup"], "failed")
        self.assertEqual(report_ok["outcome"], "failed")
        self.assertEqual(report_ok["reason"], "cleanup_failed")
        self.assertEqual(report_ok["exit_code"], 1)

        adapter_err = RecordingAdapter({}, fail_on="probe_runner", close_result=1)
        report_err = shared_preflight.run(request, adapter_err)
        self.assertEqual(report_err["cleanup"], "failed")
        self.assertEqual(report_err["outcome"], "failed")
        self.assertEqual(report_err["reason"], "adapter_error")

    def test_live_and_offline_guardrails(self):
        request = self._worked_request(dry_run=True)
        offline_adapter = RecordingAdapter({}, offline_only=True)
        live_adapter = RecordingAdapter({}, offline_only=False)

        with self.assertRaises(ValueError):
            shared_preflight.run(request, live_adapter, live=False)
        with self.assertRaises(ValueError):
            shared_preflight.run(request, offline_adapter, live=True)
        with self.assertRaises(ValueError):
            shared_preflight.run(request, live_adapter, live=True)

        live_request = dict(request, allow_live_execution=True)
        report = shared_preflight.run(live_request, live_adapter, live=True)
        self.assertEqual(report["live_execution"], "performed")
        self.assertEqual(offline_adapter.calls, [])

    def test_strict_validation_and_secret_non_leakage(self):
        adapter = RecordingAdapter({})

        bad_requests = [
            {"schema": True, "run_id": "r1", "dry_run": True, "profiles": {"a": {}}},
            {"schema": 1, "run_id": "r1", "dry_run": "yes", "profiles": {"a": {}}},
            {"schema": 1, "run_id": "r1", "dry_run": True, "profiles": {}},
            {"schema": 1, "run_id": "r1", "dry_run": True, "profiles": {"a": {}}, "extra": 1},
            {"schema": 1, "run_id": "r1", "dry_run": True, "profiles": {"a": {"private_ports": [True]}}},
            {"schema": 1, "run_id": "r1", "dry_run": True, "profiles": {"a": {"private_ports": [70000]}}},
            {
                "schema": 1,
                "run_id": "r1",
                "dry_run": True,
                "profiles": {"a": {}},
                "triggers": {"api_token": "SUPER_SECRET_VALUE_12345"},
            },
            {
                "schema": 1,
                "run_id": "r1",
                "dry_run": True,
                "profiles": {"a": {"compiler": "token=SUPER_SECRET_VALUE_12345"}},
            },
        ]
        for bad in bad_requests:
            with self.assertRaises(ValueError) as ctx:
                shared_preflight.run(bad, adapter)
            self.assertNotIn("SUPER_SECRET_VALUE_12345", str(ctx.exception))

        with tempfile.TemporaryDirectory() as tmp:
            bad_file = Path(tmp) / "bad.json"
            bad_file.write_text(
                json.dumps({
                    "schema": 1,
                    "run_id": "r1",
                    "dry_run": True,
                    "profiles": {"a": {}},
                    "triggers": {"env_secret": "ENV_LEAK_SENTINEL"},
                }),
                encoding="utf-8",
            )
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                rc = shared_preflight.main([str(bad_file)])
            self.assertEqual(rc, 2)
            self.assertNotIn("ENV_LEAK_SENTINEL", stderr.getvalue())

    def test_zero_network_and_zero_subprocess_determinism(self):
        request = self._worked_request(dry_run=True)
        adapter = shared_preflight.StaticPreflightAdapter({"binder": False, "ports_in_use": []})
        with patch.object(socket, "socket", side_effect=AssertionError("network forbidden")), \
             patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")):
            first = shared_preflight.run(request, adapter)
            second = shared_preflight.run(request, adapter)
        self.assertEqual(first, second)
        self.assertEqual(adapter.build_calls, 0)
        self.assertEqual(adapter.host_mutations, 0)


if __name__ == "__main__":
    unittest.main()
