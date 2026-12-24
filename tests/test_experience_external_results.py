import copy
import hashlib
import io
import json
import os
import re
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts.experience.__main__ import main
from scripts.experience.external_results import evaluate, load_request, parse_report, write_sidecar
from scripts.suite_evidence import verify
from scripts.suite_io import encode
from scripts.suite_runner import run_suite
from tests.fixtures.experience.checks import repeat
from tests.test_suite_runner import Worker, suite

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "experience" / "external"
EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "external"


def xcresult(*cases, result="Passed", configurations=("1",)):
    """Wrap Test Case nodes in the plan, bundle and suite nodes xcresulttool prints."""
    suite_node = {"name": "Suite", "nodeType": "Test Suite", "result": result, "children": list(cases)}
    bundle = {"name": "Bundle", "nodeType": "UI test bundle", "result": result, "children": [suite_node]}
    return {
        "testPlanConfigurations": [
            {"configurationId": item, "configurationName": f"Configuration {item}"} for item in configurations],
        "devices": [],
        "testNodes": [{"name": "Plan", "nodeType": "Test Plan", "result": result, "children": [bundle]}],
    }


def node(kind, name, result=None, children=(), identifier=None):
    value = {"nodeType": kind, "name": name}
    if result is not None:
        value["result"] = result
    if identifier is not None:
        value["nodeIdentifier"] = identifier
    if children:
        value["children"] = list(children)
    return value


def test_case(name, result, children=()):
    return node("Test Case", f"{name}()", result, children, f"Suite/{name}()")


def import_xcresult(tree, expected=("testOne",), **changes):
    return evaluate({
        "schema": 1, "runner": "xctest", "report_format": "xcresult-tests", "run_id": "xcresult",
        "expected_cases": list(expected), "exit_code": 0, "cleanup": "verified",
        "report": tree, **changes,
    })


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

    def test_one_name_twice_in_one_file_is_two_tests_and_not_a_retry(self):
        raw = (EXAMPLES / "synthetic" / "junit-same-name-twice.xml").read_text(encoding="utf-8")
        report = evaluate({
            "schema": 1,
            "runner": "maestro",
            "run_id": "ext-single-file",
            "expected_cases": ["login", "save_note"],
            "exit_code": 0,
            "cleanup": "verified",
            "report": raw,
        })
        self.assertEqual((report["coverage"], report["outcome"]), ("incomplete", "incomplete"))
        self.assertEqual(report["source_sha256"], hashlib.sha256(raw.encode("utf-8")).hexdigest())
        by_case = {row["case"]: row for row in report["cases"]}
        self.assertEqual((by_case["login"]["outcome"], by_case["save_note"]["outcome"]), ("passed", "inconclusive"))
        self.assertEqual([(row["case"], row["reason"]) for row in report["collisions"]],
                         [("save_note", "duplicate_attempt")])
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
        raw = (FIXTURES / "junit-skipped.synthetic.xml").read_text(encoding="utf-8")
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
        raw = (FIXTURES / "xctest-summary.synthetic.json").read_text(encoding="utf-8")
        report = evaluate({
            "schema": 1,
            "runner": "xctest",
            "run_id": "ext-xctest",
            "expected_cases": ["counter.increment", "counter.persist"],
            "case_map": {
                "ExampleUITests/CounterTests/testIncrement": "counter.increment",
                "ExampleUITests/CounterTests/testPersistAfterReopen": "counter.persist",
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
            "ExampleUITests/CounterTests/testPersistAfterReopen",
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
            "executions": 1,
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
        example = EXAMPLES / "import-detox-recovered.json"
        loaded = load_request(example)
        out = io.StringIO()
        with patch("socket.socket", side_effect=AssertionError), \
                patch("subprocess.Popen", side_effect=AssertionError), redirect_stdout(out):
            code = main(["import-results", str(example)])
        self.assertEqual(code, 1)
        parsed = json.loads(out.getvalue())
        self.assertEqual(parsed, evaluate(loaded))
        self.assertEqual(parsed["outcome"], "recovered")


class RealReportTests(unittest.TestCase):
    """Reports written by the real tools against Ashnazg fixtures. See provenance.json."""

    def rows(self, name):
        report = evaluate(load_request(EXAMPLES / name))
        return report, {row["case"]: row for row in report["cases"]}

    def test_every_sample_is_labelled_and_sanitized(self):
        files = json.loads((EXAMPLES / "provenance.json").read_text(encoding="utf-8"))["files"]
        on_disk = {str(p.relative_to(EXAMPLES)) for kind in ("real", "synthetic")
                   for p in (EXAMPLES / kind).iterdir()}
        self.assertEqual({row["file"] for row in files}, on_disk)
        for row in files:
            with self.subTest(file=row["file"]):
                raw = (EXAMPLES / row["file"]).read_bytes()
                self.assertEqual(row["sha256"], hashlib.sha256(raw).hexdigest())
                self.assertEqual(row["kind"], row["file"].split("/")[0])
                if row["kind"] == "real":
                    self.assertTrue(row["tool"]["version"] and row["command"] and row["sanitized"])
                    self.assertIsNone(re.search(rb"/(?:home|Users|var|tmp|root)/", raw))

    def test_maestro_counts_match_the_plan(self):
        report, cases = self.rows("import-maestro.json")
        self.assertEqual((report["coverage"], report["outcome"]), ("complete", "failed"))
        self.assertEqual((report["missing"], report["unexpected"]), ([], []))
        self.assertEqual(cases["counter-increments"]["outcome"], "passed")
        self.assertEqual(cases["counter-wrong-total"]["outcome"], "failed")

    def test_apple_counts_match_the_plan(self):
        report, cases = self.rows("import-xcresult.json")
        # Both skipped tests need a session that only another command starts.
        skipped = ["testBridgeSession", "testPinnedJourneyThroughVisibleControls"]
        self.assertEqual((report["coverage"], report["outcome"], report["skipped"]), ("incomplete", "incomplete", skipped))
        self.assertEqual((report["missing"], report["unexpected"]), ([], []))
        self.assertEqual([name for name, row in cases.items() if row["outcome"] != "passed"], skipped)
        self.assertEqual((len(cases), {row["attempts"] for row in cases.values()}), (10, {1}))
        self.assertNotIn("bridge session not selected", json.dumps(report))
        # The same report is complete for a plan that names only the tests that ran, but then two tests are unplanned.
        request = load_request(EXAMPLES / "import-xcresult.json")
        ran = [name for name in request["expected_cases"] if name not in skipped]
        self.assertEqual(evaluate({**request, "expected_cases": ran, "cleanup": "verified"})["unexpected"],
                         ["FixtureUITests/McpBridgeTests/testBridgeSession()",
                          "FixtureUITests/MeerJourneyBenchmarkTests/testPinnedJourneyThroughVisibleControls()"])

    def test_maestro_green_report_still_needs_cleanup_evidence(self):
        raw = (EXAMPLES / "real/maestro-one-flow.xml").read_bytes()
        request = {"schema": 1, "runner": "maestro", "run_id": "one", "exit_code": 0,
                   "expected_cases": ["counter-increments"], "cleanup": None, "report": raw}
        self.assertEqual(evaluate(request)["outcome"], "inconclusive")
        self.assertEqual(evaluate({**request, "cleanup": "verified"})["outcome"], "passed")

    def test_detox_executions_keep_every_attempt(self):
        report, cases = self.rows("import-detox.json")
        self.assertEqual((report["coverage"], report["outcome"]), ("complete", "failed"))
        self.assertEqual([row["attempts"] for row in report["cases"]], [2, 2, 2])
        self.assertEqual(cases["counter.increments"]["outcome"], "passed")
        self.assertEqual(cases["counter.wrong-total"]["outcome"], "failed")
        self.assertEqual(cases["recovery.retry"]["outcome"], "recovered")
        self.assertEqual(cases["recovery.retry"]["first_outcome"], "failed")
        self.assertEqual(len(report["origin"]["source_sha256s"]), 2)

    def test_detox_report_overwritten_by_a_retry_is_never_a_pass(self):
        # jest-junit replaced the first report, so the recovered test looks clean in this real file.
        raw = (EXAMPLES / "real/detox-overwritten.xml").read_bytes()
        request = {"schema": 1, "runner": "detox", "run_id": "overwritten", "exit_code": 0,
                   "expected_cases": ["retry"], "case_map": {"recovery passes on retry": "retry"},
                   "cleanup": "verified", "report": raw}
        undeclared = evaluate(request)
        self.assertEqual(undeclared["cases"][0]["outcome"], "passed")
        self.assertEqual(undeclared["retry_history"], "unknown")
        self.assertNotEqual(undeclared["outcome"], "passed")
        declared = evaluate({**request, "executions": 2})
        self.assertIn("missing_execution_reports", declared["omissions"])
        self.assertEqual(declared["outcome"], "incomplete")

    def test_jest_names_todos_hooks_and_unloadable_files_are_read_as_written(self):
        raw = (EXAMPLES / "real/jest-edge-cases.xml").read_bytes()
        names = {"login it's fine, really": "quoted", "login Forgot password flow": "forgot", "login uses `code`": "code",
                 "login " + "x" * 130: "long", "login olá ✓": "accents", "login same": "twice",
                 "teardown works": "teardown", "notes saves a note": "save", "notes shares a note": "todo",
                 "notes prints a note": "skip"}
        report = evaluate({"schema": 1, "runner": "detox", "run_id": "jest", "exit_code": 1, "executions": 1,
                           "expected_cases": list(names.values()), "case_map": names, "cleanup": "verified",
                           "report": raw})
        self.assertEqual({row["case"]: row["outcome"] for row in report["cases"]}, {
            **dict.fromkeys(("quoted", "forgot", "code", "long", "accents", "teardown", "save"), "passed"),
            "twice": "inconclusive", "todo": "inconclusive", "skip": "skipped"})
        # The failed hook and the file that did not load are listed, although no plan named them.
        self.assertEqual([re.sub("[0-9a-f]{16}", "*", name) for name in report["unexpected_failures"]],
                         ["Test suite failed to run::t/load.test.js", "name-*"])
        self.assertEqual(report["outcome"], "incomplete")
        written = json.dumps(report, ensure_ascii=False)
        for text in ("it's fine", "Forgot password", "`code`", "xxxxx", "olá", "cannot load", "cleanup failed"):
            self.assertNotIn(text, written)

    def test_a_name_that_is_not_copied_keeps_one_id_that_the_plan_can_use(self):
        xml = '<testsuite><testcase name="it&apos;s here"/><testcase name="other"/></testsuite>'
        request = {"schema": 1, "runner": "maestro", "run_id": "names", "exit_code": 0, "cleanup": "verified",
                   "report": xml, "expected_cases": ["other"]}
        [stand_in] = evaluate(request)["unexpected"]
        self.assertRegex(stand_in, r"^name-[0-9a-f]{16}$")
        for key in (stand_in, "it's here"):
            report = evaluate({**request, "expected_cases": ["other", "here"], "case_map": {key: "here"}})
            self.assertEqual((report["outcome"], report["unexpected"]), ("passed", []))

    def test_a_personal_name_can_be_planned_in_every_format(self):
        base = {"schema": 1, "run_id": "names", "exit_code": 0, "cleanup": "verified"}
        for name in ("TC1234567", "login @smoke", "name-0123456789abcdef"):
            requests = {
                "junit": {"runner": "maestro", "report": f'<testsuite><testcase name="{name}"/></testsuite>'},
                "records": {"runner": "detox", "report_records": [{"id": name, "status": "passed"}]},
                "summary": {"runner": "xctest", "report": {"schema": 1, "format": "xctest-summary", "tests": [
                    {"identifier": f"Suite/{name}", "status": "passed"}]}},
            }
            for kind, request in requests.items():
                with self.subTest(name=name, kind=kind):
                    [stand_in] = evaluate({**base, **request, "expected_cases": ["other"]})["unexpected"]
                    self.assertRegex(stand_in, r"^name-[0-9a-f]{16}$")
                    for key in (name, stand_in):
                        report = evaluate({**base, **request, "expected_cases": ["here"], "case_map": {key: "here"}})
                        self.assertEqual((report["outcome"], report["cases"][0]["runner_case_id"]), ("passed", stand_in))
                    if " " not in name:
                        self.assertEqual(evaluate({**base, **request, "expected_cases": [name]})["outcome"], "passed")

        # These two formats are written for Ashnazg, so a name that looks like a credential is still a mistake in the file.
        with self.assertRaisesRegex(ValueError, "credential-like"):
            evaluate({**base, "runner": "detox", "expected_cases": ["a"], "report_records": [{"id": "password x", "status": "passed"}]})

    def test_an_unplanned_test_without_a_clear_result_is_listed(self):
        case = '<testcase name="a"/>'
        for status, unclear in (("CANCELED", ["b"]), ("SUCCESS", [])):
            report = evaluate({"schema": 1, "runner": "maestro", "run_id": "m", "expected_cases": ["a"], "exit_code": 0,
                               "cleanup": "verified", "report": f'<testsuite>{case}<testcase name="b" status="{status}"/></testsuite>'})
            self.assertEqual((report["outcome"], report["unconfirmed"]), ("inconclusive" if unclear else "passed", unclear))
        for result, unclear in (("unknown", 1), ("Skipped", 0), ("Passed", 0)):
            report = import_xcresult(xcresult(test_case("testOne", "Passed"), test_case("testTwo", result), result=result))
            self.assertEqual((report["outcome"], len(report["unconfirmed"])), ("inconclusive" if unclear else "passed", unclear))
        # The totals of the suite say that nothing failed, so an unplanned `test.todo` changes nothing.
        report = evaluate({"schema": 1, "runner": "detox", "run_id": "d", "expected_cases": ["a"], "exit_code": 0, "executions": 1,
                           "cleanup": "verified", "report": f'<testsuites><testsuite>{case}</testsuite><testsuite tests="0">'
                           '<testcase name="later"/></testsuite></testsuites>'})
        self.assertEqual((report["outcome"], report["unexpected"], report["unconfirmed"]), ("passed", ["later"], []))

    def test_reports_out_of_execution_order_are_rejected(self):
        request = load_request(EXAMPLES / "import-detox-recovered.json")
        self.assertEqual(evaluate(request)["outcome"], "recovered")
        with self.assertRaisesRegex(ValueError, "execution order"):
            evaluate({**request, "reports": request["reports"][::-1]})
        with self.assertRaisesRegex(ValueError, "same report"):
            evaluate({**request, "reports": request["reports"][:1] * 2})
        # A file that never loaded has the timestamp 1970, which says nothing about the order.
        later = request["reports"][1].replace("</testsuites>", (
            '<testsuite name="x" errors="1" timestamp="1970-01-01T00:00:00" tests="0"><testcase name="x"><error/>'
            "</testcase></testsuite></testsuites>"))
        self.assertEqual(evaluate({**request, "reports": [request["reports"][0], later]})["unexpected_failures"], ["x"])


class JUnitIntegrityTests(unittest.TestCase):
    def maestro(self, xml, **changes):
        return evaluate({"schema": 1, "runner": "maestro", "run_id": "m", "expected_cases": ["a"],
                         "exit_code": 0, "cleanup": "verified", "report": xml, **changes})

    def junit(self, xml, **changes):
        return evaluate({"schema": 1, "runner": "detox", "run_id": "d", "expected_cases": ["login"], "exit_code": 0,
                         "executions": 1, "cleanup": "verified", "report": xml, **changes})

    def test_maestro_status_without_a_failure_element_is_not_a_pass(self):
        xml = '<testsuite><testcase id="a" name="a" status="{}"/></testsuite>'
        self.assertEqual(self.maestro(xml.format("SUCCESS"))["outcome"], "passed")
        self.assertEqual(self.maestro(xml.format("ERROR"))["outcome"], "failed")
        for status in ("WARNING", "CANCELED", "STOPPED", "RUNNING", "PENDING"):
            with self.subTest(status=status):
                self.assertEqual(self.maestro(xml.format(status))["outcome"], "inconclusive")
        with self.assertRaisesRegex(ValueError, "status"):
            self.maestro(xml.format("FLAKY"))
        with self.assertRaisesRegex(ValueError, "contradicts"):
            self.maestro('<testsuite><testcase id="a" status="SUCCESS"><failure/></testcase></testsuite>')

    def test_declared_counts_must_match_the_listed_cases(self):
        for xml in ('<testsuite tests="2"><testcase id="a"/></testsuite>',
                    '<testsuite tests="1" failures="1"><testcase id="a"/></testsuite>',
                    '<testsuite tests="1" errors="1"><testcase id="a"/></testsuite>',
                    '<testsuite tests="1" failures="0" errors="1"><testcase id="a"/></testsuite>',
                    '<testsuite tests="1" failures="1" errors="1"><testcase id="a"><failure/></testcase></testsuite>',
                    '<testsuite tests="many"><testcase id="a"/></testsuite>',
                    '<testsuite><testcase id="a"/><testsuite><testcase id="b"/></testsuite></testsuite>'):
            with self.subTest(xml=xml), self.assertRaises(ValueError):
                self.maestro(xml)

    def test_a_case_the_totals_leave_out_did_not_pass(self):
        def outcomes(*cases, tests=1, failures=0):
            body = "".join(f'<testcase id="{name}" time="{time}">{child}</testcase>' for name, time, child in cases)
            report = self.maestro(f'<testsuite tests="{tests}" failures="{failures}">{body}</testsuite>',
                                  expected_cases=[name for name, _, _ in cases])
            return [row["outcome"] for row in report["cases"]]

        self.assertEqual(outcomes(("a", "0.4", ""), ("b", "0", "")), ["passed", "inconclusive"])
        # Without one clear candidate, no pass in the suite is safe.
        self.assertEqual(outcomes(("a", "0.4", ""), ("b", "0.1", "")), ["inconclusive", "inconclusive"])
        self.assertEqual(outcomes(("a", "0", ""), ("b", "0", "")), ["inconclusive", "inconclusive"])
        # An uncounted failure explains the difference by itself.
        self.assertEqual(outcomes(("a", "0", ""), ("b", "0", "<failure/>")), ["passed", "failed"])
        self.assertEqual(outcomes(("a", "0.4", ""), ("b", "0", "<failure/>"), ("c", "0", "")),
                         ["passed", "failed", "inconclusive"])
        self.assertEqual(outcomes(("a", "0", ""), ("b", "0", "<failure/>"), tests=2, failures=1), ["passed", "failed"])

    def test_content_that_is_not_understood_is_rejected(self):
        case = '<testcase name="login"/>'
        for text in (f'<testsuites><testsuite>{case}</testsuite><testcase name="b"><failure/></testcase></testsuites>',
                     f'<testsuites><testsuite>{case}</testsuite><group><testcase name="b"><failure/></testcase></group></testsuites>',
                     '<testsuite><testcase name="login"><rerunFailure/></testcase></testsuite>',
                     '<testsuite><testcase name="login"><flakyFailure/></testcase></testsuite>',
                     f'<testsuite skipped="1">{case}</testsuite>', f'<testsuites failures="1"><testsuite>{case}</testsuite></testsuites>',
                     f'<testsuites tests="2"><testsuite>{case}</testsuite></testsuites>',
                     f'<testsuites skipped="1"><testsuite>{case}</testsuite></testsuites>'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.junit(text)
        extras = "<properties><property name='a' value='b'/></properties><system-out>x</system-out><system-err>y</system-err>"
        self.assertEqual(self.junit(f'<testsuite>{extras}<testcase name="login">{extras}</testcase></testsuite>')["cases"][0]["outcome"],
                         "passed")

    def test_console_text_about_a_doctype_is_not_a_doctype(self):
        page = "<system-out><![CDATA[<!DOCTYPE html><!ENTITY x>]]></system-out>"
        report = self.junit(f'<testsuite><testcase name="login"/>{page}</testsuite>')
        self.assertEqual(report["cases"][0]["outcome"], "passed")
        for text in ('<!DOCTYPE testsuite><testsuite><testcase name="login"/></testsuite>',
                     '<!DOCTYPE t [<!ENTITY x "y">]><testsuite><testcase name="&x;"/></testsuite>'):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "DTD"):
                self.junit(text)

    def test_names_that_hold_personal_data_are_not_copied(self):
        for name in ("signs in jane.doe@example.test", "calls 5551234567"):
            report = self.junit(f'<testsuite><testcase name="login"/><testcase name="{name}"/></testsuite>')
            self.assertRegex(report["unexpected"][0], r"\Aname-[0-9a-f]{16}\Z")
            mapped = self.junit(f'<testsuite><testcase name="{name}"/></testsuite>', case_map={name: "login"})
            self.assertEqual(mapped["cases"][0]["outcome"], "passed")
            self.assertNotIn(name, json.dumps(mapped))

    def test_unplanned_failure_is_not_a_pass(self):
        report = self.maestro('<testsuite><testcase id="a"/><testcase id="b"><failure/></testcase></testsuite>')
        self.assertEqual(report["unexpected_failures"], ["b"])
        self.assertEqual(report["outcome"], "failed")


class XcresultTests(unittest.TestCase):
    """Apple's `xcresulttool get test-results tests` tree. The trees here are synthetic."""

    def test_format_is_selected_explicitly(self):
        tree = xcresult(test_case("testOne", "Passed"))
        report = import_xcresult(tree)
        self.assertEqual(report["origin"]["format"], "xcresult-tests")
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["cases"][0]["runner_case_id"], "Bundle/Suite/testOne()")
        for bad in ({"report_format": "xctest-summary"}, {"report_format": "junit-xml"}, {"report_format": None}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                import_xcresult(tree, **bad)
        without = {"schema": 1, "runner": "xctest", "run_id": "x", "expected_cases": ["testOne"],
                   "exit_code": 0, "report": tree}
        with self.assertRaises(ValueError):
            evaluate(without)

    def test_example_keeps_retries_skips_and_expected_failures_apart(self):
        report = evaluate(load_request(EXAMPLES / "import-xcresult-synthetic.json"))
        self.assertEqual([row["outcome"] for row in report["cases"]],
                         ["passed", "recovered", "skipped", "expected_failure"])
        self.assertEqual(report["skipped"], ["testOnlyOnPad"])
        self.assertEqual(report["expected_failures"], ["testKnownRotationBug"])
        self.assertEqual(report["outcome"], "incomplete")
        self.assertNotIn("CounterTests.swift", json.dumps(report))

    def test_expected_failure_and_unknown_result_never_count_as_passed(self):
        for result in ("Expected Failure", "unknown", None):
            with self.subTest(result=result):
                report = import_xcresult(xcresult(test_case("testOne", result)))
                self.assertEqual(report["outcome"], "inconclusive")

    def test_repetitions_keep_their_own_order_and_the_reported_total(self):
        runs = [node("Repetition", "Repetition 2", "Passed", identifier="2"),
                node("Repetition", "Repetition 1", "Failed", identifier="1")]
        recovered = import_xcresult(xcresult(test_case("testOne", "Passed", runs)))
        self.assertEqual(recovered["cases"][0]["first_outcome"], "failed")
        self.assertEqual(recovered["outcome"], "recovered")
        # Fixed repetitions report Failed for the case even when the last one passed.
        failed = import_xcresult(xcresult(test_case("testOne", "Failed", runs), result="Failed"))
        self.assertEqual(failed["cases"][0]["outcome"], "failed")
        gap = import_xcresult(xcresult(test_case("testOne", "Passed", runs[:1])))
        self.assertIn("missing_attempts", gap["omissions"])

    def test_children_never_outvote_the_result_of_their_own_node(self):
        passing = [node("Repetition", "First Run", "Passed", identifier="1")]
        retried = [node("Repetition", "First Run", "Failed", identifier="1"),
                   node("Repetition", "Retry 1", "Passed", identifier="2")]
        arguments = [node("Arguments", "1", "Passed"), node("Arguments", "2", "Passed")]
        for own, outcome in (("Passed", "passed"), ("Failed", "failed"), ("Skipped", "inconclusive"),
                             ("Expected Failure", "inconclusive"), ("unknown", "inconclusive"), (None, "inconclusive")):
            for children in (passing, arguments):
                with self.subTest(own=own, kind=children[0]["nodeType"]):
                    report = import_xcresult(xcresult(test_case("testOne", own, children)))
                    self.assertEqual(report["cases"][0]["outcome"], outcome)
        for own, outcome in (("Passed", "recovered"), ("Skipped", "inconclusive"), ("Failed", "failed")):
            report = import_xcresult(xcresult(test_case("testOne", own, retried)))
            self.assertEqual(report["cases"][0]["outcome"], outcome)
        # The same holds one level down: a repetition that failed although each of its arguments passed.
        nested = [node("Repetition", "First Run", "Failed", arguments, "1")]
        self.assertEqual(import_xcresult(xcresult(test_case("testOne", "Passed", nested)))["cases"][0]["outcome"], "failed")
        # And one level up: a case that failed although every configuration passed.
        split = [node("Test Plan Configuration", name, "Passed", identifier=name) for name in ("1", "2")]
        for own, wanted in (("Failed", ["failed", "failed"]), ("Passed", ["passed", "passed"])):
            tree = xcresult(test_case("testOne", own, split), configurations=("1", "2"))
            self.assertEqual([row["outcome"] for row in import_xcresult(tree, replicas=2)["cases"]], wanted)

    def test_a_recovered_test_does_not_hide_a_failed_suite(self):
        retried = [node("Repetition", "First Run", "Failed", identifier="1"),
                   node("Repetition", "Retry 1", "Passed", identifier="2")]
        report = import_xcresult(xcresult(test_case("testOne", "Passed", retried), result="Failed"))
        self.assertEqual((report["cases"][0]["outcome"], report["unexpected_failures"], report["outcome"]),
                         ("recovered", ["Bundle/Suite"], "failed"))
        explained = import_xcresult(xcresult(test_case("testOne", "Failed", retried), result="Failed"))
        self.assertEqual((explained["cases"][0]["outcome"], explained["unexpected_failures"]), ("failed", []))

    def test_configurations_are_planned_replicas(self):
        split = [node("Test Plan Configuration", "B", "Failed", identifier="2"),
                 node("Test Plan Configuration", "A", "Passed", identifier="1")]
        tree = xcresult(test_case("testOne", "Failed", split), result="Failed", configurations=("1", "2"))
        report = import_xcresult(tree, replicas=2)
        self.assertEqual([row["outcome"] for row in report["cases"]], ["passed", "failed"])
        unplanned = import_xcresult(tree)
        self.assertIn("unplanned_replicas", unplanned["omissions"])
        self.assertEqual(unplanned["outcome"], "incomplete")

    def test_one_failing_argument_fails_the_attempt_without_copying_its_text(self):
        arguments = [node("Arguments", "person@example.test", "Passed"), node("Arguments", "two", "Failed")]
        report = import_xcresult(xcresult(test_case("testOne", "Failed", arguments), result="Failed"))
        self.assertEqual(report["cases"][0]["outcome"], "failed")
        self.assertNotIn("person@example.test", json.dumps(report))

    def test_suite_failure_without_a_failed_case_is_visible(self):
        report = import_xcresult(xcresult(test_case("testOne", "Passed"), result="Failed"))
        self.assertEqual((report["unexpected_failures"], report["unconfirmed"]), (["Bundle/Suite"], []))
        self.assertEqual(report["outcome"], "failed")

    def test_a_suite_that_did_not_pass_and_that_no_test_explains_is_never_a_pass(self):
        for result in ("unknown", "Skipped", "Expected Failure", None):
            for levels in (("Test Plan",), ("UI test bundle",), ("Test Suite",), ("Test Plan", "UI test bundle", "Test Suite")):
                tree = xcresult(test_case("testOne", "Passed"))
                item, lowest = tree["testNodes"][0], None
                while item["nodeType"] != "Test Case":
                    if item["nodeType"] in levels:
                        item["result"], lowest = result, item["name"]
                        if result is None:
                            del item["result"]
                    item = item["children"][0]
                with self.subTest(result=result, levels=levels):
                    report = import_xcresult(tree)
                    self.assertEqual((report["cases"][0]["outcome"], report["outcome"]), ("passed", "inconclusive"))
                    # Only the lowest one is listed, because it explains the ones above it.
                    self.assertEqual(report["unconfirmed"], report["unexpected"])
                    self.assertEqual([name.rsplit("/")[-1] for name in report["unconfirmed"]], [lowest])
        tree = xcresult(test_case("testOne", "Passed"))
        tree["testNodes"][0]["children"][0]["children"].append(node("Test Suite", "Empty", "unknown"))
        self.assertEqual(import_xcresult(tree)["unconfirmed"], ["Bundle/Empty"])
        # A skipped test that was not planned explains its skipped suite.
        tree["testNodes"][0]["children"][0]["children"][1] = node(
            "Test Suite", "Other", "Skipped", [node("Test Case", "testTwo()", "Skipped", identifier="Other/testTwo()")])
        report = import_xcresult(tree)
        self.assertEqual((report["unconfirmed"], report["outcome"]), ([], "passed"))

    def test_empty_plan_is_incomplete(self):
        tree = {"testPlanConfigurations": [], "devices": [],
                "testNodes": [node("Test Plan", "Plan", "unknown")]}
        self.assertEqual(import_xcresult(tree)["omissions"], ["empty_report", "missing_cases"])

    def test_unknown_or_unsupported_nodes_fail_closed(self):
        good = xcresult(test_case("testOne", "Passed"))
        bad_type, bad_result = copy.deepcopy(good), copy.deepcopy(good)
        bad_type["testNodes"][0]["children"][0]["children"][0]["children"][0]["nodeType"] = "Benchmark"
        bad_result["testNodes"][0]["children"][0]["children"][0]["children"][0]["result"] = "Flaky"
        deep = node("Test Suite", "Leaf")
        for _ in range(80):
            deep = node("Test Suite", "Suite", children=[deep])
        unnamed = xcresult({"nodeType": "Test Case", "name": "testOne()", "result": "Passed"})
        for label, tree in {
            "unknown type": bad_type, "unknown result": bad_result, "depth": {**good, "testNodes": [deep]},
            "no identifier": unnamed, "missing key": {"testNodes": good["testNodes"]},
            "unknown detail": xcresult(test_case("testOne", "Passed", [node("Hint", "x")])),
            "several destinations": xcresult(test_case("testOne", "Passed", [node("Device", "x", "Passed")])),
            "unlisted configuration": xcresult(test_case("testOne", "Passed", [
                node("Test Plan Configuration", "x", "Passed", identifier="9")])),
        }.items():
            with self.subTest(label), self.assertRaises(ValueError):
                parse_report("xctest", tree, "xcresult-tests")
