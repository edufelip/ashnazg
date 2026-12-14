import os
import subprocess
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).with_name("export-ios-js.sh")
HERMES_MAGIC = bytes.fromhex("c61fbc03c103191f")


class ExportIosJsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="export ios ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "source"
        self.output = self.root / "output"
        self.env = {
            **os.environ,
            "APP_VARIANT": "prod",
            "EXPO_PUBLIC_ENV": "prod",
            "EXPO_NO_DOTENV": "0",
            "EXPO_PUBLIC_FIREBASE_EMULATOR_HOST": "production.invalid",
            "EXPO_PUBLIC_TEST_SECRET": "caller-secret",
            "NODE_OPTIONS": "--invalid-test-option",
        }

    def run_export(self, profile):
        return subprocess.run(
            ["bash", SCRIPT, profile, self.repo, self.output],
            env=self.env,
            capture_output=True,
            text=True,
        )

    def test_rejects_unsupported_profile(self):
        result = self.run_export("production")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unsupported profile", result.stderr)
        self.assertFalse(self.output.exists())

    def test_rejects_existing_destination(self):
        self.repo.mkdir()
        for name in ("directory", "file", "dangling link"):
            with self.subTest(name=name):
                self.output = self.root / name
                if name == "directory":
                    self.output.mkdir()
                    sentinel = self.output / "main.jsbundle"
                    sentinel.write_text("original")
                elif name == "file":
                    self.output.write_text("original")
                else:
                    self.output.symlink_to(self.root / "missing")
                result = self.run_export("mychampions")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("destination already exists", result.stderr)
                if name == "directory":
                    self.assertEqual(sentinel.read_text(), "original")
                elif name == "file":
                    self.assertEqual(self.output.read_text(), "original")
                else:
                    self.assertTrue(self.output.is_symlink())

    def test_export_uses_only_dev_env_and_installed_compiler(self):
        for profile, app_path, emulator in (
            ("mychampions", "apps/mobile", None),
            ("housegains", "apps/mobile", None),
            ("comradia", "apps/mobile", "127.0.0.1"),
            ("easypolitics", "prototype", None),
        ):
            with self.subTest(profile=profile):
                self.repo = self.root / profile
                self.output = self.root / f"{profile} output"
                self.make_toolchain(app_path, emulator)
                result = self.run_export(profile)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((self.output / "main.jsbundle").read_bytes(), HERMES_MAGIC)
                self.assertEqual((self.output / "assets" / "fixture").read_text(), "asset")
                self.assertFalse((self.output / ".scratch").exists())

    def test_rejects_destination_inside_source_via_symlink(self):
        self.repo.mkdir()
        alias = self.root / "source alias"
        alias.symlink_to(self.repo, target_is_directory=True)
        self.output = alias / "export"
        result = self.run_export("mychampions")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("outside the source repository", result.stderr)
        self.assertFalse(self.output.exists())

    def test_failed_export_removes_partial_destination(self):
        self.make_toolchain("apps/mobile", None, fail=True)
        result = self.run_export("mychampions")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fixture export failure", result.stderr)
        self.assertFalse(self.output.exists())

    def make_toolchain(self, app_path, emulator, fail=False):
        modules = self.repo / app_path / "node_modules"
        cli = modules / "expo/bin/cli.js"
        cli.parent.mkdir(parents=True)
        cli.write_text(
            """
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const args = process.argv.slice(2);
assert.deepEqual(args.slice(0, 8), [
  'export:embed', '--platform', 'ios', '--dev', 'false',
  '--max-workers', '2', '--bundle-output',
]);
assert.equal(args[9], '--assets-dest');
assert.equal(args.length, 11);
assert.equal(process.env.APP_VARIANT, 'dev');
assert.equal(process.env.EXPO_PUBLIC_ENV, 'dev');
assert.equal(process.env.EXPO_NO_DOTENV, '1');
assert.equal(process.env.EXPO_PUBLIC_TEST_SECRET, undefined);
assert.equal(process.env.NODE_OPTIONS, undefined);
"""
            + f"assert.equal(process.env.EXPO_PUBLIC_FIREBASE_EMULATOR_HOST, {repr(emulator) if emulator else 'undefined'});\n"
            + """
fs.writeFileSync(args[8], 'fixture JavaScript');
fs.writeFileSync(path.join(args[10], 'fixture'), 'asset');
"""
            + ("throw new Error('fixture export failure');\n" if fail else "")
        )
        rn = modules / "react-native"
        hermes = rn / "sdks/hermesc/linux64-bin/hermesc"
        hermes.parent.mkdir(parents=True)
        (rn / "package.json").write_text("{}")
        hermes.write_text(
            r"""#!/usr/bin/env bash
set -eu
[[ $1 == -O && $2 == -emit-binary && $3 == -out && $# == 5 ]]
[[ $(cat -- "$5") == "fixture JavaScript" ]]
printf '\306\037\274\003\301\003\031\037' > "$4"
"""
        )
        hermes.chmod(0o700)


if __name__ == "__main__":
    unittest.main()
