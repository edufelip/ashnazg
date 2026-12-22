import hashlib
import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts.experience.__main__ import main
from scripts.experience.external_results import evaluate, load_request, write_sidecar
from scripts.suite_evidence import verify
from scripts.suite_io import encode
from scripts.suite_runner import run_suite
from tests.fixtures.experience.checks import repeat
from tests.test_suite_runner import Worker, suite

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "experience" / "external"


class ExternalResultsTests(unittest.TestCase):
    def test_worked_example_partial_pass_with_zero_exit_and_null_cleanup(self):
        request = {
            "schema": 1,
            "runner": "detox",
            "run_id": "ext-1",
            "expected_cases": ["login", "search"],
            "exit_code": 0,
            "cleanup": None,
            "report_records": [{"id": "login", "status": "passed"}],
        }
        report = evaluate(request)
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["provenance"], "imported")
        self.assertFalse(report["native_verified"])
        self.assertEqual(report["missing"], ["search"])
        self.assertEqual(report["cleanup"], "unknown")
        self.assertEqual(report["coverage"], "incomplete")
        self.assertEqual(report["outcome"], "incomplete")

    def test_empty_suite_with_zero_exit_is_incomplete(self):
        xml = '<testsuites name="empty"><testsuite name="s" tests="0"/></testsuites>'
        for expected in (["login"], []):
            with self.subTest(expected=expected):
                report = evaluate({
                    "schema": 1,
                    "runner": "maestro",
                    "run_id": "ext-empty",
                    "expected_cases": expected,
                    "exit_code": 0,
                    "cleanup": "verified",
                    "report": xml,
                })
                self.assertEqual(report["coverage"], "incomplete")
                self.assertEqual(report["outcome"], "incomplete")

    def test_retried_pass_keeps_first_failure_and_remains_recovered(self):
        raw = (FIXTURES / "detox-junit.xml").read_text(encoding="utf-8")
        report = evaluate({
            "schema": 1,
            "runner": "detox",
            "run_id": "ext-detox",
            "expected_cases": ["login", "save_note"],
            "exit_code": 0,
            "cleanup": "verified",
            "report": raw,
        })
        self.assertEqual(report["coverage"], "complete")
        self.assertEqual(report["outcome"], "recovered")
        self.assertEqual(report["source_sha256"], hashlib.sha256(raw.encode("utf-8")).hexdigest())
        by_case = {row["case"]: row for row in report["cases"]}
        self.assertEqual(by_case["save_note"]["first_outcome"], "failed")
        self.assertEqual(by_case["save_note"]["final_outcome"], "passed")
        self.assertEqual(by_case["save_note"]["outcome"], "recovered")
        self.assertEqual(by_case["save_note"]["attempts"], 2)
        self.assertNotIn("secret123", json.dumps(report))

    def test_missing_teardown_never_becomes_passed_or_native_verified(self):
        xml = '<testsuite name="s" tests="1"><testcase id="login" name="login"/></testsuite>'
        report = evaluate({
            "schema": 1,
            "runner": "maestro",
            "run_id": "ext-cleanup",
            "expected_cases": ["login"],
            "exit_code": 0,
            "cleanup": None,
            "report": xml,
        })
        self.assertEqual(report["coverage"], "complete")
        self.assertEqual(report["cleanup"], "unknown")
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertFalse(report["native_verified"])

    def test_maestro_skipped_and_missing_cases_are_preserved(self):
        raw = (FIXTURES / "maestro-junit.xml").read_text(encoding="utf-8")
        report = evaluate({
            "schema": 1,
            "runner": "maestro",
            "run_id": "ext-maestro",
            "expected_cases": ["login", "checkout", "profile"],
            "exit_code": 0,
            "cleanup": "verified",
            "report": raw,
        })
        self.assertEqual(report["missing"], ["profile"])
        self.assertEqual(report["skipped"], ["checkout"])
        self.assertEqual(report["coverage"], "incomplete")
        self.assertEqual(report["outcome"], "incomplete")

    def test_xctest_summary_parser_maps_identifiers_and_detects_failure(self):
        raw = (FIXTURES / "xctest-summary.json").read_text(encoding="utf-8")
        report = evaluate({
            "schema": 1,
            "runner": "xctest",
            "run_id": "ext-xctest",
            "expected_cases": ["counter.increment", "counter.persist"],
            "case_map": {
                "AshnazgIosFixtureTests/CounterTests/testIncrement": "counter.increment",
                "AshnazgIosFixtureTests/CounterTests/testPersistAfterReopen": "counter.persist",
            },
            "exit_code": 1,
            "cleanup": "verified",
            "report": raw,
        })
        self.assertEqual(report["origin"]["runner"], "xctest")
        self.assertEqual(report["coverage"], "complete")
        self.assertEqual(report["outcome"], "failed")
        by_case = {row["case"]: row for row in report["cases"]}
        self.assertEqual(by_case["counter.increment"]["outcome"], "passed")
        self.assertEqual(by_case["counter.persist"]["outcome"], "failed")
        self.assertEqual(
            by_case["counter.persist"]["runner_case_id"],
            "AshnazgIosFixtureTests/CounterTests/testPersistAfterReopen",
        )

    def test_collision_is_flagged_and_prevents_complete_coverage(self):
        xml = (
            '<testsuite name="s" tests="2">'
            '<testcase classname="A" name="case_one"/>'
            '<testcase classname="B" name="case_two"/>'
            "</testsuite>"
        )
        report = evaluate({
            "schema": 1,
            "runner": "detox",
            "run_id": "ext-collide",
            "expected_cases": ["shared"],
            "case_map": {"A::case_one": "shared", "B::case_two": "shared"},
            "exit_code": 0,
            "cleanup": "verified",
            "report": xml,
        })
        self.assertEqual(len(report["collisions"]), 1)
        self.assertEqual(report["coverage"], "incomplete")
        self.assertEqual(report["outcome"], "incomplete")

    def test_rejects_xxe_oversized_and_unsupported_formats(self):
        xxe = (
            '<?xml version="1.0"?>'
            '<!DOCTYPE foo [ <!ENTITY xxe SYSTEM "file:///etc/passwd"> ]>'
            '<testsuite><testcase name="&xxe;"/></testsuite>'
        )
        with self.assertRaises(ValueError):
            evaluate({
                "schema": 1,
                "runner": "detox",
                "run_id": "ext-xxe",
                "expected_cases": ["a"],
                "exit_code": 0,
                "report": xxe,
            })
        with self.assertRaises(ValueError):
            evaluate({
                "schema": 1,
                "runner": "unknown-runner",
                "run_id": "ext-bad",
                "expected_cases": ["a"],
                "exit_code": 0,
                "report": "<testsuite/>",
            })
        with self.assertRaises(ValueError):
            evaluate({
                "schema": 1,
                "runner": "detox",
                "run_id": "ext-big",
                "expected_cases": ["a"],
                "exit_code": 0,
                "report": "<testsuite>" + ("a" * (1024 * 1024 + 10)) + "</testsuite>",
            })

    def test_project_independence_two_unrelated_suites(self):
        first = evaluate({
            "schema": 1,
            "runner": "maestro",
            "run_id": "suite-alpha",
            "expected_cases": ["alpha.one", "alpha.two"],
            "exit_code": 0,
            "cleanup": "verified",
            "report": '<testsuite><testcase id="alpha.one" name="alpha.one"/></testsuite>',
        })
        second = evaluate({
            "schema": 1,
            "runner": "detox",
            "run_id": "suite-omega",
            "expected_cases": ["omega.boot", "omega.sync"],
            "exit_code": 0,
            "cleanup": "verified",
            "report": (
                '<testsuite>'
                '<testcase classname="Omega" name="omega.boot"/>'
                '<testcase classname="Omega" name="omega.sync"/>'
                '</testsuite>'
            ),
        })
        self.assertEqual(first["missing"], ["alpha.two"])
        self.assertEqual(first["coverage"], "incomplete")
        self.assertEqual(second["missing"], [])
        self.assertEqual(second["coverage"], "complete")
        self.assertEqual(second["outcome"], "passed")

    def test_sidecar_stays_outside_sealed_native_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "native-run"
            shared = {"calls": [], "mutex": threading.Lock(), "busy": set()}
            result = run_suite(suite(1), root, [Worker(shared)])
            self.assertEqual(result["status"], "passed")
            original = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
            sidecar = evaluate({
                "schema": 1,
                "runner": "maestro",
                "run_id": "ext-sidecar",
                "expected_cases": ["login"],
                "exit_code": 0,
                "cleanup": "verified",
                "report_records": [{"id": "login", "status": "passed"}],
            })
            with self.assertRaises(ValueError):
                write_sidecar(root / "imported-results.json", sidecar)
            with self.assertRaises(ValueError):
                write_sidecar(root / "recordings" / "imported-results.json", sidecar)
            written = write_sidecar(root.parent / "imported-results.json", sidecar)
            self.assertTrue(written.is_file())
            self.assertEqual({p: p.read_bytes() for p in root.rglob("*") if p.is_file()}, original)
            self.assertEqual(verify(root, result["run_id"], result["manifest_sha256"])["status"], "passed")

    def test_rejects_path_traversal_boolean_ints_and_missing_attempts(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_req = Path(tmp) / "bad.json"
            bad_req.write_text(json.dumps({
                "schema": 1,
                "runner": "detox",
                "run_id": "ext-trav",
                "expected_cases": ["login"],
                "exit_code": 0,
                "report_path": "../secret.xml",
            }), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_request(bad_req)

        for bad_field in ({"schema": True}, {"exit_code": True}, {"replicas": True}):
            with self.subTest(bad_field=bad_field), self.assertRaises(ValueError):
                evaluate({
                    "schema": 1,
                    "runner": "detox",
                    "run_id": "ext-bool",
                    "expected_cases": ["login"],
                    "exit_code": 0,
                    "report_records": [{"id": "login", "status": "passed"}],
                    **bad_field,
                })

        gap = evaluate({
            "schema": 1,
            "runner": "xctest",
            "run_id": "ext-gap",
            "expected_cases": ["login"],
            "exit_code": 0,
            "cleanup": "verified",
            "report_records": [{"id": "login", "status": "passed", "attempt": 2}],
        })
        self.assertIn("missing_attempts", gap["omissions"])
        self.assertEqual(gap["coverage"], "incomplete")
        self.assertEqual(gap["outcome"], "incomplete")

        nonzero = evaluate({
            "schema": 1,
            "runner": "detox",
            "run_id": "ext-nz",
            "expected_cases": ["login"],
            "exit_code": 1,
            "cleanup": "verified",
            "report_records": [{"id": "login", "status": "passed"}],
        })
        self.assertEqual(nonzero["coverage"], "complete")
        self.assertEqual(nonzero["outcome"], "failed")

    def test_write_sidecar_blocks_nested_subdirs_and_relative_cwd_inside_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "native-run"
            shared = {"calls": [], "mutex": threading.Lock(), "busy": set()}
            result = run_suite(suite(1), root, [Worker(shared)])
            self.assertEqual(result["status"], "passed")
            sidecar = evaluate({
                "schema": 1,
                "runner": "maestro",
                "run_id": "ext-nested",
                "expected_cases": ["login"],
                "exit_code": 0,
                "cleanup": "verified",
                "report_records": [{"id": "login", "status": "passed"}],
            })
            with self.assertRaises(ValueError):
                write_sidecar(root / "extra" / "imported-results.json", sidecar)
            with self.assertRaises(ValueError):
                write_sidecar(root / "recordings" / "0" / "frames" / "imported-results.json", sidecar)
            old_cwd = Path.cwd()
            try:
                os.chdir(root / "recordings")
                with self.assertRaises(ValueError):
                    write_sidecar(Path("imported-results.json"), sidecar)
            finally:
                os.chdir(old_cwd)

    def test_load_request_blocks_intermediate_symlink_subdirectory(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "reqdir"
            outside = Path(tmp) / "outside"
            base.mkdir()
            outside.mkdir()
            (outside / "report.xml").write_text("<testsuite/>", encoding="utf-8")
            (base / "subdir").symlink_to(outside, target_is_directory=True)
            req = base / "req.json"
            req.write_text(json.dumps({
                "schema": 1,
                "runner": "detox",
                "run_id": "ext-sym",
                "expected_cases": ["login"],
                "exit_code": 0,
                "report_path": "subdir/report.xml",
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "symlink"):
                load_request(req)

    def test_mid_sequence_failure_and_duplicate_attempt_omissions(self):
        three_attempts = evaluate({
            "schema": 1,
            "runner": "detox",
            "run_id": "ext-three",
            "expected_cases": ["login"],
            "exit_code": 0,
            "cleanup": "verified",
            "report_records": [
                {"id": "login", "status": "passed", "attempt": 1},
                {"id": "login", "status": "failed", "attempt": 2},
                {"id": "login", "status": "passed", "attempt": 3},
            ],
        })
        self.assertEqual(three_attempts["cases"][0]["outcome"], "recovered")
        self.assertEqual(three_attempts["outcome"], "recovered")

        dup_attempt = evaluate({
            "schema": 1,
            "runner": "detox",
            "run_id": "ext-dup",
            "expected_cases": ["login"],
            "exit_code": 0,
            "cleanup": "verified",
            "report_records": [
                {"id": "login", "status": "passed", "attempt": 1},
                {"id": "login", "status": "passed", "attempt": 1},
            ],
        })
        self.assertIn("collisions", dup_attempt["omissions"])
        self.assertNotIn("missing_attempts", dup_attempt["omissions"])

    def test_cli_is_deterministic_offline_and_preserves_input_bytes(self):
        request = {
            "schema": 1,
            "runner": "detox",
            "run_id": "cli-detox",
            "expected_cases": ["login", "search"],
            "exit_code": 0,
            "cleanup": None,
            "report_records": [{"id": "login", "status": "passed"}],
        }
        repeat(self, "import-results", request, evaluate, 1)
        passing = dict(
            request,
            cleanup="verified",
            report_records=[
                {"id": "login", "status": "passed"},
                {"id": "search", "status": "passed"},
            ],
        )
        repeat(self, "import-results", passing, evaluate, 0)

    def test_cli_loads_external_report_path_without_network(self):
        example = Path(__file__).resolve().parents[1] / "examples" / "external" / "import-detox.json"
        loaded = load_request(example)
        out = io.StringIO()
        with patch("socket.socket", side_effect=AssertionError), \
                patch("subprocess.Popen", side_effect=AssertionError), redirect_stdout(out):
            code = main(["import-results", str(example)])
        self.assertEqual(code, 1)
        parsed = json.loads(out.getvalue())
        self.assertEqual(parsed, evaluate(loaded))
        self.assertEqual(parsed["outcome"], "recovered")
