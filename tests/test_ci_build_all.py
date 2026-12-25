import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "ci_build_all.sh"


class CiBuildAllTest(unittest.TestCase):
    def run_script(self, *args, cargo=0, gradle=0, fail_on=""):
        with tempfile.TemporaryDirectory() as directory:
            calls = Path(directory) / "calls"
            for name, body in {
                "cargo": f'echo "cargo $*" >> "{calls}"; echo cargo-output; exit {cargo}',
                "python3": f'echo "gradle $*" >> "{calls}"; '
                           f'case "$*" in *"{fail_on}"*) exit {gradle};; esac',
            }.items():
                tool = Path(directory) / name
                tool.write_text(f"#!/bin/sh\n{body}\n")
                tool.chmod(0o755)
            result = subprocess.run(
                [str(SCRIPT), *args], cwd=ROOT, text=True, capture_output=True, timeout=30,
                env={**os.environ, "PATH": f"{directory}{os.pathsep}{os.environ['PATH']}"})
            return result, calls.read_text() if calls.exists() else ""

    def test_builds_host_agent_and_fixtures(self):
        result, calls = self.run_script("test", "lint", "assembleDebug")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("cargo build --release --locked", calls)
        self.assertIn("--workdir agent-android -- test lint assembleDebug", calls)
        self.assertIn(":reactnative:assembleDebug -PreactNativeArchitectures=x86_64", calls)

    def test_any_failed_build_fails_the_step_and_shows_the_cargo_log(self):
        for failure in ({"cargo": 101}, {"gradle": 1, "fail_on": "agent-android"},
                        {"gradle": 1, "fail_on": "fixtures"}):
            with self.subTest(failure):
                result, _ = self.run_script("assembleDebug", **failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("cargo-output", result.stdout)

    def test_requires_a_gradle_task(self):
        result, calls = self.run_script()
        self.assertEqual((result.returncode, calls), (2, ""))


if __name__ == "__main__":
    unittest.main()
