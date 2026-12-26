import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]


class HarnessUnitTests(unittest.TestCase):
    def run_harness(self, modules, jobs):
        with tempfile.TemporaryDirectory() as directory:
            tests = Path(directory, "tests")
            tests.mkdir()
            for name, source in modules.items():
                (tests / name).write_text(textwrap.dedent(source))
            return subprocess.run(
                [sys.executable, "-B", "-m", "scripts.harness_unit", "--jobs", str(jobs)],
                cwd=directory, env={**os.environ, "PYTHONPATH": str(ROOT)},
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60,
            )

    def test_matches_serial_discovery_with_fixtures_and_skips(self):
        modules = {
            "testFixture.py": """
                import unittest
                def setUpModule():
                    global calls
                    calls = []
                def tearDownModule():
                    assert calls == [1, 2]
                class Example(unittest.TestCase):
                    def test_first(self):
                        calls.append(1)
                    def test_second(self):
                        calls.append(2)
            """,
            "test_skip.py": "import unittest\nraise unittest.SkipTest('missing tool')",
            "ignored.py": "raise AssertionError('should not import')",
        }
        for jobs in (1, 2):
            with self.subTest(jobs=jobs):
                result = self.run_harness(modules, jobs)
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertEqual(result.stdout.count("test_first ("), 1)
                self.assertEqual(result.stdout.count("test_second ("), 1)
                self.assertIn("skipped 'missing tool'", result.stdout)
                self.assertIn("Ran 3 tests", result.stdout)

    def test_empty_discovery_does_not_pass(self):
        result = self.run_harness({"test_a.py": "", "test_b.py": ""}, 2)
        self.assertEqual(result.returncode, 5, result.stdout)

    def test_reports_all_failures_including_import_errors(self):
        result = self.run_harness({
            "test_broken.py": "raise ImportError('broken module')",
            "test_failure.py": """
                import unittest
                class Example(unittest.TestCase):
                    def test_failure(self):
                        self.fail("broken assertion")
            """,
        }, 2)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("ImportError: broken module", result.stdout)
        self.assertIn("AssertionError: broken assertion", result.stdout)
