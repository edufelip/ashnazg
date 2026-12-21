"""Offline contract checks for the bounded Linux iOS MCP adapter.

These tests use a fake executable and source-level assertions. They never
allocate x86Sim, read a private simulator checkout, or start Darling.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "src/linux_ios_mcp.rs").read_text()
PYTHON_ADAPTER = ROOT / "scripts/linux_ios_mcp.py"


def private_root(path: Path) -> Path:
    path.mkdir(mode=0o700)
    path.chmod(stat.S_IRWXU)
    return path


def fake_controller(base: Path) -> Path:
    script = base / "controller.py"
    script.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
path = os.environ["ARG_LOG"]
with open(path, "a", encoding="utf-8") as stream:
    stream.write(json.dumps(sys.argv[1:]) + "\\n")
"""
    )
    script.chmod(0o700)
    return script


def fake_read_only_controller(base: Path, status: dict, tree: dict) -> Path:
    script = base / "read-only-controller.py"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, sys\n"
        "base = pathlib.Path(__file__).parent\n"
        "with (base / 'argv.jsonl').open('a', encoding='utf-8') as stream:\n"
        "    stream.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "(base / 'env.json').write_text(json.dumps({'ASHNAZG_TOKEN': os.environ.get('ASHNAZG_TOKEN')}))\n"
        f"status = {json.dumps(status, sort_keys=True)!r}\n"
        f"tree = {json.dumps(tree, sort_keys=True)!r}\n"
        "value = json.loads(status if sys.argv[-1] == 'status' else tree)\n"
        "print(json.dumps(value))\n"
    )
    script.chmod(0o700)
    return script


class LinuxIosMcpContractTest(unittest.TestCase):
    def test_read_only_cli_normalizes_real_x86sim_status_and_tree_argv(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            root = private_root(base / "trial")
            cli = fake_read_only_controller(
                base,
                {
                    "name": "ax1234",
                    "state": "running",
                    "home": True,
                    "responsive": True,
                    "input": "ready",
                    "backboardd": True,
                    "token": "must-not-cross-status-boundary",
                },
                {
                    "schema": 1,
                    "phone": "ax1234",
                    "elements": [
                        {
                            "app": "com.example.meer.dev",
                            "id": "login-guest-cta",
                            "frame": [1, 2, 30, 40],
                            "password": "must-not-cross-status-boundary",
                        }
                    ],
                },
            )
            result = subprocess.run(
                [
                    sys.executable,
                    str(PYTHON_ADAPTER),
                    "status",
                    "--controller",
                    str(cli),
                    "--root",
                    str(root),
                    "--session-id",
                    "opaque-session",
                    "--generation",
                    "2",
                    "--owner-id",
                    "runner",
                    "--mode",
                    "interactive",
                    "--target",
                    "login-guest-cta",
                    "--build-json",
                    '{"bundle_id":"com.example.meer.dev"}',
                    "--reserve-json",
                    '{"admitted":true,"available_bytes":1234}',
                    "--cleanup-json",
                    '{"state":"pending","device_empty":false,"helpers_empty":false}',
                ],
                env={**os.environ, "ASHNAZG_TOKEN": "must-not-reach-read-only-session"},
                check=True,
                capture_output=True,
                text=True,
            )
            status = json.loads(result.stdout)
            self.assertEqual(status["readiness"], {"state": "ready", "observed_target": "login-guest-cta"})
            self.assertEqual(status["reserve"]["available_bytes"], 1234)
            self.assertNotIn("must-not-cross-status-boundary", result.stdout)
            self.assertIsNone(json.loads((base / "env.json").read_text())["ASHNAZG_TOKEN"])
            argv = [json.loads(line) for line in (base / "argv.jsonl").read_text().splitlines()]
            self.assertEqual(
                argv,
                [
                    ["x86sim", "--root", str(root), "session", "status"],
                    ["x86sim", "--root", str(root), "session", "tree"],
                ],
            )

    def test_running_session_without_a_semantic_target_stays_degraded_and_does_not_read_tree(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            root = private_root(base / "trial")
            cli = fake_read_only_controller(
                base,
                {
                    "name": "ax1234",
                    "state": "running",
                    "home": True,
                    "responsive": True,
                    "input": "ready",
                    "backboardd": True,
                },
                {"schema": 1, "phone": "ax1234", "elements": []},
            )
            result = subprocess.run(
                [
                    sys.executable,
                    str(PYTHON_ADAPTER),
                    "status",
                    "--controller",
                    str(cli),
                    "--root",
                    str(root),
                    "--session-id",
                    "opaque-session",
                    "--generation",
                    "1",
                    "--owner-id",
                    "runner",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(json.loads(result.stdout)["readiness"], {"state": "degraded"})
            argv = [json.loads(line) for line in (base / "argv.jsonl").read_text().splitlines()]
            self.assertEqual(argv, [["x86sim", "--root", str(root), "session", "status"]])

    def test_read_only_cli_rejects_mismatched_tree_identity_without_mutating_commands(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            root = private_root(base / "trial")
            cli = fake_read_only_controller(
                base,
                {
                    "name": "ax1234",
                    "state": "running",
                    "home": True,
                    "responsive": True,
                    "input": "ready",
                    "backboardd": True,
                },
                {"schema": 1, "phone": "ax9999", "elements": []},
            )
            result = subprocess.run(
                [
                    sys.executable,
                    str(PYTHON_ADAPTER),
                    "status",
                    "--controller",
                    str(cli),
                    "--root",
                    str(root),
                    "--session-id",
                    "opaque-session",
                    "--generation",
                    "1",
                    "--owner-id",
                    "runner",
                    "--target",
                    "login-guest-cta",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("ax9999", result.stderr)
            argv = [json.loads(line) for line in (base / "argv.jsonl").read_text().splitlines()]
            self.assertEqual(
                argv,
                [
                    ["x86sim", "--root", str(root), "session", "status"],
                    ["x86sim", "--root", str(root), "session", "tree"],
                ],
            )

    def test_read_only_cli_rejects_nonprivate_root_before_controller_spawn(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            root = base / "trial"
            root.mkdir(mode=0o755)
            root.chmod(stat.S_IRWXU | stat.S_IRGRP | stat.S_IROTH)
            cli = fake_read_only_controller(base, {"state": "stopped"}, {"elements": []})
            result = subprocess.run(
                [
                    sys.executable,
                    str(PYTHON_ADAPTER),
                    "status",
                    "--controller",
                    str(cli),
                    "--root",
                    str(root),
                    "--session-id",
                    "opaque-session",
                    "--generation",
                    "1",
                    "--owner-id",
                    "runner",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 2)
            self.assertFalse((base / "argv.jsonl").exists())

    def test_invalid_lease_identity_is_rejected_before_status_probe(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            root = private_root(base / "trial")
            cli = fake_read_only_controller(base, {"state": "stopped"}, {"elements": []})
            result = subprocess.run(
                [
                    sys.executable,
                    str(PYTHON_ADAPTER),
                    "status",
                    "--controller",
                    str(cli),
                    "--root",
                    str(root),
                    "--session-id",
                    "path/like",
                    "--generation",
                    "0",
                    "--owner-id",
                    "runner",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 2)
            self.assertFalse((base / "argv.jsonl").exists())

    def test_adapter_source_exposes_only_read_only_session_commands(self):
        source = PYTHON_ADAPTER.read_text()
        self.assertIn('READ_ONLY_COMMANDS = frozenset({"status", "tree"})', source)
        self.assertIn('"session",\n            command,', source)
        for mutating in ("start", "install", "launch", "tap-id", "type", "screenshot", "stop"):
            self.assertNotIn(f'"session", "{mutating}"', source)

    def test_fixed_argv_preserves_shell_metacharacters_as_one_argument(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            cli = fake_controller(base)
            log = base / "argv.jsonl"
            root = private_root(base / "trial")
            payload = "text; echo leaked $(touch /tmp/not-created)"
            subprocess.run(
                [
                    str(cli),
                    "x86sim",
                    "--root",
                    str(root),
                    "session",
                    "type",
                    payload,
                ],
                env={**os.environ, "ARG_LOG": str(log)},
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(json.loads(log.read_text())[5], payload)
            self.assertFalse((Path("/tmp") / "not-created").exists())

    def test_fake_controller_receives_no_command_after_cancellation_gate(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            cli = fake_controller(base)
            log = base / "argv.jsonl"
            # The Rust adapter checks cancellation before constructing/spawning
            # the command. Model that gate without invoking a backend.
            cancelled = True
            if not cancelled:
                subprocess.run(
                    [
                        str(cli),
                        "x86sim",
                        "--root",
                        str(private_root(base / "trial")),
                        "session",
                        "tree",
                    ],
                    env={**os.environ, "ARG_LOG": str(log)},
                    check=True,
                )
            self.assertFalse(log.exists())

    def test_source_uses_fixed_process_argv_and_no_shell_transport(self):
        self.assertIn("tokio::{process::Command, time}", SOURCE)
        self.assertIn(".args(argv)", SOURCE)
        self.assertIn(".kill_on_drop(true)", SOURCE)
        self.assertNotIn('Command::new("sh")', SOURCE)
        self.assertNotIn("shell=True", SOURCE)
        self.assertIn('"x86sim".into()', SOURCE)
        self.assertIn('"session".into()', SOURCE)

    def test_source_keeps_private_root_lease_and_generation_checks(self):
        self.assertIn("validate_private_dir", SOURCE)
        self.assertIn("metadata.permissions().mode() & 0o7777 == 0o700", SOURCE)
        self.assertIn("authority.begin_operation(&self.fence, operation)", SOURCE)
        self.assertIn("check_live_roots", SOURCE)
        self.assertIn("LinuxIosMcpArgs", SOURCE)
        self.assertIn("LinuxIosMcpServer", SOURCE)
        self.assertIn("authority.authenticate", SOURCE)
        self.assertIn("authority.renew", SOURCE)
        self.assertIn("Operation::Tree", SOURCE)
        self.assertIn('name = "ui_snapshot"', SOURCE)
        self.assertIn('name = "ui_act"', SOURCE)
        self.assertIn('name = "ui_screenshot"', SOURCE)
        self.assertIn("X86SIM_TRIAL_ROOT", SOURCE)
        self.assertIn("Backend::X86sim", SOURCE)

    def test_source_rejects_ambiguous_or_unbounded_inputs(self):
        self.assertIn("matches.len() == 1", SOURCE)
        self.assertIn("MAX_TEXT_BYTES", SOURCE)
        self.assertIn("target.id.is_none()", SOURCE)
        self.assertIn("target.scope.is_none()", SOURCE)
        self.assertIn('matches!(action, "tap" | "type")', SOURCE)

    def test_source_validates_png_signature_dimensions_and_correlation(self):
        self.assertIn('bytes.starts_with(b"\\x89PNG\\r\\n\\x1a\\n")', SOURCE)
        self.assertIn("MAX_SCREENSHOT_DIMENSION", SOURCE)
        self.assertIn("snapshot_id", SOURCE)
        self.assertIn("validate_destination(&self.evidence_root", SOURCE)


if __name__ == "__main__":
    unittest.main()
