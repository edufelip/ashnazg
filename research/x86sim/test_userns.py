"""Offline rejection cases for the x86Sim userns launcher."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().with_name("userns.c")
DARLING_ID = "0123456789abcdef"


@unittest.skipUnless(sys.platform == "linux", "Linux namespaces")
class UsernsRejectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix="ashnazg-userns-")
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.cache = cls.root / "cache"
        cls.binary = cls.root / "userns"
        subprocess.run(
            [
                "gcc", "-static", "-Wall", "-Wextra", "-Werror", "-O2",
                f"-DASHNAZG_UID={os.getuid()}",
                f"-DASHNAZG_CACHE={json.dumps(str(cls.cache))}",
                f'-DASHNAZG_DARLING_ID="{DARLING_ID}"',
                str(SOURCE), "-o", str(cls.binary),
            ],
            cwd=cls.root,
            check=True,
            timeout=30,
        )

    def setUp(self):
        self.fixture = self.root / self._testMethodName
        self.fixture.mkdir()
        self.other_cache = self.fixture / "other-cache"
        self.other_cache.mkdir()
        self.other_pid = self.fixture / "other.pid"
        self.other_pid.write_text("invalid-pid\n")

    def assert_rejected(self, *args):
        result = subprocess.run(
            [str(self.binary), *args],
            cwd=self.fixture,
            env={"HOME": str(self.fixture), "TMPDIR": str(self.fixture), "PATH": ""},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
        )
        self.assertEqual(result.returncode, 2, f"Expected rejection of {args!r}")
        self.assertFalse(self.cache.exists())
        self.assertEqual(set(self.fixture.iterdir()), {self.other_cache, self.other_pid})
        self.assertEqual(list(self.other_cache.iterdir()), [])
        self.assertEqual(self.other_pid.read_text(), "invalid-pid\n")

    def test_build_identity(self):
        self.assert_rejected("--matches", str(self.other_cache), DARLING_ID)
        self.assert_rejected("--matches", str(self.cache), "0000000000000000")
        expected = 0 if os.getuid() else 2
        self.assertEqual(subprocess.run(
            [self.binary, "--matches", self.cache, DARLING_ID], timeout=5
        ).returncode, expected)

    def test_unexpected_commands(self):
        for args in ((), ("unknown-command",), ("sh",)):
            with self.subTest(args=args):
                self.assert_rejected(*args)

    def test_malformed_probes(self):
        # The existing engine supplies these probe shapes with a final "true".
        for args in (
            ("-r", "-m"),
            ("-r", "-m", "false"),
            ("-r", "-m", "-p", "-f", "--mount-proc", "false"),
        ):
            with self.subTest(args=args):
                self.assert_rejected(*args)

    def test_foreign_cache_and_pid_paths(self):
        expected_opt = self.cache / f"userns-opt-{DARLING_ID}"
        expected_pid = self.cache / f"userns-{DARLING_ID}.pid"
        for cache, pid in (
            (self.other_cache, expected_pid),
            (expected_opt, self.other_pid),
        ):
            with self.subTest(cache=cache, pid=pid):
                self.assert_rejected(
                    "-r", "-m", "bash", "-c", "exit 0", "sh", str(cache), str(pid)
                )

    def test_extra_probe_arguments(self):
        for probe in (
            ("-r", "-m", "true"),
            ("-r", "-m", "-p", "-f", "--mount-proc", "true"),
        ):
            with self.subTest(probe=probe):
                self.assert_rejected(*probe, "unexpected-argument")


if __name__ == "__main__":
    unittest.main()
