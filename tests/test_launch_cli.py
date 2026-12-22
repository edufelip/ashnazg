"""Drive the packaged run command from a directory with no Ashnazg sources."""
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
import zipfile

from scripts.suite_io import encode, sha

ROOT = Path(__file__).resolve().parents[1]


class LaunchCliTests(unittest.TestCase):
    def setUp(self):
        self.binary = Path(os.environ.get("ASHNAZG_BIN", ROOT / "target/debug/ashnazg")).resolve()
        if not self.binary.is_file():
            self.skipTest("compile the CLI to test the embedded runner")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = dict(os.environ, HOME=tmp.name, ASHNAZG_STATE_ROOT=str(self.root / "state"),
                        ASHNAZG_ADB=str(self.root / "no-adb"))
        suite = self.root / "flows"
        suite.mkdir()
        self.flow = suite / "example.json"
        self.flow.write_bytes((ROOT / "examples/suites/eight/increment.json").read_bytes())
        self.request = dict(schema=1, backend="adb", suite="flows", api=35, abi="x86_64",
                            requires=["ui.tree", "ui.tap"],
                            app=self.fixture("fixture"), agent=self.fixture("agent"))

    def fixture(self, name):
        # Keep offsets fixed in the fixture's binary XML string pool.
        def entry(package):
            return struct.pack("<H", len(package)) + package.encode("utf-16-le") + b"\0\0"
        source = (ROOT / "rust-tests/fixtures/apk-manifests/native.axml").read_bytes()
        original = entry("dev.ashnazg.fixture")
        package = "dev.ashnazg." + name
        self.assertEqual(source.count(original), 1)
        manifest = source.replace(original, entry(package).ljust(len(original), b"\0"))
        path = self.root / (name + ".apk")
        with zipfile.ZipFile(path, "x") as archive:
            archive.writestr("AndroidManifest.xml", manifest)
        return dict(path=path.name, package=package, sha256=sha(path.read_bytes()))

    def launch(self, executing=False, hold=False, expected=0):
        (self.root / "request.json").write_bytes(encode(self.request))
        args = ["--execute" if executing else "--plan", "request.json"]
        if hold:
            args.append("--hold-ready")
        if executing:
            # Even with all dependencies installed, refuse before admission.
            args += ["--serial", "emulator-5590", "--output", "flows"]
        result = subprocess.run([self.binary, "run", *args], cwd=self.root, env=self.env,
                                input="", timeout=15, capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, result.stderr)
        self.assertFalse((self.root / "state").exists())
        self.assertFalse((self.root / ".ashnazg-admission").exists())
        return json.loads(result.stdout)

    def assert_preflight_refusal(self, *, hold=False):
        # The CLI uses isolated python3 from PATH, which can have different
        # packages from the test process. Pixel support is checked before output.
        probe = subprocess.run(
            ["python3", "-I", "-B", "-c",
             "try:\n    from PIL import Image\nexcept ImportError:\n    raise SystemExit(2)"],
            cwd=self.root, env=self.env, timeout=15, capture_output=True, text=True)
        self.assertIn(probe.returncode, (0, 2), probe.stderr)
        reason = "FileExistsError" if probe.returncode == 0 else "PillowRequired"
        result = self.launch(executing=True, hold=hold, expected=2)
        self.assertEqual(result, {"status": "blocked", "reason": reason})
        self.assertEqual(list(self.flow.parent.iterdir()), [self.flow])

    def test_only_explicit_adb_can_reach_live_preflight(self):
        plan = self.launch()
        self.assertTrue(plan["eligible_for_launch"])
        self.assertTrue(plan["requires_live_preflight"])
        self.assertEqual(plan["backend"], "adb")
        self.assertIsNone(plan["endpoints"])
        self.assert_preflight_refusal()
        for backend in ("google-apksim", "aglose-apksim", "auto", "redroid"):
            self.request["backend"] = backend
            self.assertFalse(self.launch(expected=2)["eligible_for_launch"])
            blocked = self.launch(executing=True, expected=2)
            self.assertIn("live_execution_gate_required", blocked["reasons"])
            self.assertFalse(blocked["eligible_for_launch"])

    def test_held_launch_needs_the_matching_plan_and_preserves_stdin(self):
        held = self.launch(hold=True)
        self.assertNotEqual(held["workload_sha256"], self.launch()["workload_sha256"])
        refusal = self.launch(True, True, 2)
        self.assertIn("held_launch_requires_workload_sha256", refusal["reasons"])
        self.request["workload_sha256"] = held["workload_sha256"]
        self.assert_preflight_refusal(hold=True)
        self.flow.write_bytes(self.flow.read_bytes().replace(b"Count: 1", b"Count: 2"))
        self.assertFalse(self.launch(True, True, 2)["eligible_for_launch"])

    def test_mismatched_input_pins_block_before_admission(self):
        self.request["agent"]["sha256"] = "a" * 64
        self.request["app"]["sha256"] = "b" * 64
        result = self.launch(True, expected=2)
        self.assertEqual(set(result["reasons"]), {"agent_identity_mismatch", "app_identity_mismatch"})
