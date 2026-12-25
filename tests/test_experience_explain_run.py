import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts.experience.__main__ import main
from scripts.experience.durable_result import evaluate as evaluate_outcome
from scripts.experience.explain_run import evaluate, load_native_explanation_request, render_text
from scripts.experience.external_results import evaluate as evaluate_external, load_request as load_external
from scripts.experience.failure_timeline import evaluate as evaluate_timeline
from scripts.suite_evidence import verify
from scripts.suite_io import decode, encode, read
from scripts.suite_runner import run_suite
from tests.fixtures.experience.checks import repeat, save_case
from tests.test_suite_runner import Worker, suite

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class ExplainRunTests(unittest.TestCase):
    def test_worked_example_leads_with_failed_requirement_and_missing_screenshot(self):
        request = {
            "schema": 1,
            "case_id": "fixture.record.survives-reopen",
            "runner": "passed",
            "cleanup": "verified",
            "screenshot": None,
            "requirements": [
                {
                    "step": 3,
                    "step_id": "save.count",
                    "status": "failed",
                    "expected": 1,
                    "actual": 0,
                    "reason_code": "dropped_write",
                }
            ],
        }
        report = evaluate(request)
        self.assertEqual(report["runner"], "passed")
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["first_discrepancy"], "save.count")
        self.assertEqual(report["missing"], ["screenshot"])
        self.assertEqual(report["cleanup"], "verified")
        self.assertTrue(report["next_check"]["read_only"])

        text = render_text(report)
        first_line = text.splitlines()[0]
        self.assertIn("failed", first_line)
        self.assertIn("save.count", first_line)
        self.assertLess(text.index("save.count"), text.index("Runner: passed"))

    def test_control_characters_in_raw_labels_cannot_alter_terminal_output(self):
        request = {
            "schema": 1,
            "case_id": "fixture.record.survives-reopen",
            "runner": "passed",
            "cleanup": "unknown",
            "label": "Saved\x1b[31mFAKE\x1b[0m\r\nInjected\x07\u202ereversed",
            "requirements": [
                {
                    "step": 2,
                    "step_id": "save.count",
                    "status": "failed",
                    "expected": 1,
                    "actual": 0,
                    "reason_code": "dropped_write",
                }
            ],
        }
        report = evaluate(request)
        text = render_text(report)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)
        self.assertNotIn("\r", text)
        self.assertNotIn("\u202e", text)
        self.assertNotIn("Injected\n", text)
        self.assertTrue(text.splitlines()[0].startswith("Outcome: failed"))

    def test_missing_observation_or_unknown_cleanup_never_becomes_passed(self):
        missing_obs = evaluate({
            "schema": 1,
            "case_id": "fixture.alpha",
            "runner": "passed",
            "cleanup": "verified",
            "screenshot": None,
            "requirements": [{"step_id": "check.a", "status": "inconclusive"}],
        })
        self.assertEqual(missing_obs["outcome"], "inconclusive")
        self.assertIn("screenshot", missing_obs["missing"])

        unknown_cleanup = evaluate({
            "schema": 1,
            "case_id": "fixture.alpha",
            "runner": "passed",
            "cleanup": None,
            "requirements": [{"step_id": "check.a", "status": "passed"}],
        })
        self.assertEqual(unknown_cleanup["cleanup"], "unknown")
        self.assertEqual(unknown_cleanup["outcome"], "inconclusive")

    def test_explains_b01_b02_outcome_report_and_n01_imported_results(self):
        case = save_case()
        case["observation"]["count"] = 0
        outcome_report = evaluate_outcome(case)
        explained = evaluate({"schema": 1, "outcome_report": outcome_report, "cleanup": "verified"})
        self.assertEqual(explained["runner"], "passed")
        self.assertEqual(explained["outcome"], "failed")
        self.assertEqual(explained["first_discrepancy"], "persistence.count")

        imported = evaluate_external({
            "schema": 1,
            "runner": "detox",
            "run_id": "ext-1",
            "expected_cases": ["login", "search"],
            "exit_code": 0,
            "cleanup": None,
            "report_records": [{"id": "login", "status": "passed"}],
        })
        explained_ext = evaluate({"schema": 1, "imported_results": imported})
        self.assertEqual(explained_ext["provenance"], "imported")
        self.assertEqual(explained_ext["outcome"], "incomplete")
        self.assertEqual(explained_ext["cleanup"], "unknown")
        self.assertEqual(explained_ext["missing"], ["search"])

    def test_agrees_with_failure_timeline_on_same_dropped_write_fixture(self):
        fixture = decode(read(EXAMPLES / "explain" / "dropped-write.json"))
        explained = evaluate(fixture)
        timeline = evaluate_timeline(fixture)
        self.assertEqual(explained["first_discrepancy"], timeline["first_discrepancy"])
        self.assertEqual(explained["first_discrepancy"], "save.count")
        self.assertEqual(explained["outcome"], timeline["outcome"])
        self.assertEqual(explained["missing"], timeline["missing"])
        self.assertEqual(explained["next_check"], timeline["next_check"])

    def test_project_independence_custom_case_and_step_ids(self):
        request = {
            "schema": 1,
            "case_id": "ledger.transfer.settled",
            "runner": "passed",
            "cleanup": "verified",
            "screenshot": None,
            "requirements": [
                {"step": 1, "step_id": "balance.read", "status": "passed"},
                {"step": 4, "step_id": "ledger.commit", "status": "failed", "expected": 2, "actual": 0},
            ],
        }
        report = evaluate(request)
        text = render_text(report)
        self.assertEqual(report["case_id"], "ledger.transfer.settled")
        self.assertEqual(report["first_discrepancy"], "ledger.commit")
        self.assertIn("ledger.transfer.settled", text)
        self.assertIn("ledger.commit", text)
        self.assertNotIn("save.count", text)

    def test_cli_is_deterministic_offline_and_supports_text_mode(self):
        fixture = decode(read(EXAMPLES / "explain" / "dropped-write.json"))
        repeat(self, "explain", fixture, evaluate, 1)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "req.json"
            original = encode(fixture)
            path.write_bytes(original)
            out = io.StringIO()
            with patch("socket.socket", side_effect=AssertionError), \
                    patch("subprocess.Popen", side_effect=AssertionError), redirect_stdout(out):
                code = main(["explain", str(path), "--text"])
            self.assertEqual(code, 1)
            self.assertIn("Outcome: failed (first discrepancy: save.count)", out.getvalue())
            self.assertEqual(path.read_bytes(), original)

    def test_golden_dropped_write_text_and_json_pair(self):
        fixture = decode(read(EXAMPLES / "explain" / "dropped-write.json"))
        report = evaluate(fixture)
        expected_text = (
            "Outcome: failed (first discrepancy: save.count)\n"
            "Case: fixture.record.survives-reopen\n"
            "Discrepancy: save.count [requirement_failed] expected=1 actual=0\n"
            "Runner: passed\n"
            "Missing: image\n"
            "Cleanup: verified\n"
            "Next check (read-only): Inspect reopened fixture storage or service log read-only for save.count.\n"
        )
        self.assertEqual(render_text(report), expected_text)
        self.assertEqual(report["runner"], "passed")
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["first_discrepancy"], "save.count")
        self.assertEqual(report["missing"], ["image"])
        self.assertEqual(report["cleanup"], "verified")

    def test_loads_native_bundle_and_rejects_tampered_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "run"
            shared = {"calls": [], "mutex": threading.Lock(), "busy": set()}
            result = run_suite(suite(1), root, [Worker(shared)])
            self.assertEqual(result["status"], "passed")
            req = load_native_explanation_request(
                root,
                result["run_id"],
                result["manifest_sha256"],
                case_id="case0",
                replica=0,
            )
            report = evaluate(req)
            self.assertEqual(report["provenance"], "native_verified")
            self.assertEqual(report["outcome"], "passed")
            self.assertIsNone(report["first_discrepancy"])
            self.assertEqual(verify(root, result["run_id"], result["manifest_sha256"])["status"], "passed")

            (root / "recordings" / "0" / "receipt.json").write_bytes(b"{}\n")
            with self.assertRaises(ValueError):
                load_native_explanation_request(
                    root,
                    result["run_id"],
                    result["manifest_sha256"],
                    case_id="case0",
                    replica=0,
                )

    def test_native_loader_rejects_bundle_level_tamper_and_handles_tombstone(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "run"
            shared = {"calls": [], "mutex": threading.Lock(), "busy": set()}
            result = run_suite(suite(1), root, [Worker(shared)])
            self.assertEqual(result["status"], "passed")
            # Drop an extra forged result file; bundle-level verify() becomes incomplete.
            (root / "99.result").write_bytes(b"{}\n")
            self.assertEqual(verify(root, result["run_id"], result["manifest_sha256"])["status"], "incomplete")
            with self.assertRaises(ValueError):
                load_native_explanation_request(
                    root,
                    result["run_id"],
                    result["manifest_sha256"],
                    case_id="case0",
                    replica=0,
                )

        # Verify a valid tombstoned (blocked) case loads cleanly without crashing.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "blocked-run"
            plan = suite(2)
            plan["cases"]["case1"]["needs"] = ["case0"]
            from scripts.suite_io import sha
            workload = {k: plan[k] for k in ("cases", "inputs", "platform")}
            plan["workload_sha256"] = sha(encode(workload))
            shared = {"calls": [], "mutex": threading.Lock(), "busy": set()}
            result = run_suite(plan, root, [Worker(shared, error="failure")])
            self.assertEqual(result["cases"]["case1#0"], "blocked")
            req = load_native_explanation_request(
                root,
                result["run_id"],
                result["manifest_sha256"],
                case_id="case1",
                replica=0,
            )
            explained = evaluate(req)
            self.assertEqual(explained["runner"], "blocked")
            self.assertEqual(explained["outcome"], "inconclusive")
            self.assertEqual(explained["first_discrepancy"], "tombstone.blocked")

    def test_inconclusive_imported_results_and_omissions_never_become_passed(self):
        inconclusive_sidecar = evaluate_external({
            "schema": 1,
            "runner": "detox",
            "run_id": "ext-inc",
            "expected_cases": ["login"],
            "exit_code": 0,
            "cleanup": "verified",
            "report_records": [
                {"id": "login", "status": "skipped", "attempt": 1},
                {"id": "login", "status": "passed", "attempt": 2},
            ],
        })
        self.assertEqual(inconclusive_sidecar["outcome"], "inconclusive")
        explained = evaluate({"schema": 1, "imported_results": inconclusive_sidecar})
        self.assertEqual(explained["outcome"], "inconclusive")
        self.assertEqual(explained["first_discrepancy"], "login")

        empty_sel = evaluate_external({
            "schema": 1,
            "runner": "detox",
            "run_id": "ext-empty-sel",
            "expected_cases": [],
            "exit_code": 0,
            "cleanup": "verified",
            "report_records": [],
        })
        explained_empty = evaluate({"schema": 1, "imported_results": empty_sel})
        self.assertEqual(explained_empty["outcome"], "incomplete")
        self.assertEqual(explained_empty["first_discrepancy"], "imported.empty_selection")

    def test_an_import_that_did_not_pass_is_never_explained_as_passed(self):
        def junit(xml, **changes):
            return {"schema": 1, "runner": "detox", "run_id": "ext", "expected_cases": ["login"], "exit_code": 0,
                    "executions": 1, "cleanup": "verified", "report": xml, **changes}

        def apple(result, suite, case="Passed"):
            leaf = {"name": "login()", "nodeType": "Test Case", "nodeIdentifier": "S/login()", "result": case}
            return junit({"testPlanConfigurations": [], "devices": [], "testNodes": [
                {"name": "Plan", "nodeType": "Test Plan", "result": result, "children": [
                    {"name": "B", "nodeType": "UI test bundle", "result": suite, "children": [leaf]}]}]},
                         runner="xctest", report_format="xcresult-tests", executions=None)

        login = '<testcase name="login"/>'
        for request, outcome, first, timeline_outcome in (
                (junit(f"<testsuite>{login}</testsuite>"), "passed", None, "passed"),
                (junit(f'<testsuite>{login}<testcase name="other"><failure/></testcase></testsuite>'),
                 "failed", "imported.unexpected_failures", "inconclusive"),
                (apple("Failed", "Failed"), "failed", "imported.unexpected_failures", "inconclusive"),
                (apple("Passed", "unknown"), "inconclusive", "imported.unconfirmed", "inconclusive"),
                (apple("Passed", "Passed", "Expected Failure"), "inconclusive", "login", "inconclusive"),
                (junit(f"<testsuite>{login}</testsuite>", executions=None), "inconclusive", "imported.retry_history",
                 "inconclusive")):
            request = {key: value for key, value in request.items() if value is not None}
            with self.subTest(request=request), tempfile.TemporaryDirectory() as directory:
                source, sidecar, out = (Path(directory) / name for name in ("request.json", "sidecar.json", "explain.json"))
                source.write_bytes(encode(request))
                with redirect_stdout(io.StringIO()):
                    code = main(["import-results", str(source), "--out", str(sidecar)])
                imported = decode(read(sidecar))
                self.assertEqual((imported["outcome"], code), (outcome, int(outcome != "passed")))
                out.write_bytes(encode({"schema": 1, "imported_results": imported}))
                text = io.StringIO()
                with redirect_stdout(text):
                    self.assertEqual(main(["explain", str(out), "--text"]), code)
                self.assertIn(f"Outcome: {outcome}", text.getvalue())
                self.assertEqual(evaluate(decode(read(out)))["first_discrepancy"], first)
                timeline = evaluate_timeline({
                    "schema": 1, "imported_results": imported,
                    "identity": {"run_id": "ext", "case_id": "login", "replica": 0, "attempt": 1, "generation": 1}})
                self.assertEqual(timeline["outcome"], timeline_outcome)

    def test_a_gap_in_the_import_is_never_a_pass_in_the_timeline(self):
        identity = {"run_id": "ext", "case_id": "retry", "replica": 0, "attempt": 1, "generation": 1}
        real = Path(__file__).resolve().parents[1] / "examples/external/real/detox-recovered-2.xml"
        base = {"schema": 1, "runner": "detox", "run_id": "ext", "expected_cases": ["retry"], "exit_code": 0, "cleanup": "verified"}
        # The first of two executions failed, and its report was lost.
        lost = {**base, "executions": 2, "reports": [real.read_text()], "case_map": {"recovery passes on retry": "retry"}}
        extra = {**base, "report_records": [{"id": "retry", "status": "passed"}, {"id": "retry", "status": "passed", "replica": 1}]}
        for request, gap in ((lost, "missing_execution_reports"), (extra, "unplanned_replicas")):
            imported = evaluate_external(request)
            with self.subTest(gap=gap):
                self.assertEqual((imported["outcome"], imported["omissions"]), ("incomplete", [gap]))
                for report in (evaluate({"schema": 1, "imported_results": imported}),
                               evaluate_timeline({"schema": 1, "imported_results": imported, "identity": identity})):
                    self.assertEqual((report["outcome"], [row["step_id"] for row in report["discrepancies"]]),
                                     ("incomplete", [f"imported.{gap}"]))
        # The same holds for a gap that only a later version knows.
        imported = {**evaluate_external({**lost, "executions": 1}), "omissions": ["other_gap"]}
        self.assertEqual(evaluate_timeline({"schema": 1, "imported_results": imported, "identity": identity})["outcome"], "incomplete")

    def test_the_exit_code_of_a_run_does_not_fail_a_case_that_passed(self):
        examples = Path(__file__).resolve().parents[1] / "examples/external"

        def timeline(imported, case, attempt=1, replica=0):
            identity = {"run_id": imported["origin"]["run_id"], "case_id": case, "replica": replica, "attempt": attempt, "generation": 1}
            return evaluate_timeline({"schema": 1, "imported_results": imported, "identity": identity, "cleanup": "verified"})

        # Two real runs that exited 1, because another planned test failed.
        for name in ("import-maestro.json", "import-detox.json"):
            imported = evaluate_external(load_external(examples / name))
            self.assertEqual((imported["runner_exit_code"], imported["outcome"]), (1, "failed"))
            self.assertEqual(evaluate({"schema": 1, "imported_results": imported})["runner"], "failed")
            for row in imported["cases"]:
                with self.subTest(name=name, case=row["case"]):
                    report = timeline(imported, row["case"])
                    self.assertEqual((report["outcome"], report["runner"]),
                                     (row["outcome"], "failed" if row["outcome"] == "failed" else "passed"))
        base = {"schema": 1, "runner": "detox", "run_id": "ext", "expected_cases": ["a", "b"], "exit_code": 1, "cleanup": "verified"}
        passed = [{"id": "a", "status": "passed"}, {"id": "b", "status": "passed"}]
        # Nothing explains this exit code, so it can be about any case.
        report = timeline(evaluate_external({**base, "report_records": passed}), "a")
        self.assertEqual((report["outcome"], report["first_discrepancy"]), ("failed", "runner.exit_code"))
        # A failure that nobody planned explains it, but it is not known what it belongs to.
        unplanned = evaluate_external({**base, "report_records": [*passed, {"id": "x", "status": "failed"}]})
        self.assertEqual(evaluate({"schema": 1, "imported_results": unplanned})["runner"], "failed")
        report = timeline(unplanned, "a")
        self.assertEqual((report["outcome"], report["first_discrepancy"]), ("inconclusive", "imported.unexpected_failures"))
        # Only the code for failed tests is explained by a failed test. A killed retry leaves no report, and may have held any case.
        for runner, code, outcome in (("detox", 1, "passed"), ("maestro", 1, "passed"), ("xctest", 65, "passed"), ("detox", 65, "failed"),
                                      ("detox", 2, "failed"), ("detox", 124, "failed"), ("detox", 137, "failed"), ("detox", -9, "failed")):
            with self.subTest(runner=runner, code=code):
                report = timeline(evaluate_external({**base, "runner": runner, "exit_code": code, "report_records": [
                    passed[0], {"id": "b", "status": "failed"}]}), "a")
                self.assertEqual((report["outcome"], report["runner"]), (outcome, outcome))
        # Two tests are named b, and one of them failed.
        both = {"id": "b", "status": "failed", "attempt": 1}
        for status, outcome in (("error", "passed"), ("passed", "failed")):
            report = timeline(evaluate_external({**base, "report_records": [passed[0], {**both, "status": status}, {**both, "status": "passed"}]}), "a")
            self.assertEqual(report["outcome"], outcome)
        # A failure that a retry repaired does not explain why the whole run failed.
        repaired = [passed[0], both, {"id": "b", "status": "passed", "attempt": 2}]
        self.assertEqual(timeline(evaluate_external({**base, "report_records": repaired}), "a")["outcome"], "failed")
        # The same holds when two tests are named b, and both passed in the last run.
        first = [{**row, "attempt": 1} for row in (*passed, both)]
        for last, outcome in ((("passed", "passed"), "failed"), (("passed", "failed"), "passed"), (("failed", "passed"), "passed")):
            with self.subTest(last=last):
                rows = [*first, *({"id": "b", "status": status, "attempt": 2} for status in last)]
                imported = evaluate_external({**base, "report_records": rows})
                self.assertEqual([row["case"] for row in imported["collisions"]], ["b"])
                self.assertEqual(timeline(imported, "a")["outcome"], outcome)
        # Two test names stand for b. The one that failed was never run again, so it still explains the exit code.
        aliases = evaluate_external({**base, "case_map": {"b one": "b", "b two": "b"}, "report_records": [
            {"id": "a", "status": "passed", "attempt": 1}, {"id": "b one", "status": "failed", "attempt": 1},
            {"id": "b two", "status": "failed", "attempt": 1}, {"id": "b two", "status": "passed", "attempt": 2}]})
        self.assertEqual(timeline(aliases, "a")["outcome"], "passed")
        # The second attempt belongs to b only.
        retried = evaluate_external({**base, "exit_code": 0, "report_records": [
            passed[0], {"id": "b", "status": "failed", "attempt": 1}, {"id": "b", "status": "passed", "attempt": 2}]})
        self.assertEqual([row["attempt"] for row in retried["attempts"] if row["case"] == "b"], [1, 2])
        for imported in (evaluate_external({**base, "report_records": passed}), retried):
            for attempt in (2, 5):
                with self.assertRaisesRegex(ValueError, "mixed attempt identity on attempt"):
                    timeline(imported, "a", attempt)
        # Each replica has attempts of its own.
        replicas = evaluate_external({**base, "exit_code": 0, "expected_cases": ["a"], "replicas": 2, "report_records": [
            {"id": "a", "status": "passed", "replica": 0}, {"id": "a", "status": "failed", "replica": 1, "attempt": 1},
            {"id": "a", "status": "passed", "replica": 1, "attempt": 2}]})
        self.assertEqual([timeline(replicas, "a", *pin)["outcome"] for pin in ((1, 0), (2, 1))], ["passed", "recovered"])
        with self.assertRaisesRegex(ValueError, "mixed attempt identity on attempt"):
            timeline(replicas, "a", 2, 0)
        # A case without any result has no attempt to compare with. It is incomplete, not an invalid request.
        self.assertEqual(timeline(evaluate_external({**base, "exit_code": 0, "report_records": passed[:1]}), "b")["outcome"], "incomplete")

    def test_a_request_cannot_undo_the_failed_cleanup_of_an_import(self):
        identity = {"run_id": "ext", "case_id": "login", "replica": 0, "attempt": 1, "generation": 1}
        base = {"schema": 1, "runner": "detox", "run_id": "ext", "expected_cases": ["login"], "exit_code": 0,
                "report_records": [{"id": "login", "status": "passed"}]}
        failed = evaluate_external({**base, "cleanup": "failed"})
        for report in (evaluate({"schema": 1, "imported_results": failed, "cleanup": "verified"}),
                       evaluate_timeline({"schema": 1, "imported_results": failed, "cleanup": "verified", "identity": identity})):
            self.assertEqual((report["outcome"], report["cleanup"], report["first_discrepancy"]), ("failed", "failed", "cleanup.verify"))
        # A cleanup that the import did not check can still be supplied for one case.
        unknown = evaluate_external(base)
        report = evaluate({"schema": 1, "imported_results": unknown, "cleanup": "verified"})
        self.assertEqual((report["outcome"], report["first_discrepancy"]), ("inconclusive", "imported.cleanup"))
        self.assertEqual(evaluate_timeline({"schema": 1, "imported_results": unknown, "cleanup": "verified", "identity": identity})[
            "outcome"], "passed")

    def test_a_result_this_version_does_not_know_is_never_a_pass(self):
        imported = evaluate_external({
            "schema": 1, "runner": "detox", "run_id": "ext", "expected_cases": ["login"], "exit_code": 0,
            "cleanup": "verified", "report_records": [{"id": "login", "status": "passed"}]})
        self.assertEqual(evaluate({"schema": 1, "imported_results": imported})["outcome"], "passed")
        identity = {"run_id": "ext", "case_id": "login", "replica": 0, "attempt": 1, "generation": 1}
        older = {key: value for key, value in imported["origin"].items() if key != "parser_version"}
        for change, first in (({"outcome": "flaky"}, "imported.outcome"), ({"outcome": None}, "imported.outcome"),
                              ({"cases": [{**imported["cases"][0], "outcome": "flaky"}]}, "login"),
                              ({"origin": older}, "imported.parser_version"),
                              ({"origin": {**older, "parser_version": "1"}}, "imported.parser_version")):
            changed = {**imported, **change}
            with self.subTest(change=change):
                for report in (evaluate({"schema": 1, "imported_results": changed}),
                               evaluate_timeline({"schema": 1, "imported_results": changed, "identity": identity})):
                    self.assertEqual((report["outcome"], [row["step_id"] for row in report["discrepancies"]]), ("inconclusive", [first]))
        # A planned case without a row has no result at all.
        report = evaluate_timeline({"schema": 1, "imported_results": {**imported, "cases": []}, "identity": identity})
        self.assertEqual(report["outcome"], "inconclusive")

    def test_rejects_mismatched_outcome_report_and_redacts_expected_actual(self):
        case = save_case()
        outcome_report = evaluate_outcome(case)
        wrong_receipt = dict(case["receipt"], case_id="other.case")
        with self.assertRaises(ValueError):
            evaluate({"schema": 1, "receipt": wrong_receipt, "outcome_report": outcome_report})
        with self.assertRaises(ValueError):
            evaluate({"schema": 1, "case_id": "other.case", "outcome_report": outcome_report})

        secret_req = {
            "schema": 1,
            "case_id": "fixture.redact",
            "runner": "passed",
            "cleanup": "verified",
            "requirements": [
                {
                    "step": 1,
                    "step_id": "save.count",
                    "status": "failed",
                    "expected": "Bearer topsecret123",
                    "actual": "password=hunter2",
                }
            ],
        }
        explained = evaluate(secret_req)
        text = render_text(explained)
        self.assertNotIn("topsecret123", json.dumps(explained))
        self.assertNotIn("hunter2", json.dumps(explained))
        self.assertNotIn("topsecret123", text)
        self.assertNotIn("hunter2", text)

    def test_outcome_failure_outranks_earlier_network_or_action_failure(self):
        report = evaluate({
            "schema": 1,
            "case_id": "fixture.rank",
            "runner": "passed",
            "cleanup": "verified",
            "events": [
                {"step": 1, "step_id": "net.retry", "kind": "network", "source": "network", "status": "failed"},
                {"step": 3, "step_id": "save.count", "kind": "outcome", "source": "outcome", "status": "failed"},
            ],
        })
        self.assertEqual(report["first_discrepancy"], "save.count")

        frame_failed = evaluate({
            "schema": 1,
            "case_id": "fixture.frame_fail",
            "runner": "passed",
            "cleanup": "verified",
            "events": [
                {"step": 1, "step_id": "frame.capture", "kind": "frame", "source": "frame", "status": "failed"},
            ],
        })
        self.assertEqual(frame_failed["outcome"], "failed")
        self.assertEqual(frame_failed["first_discrepancy"], "frame.capture")
