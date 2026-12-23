import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts.experience.__main__ import main
from scripts.experience.save_demo import (
    default_request,
    evaluate,
    run_sqlite_demo,
    run_temp_sqlite_demo,
)
from scripts.suite_io import decode, encode, read
from tests.fixtures.experience.checks import repeat

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class SaveDemoTests(unittest.TestCase):
    def test_worked_example_three_modes_produce_passed_failed_inconclusive(self):
        report = evaluate({
            "schema": 1,
            "modes": ["persist", "discard", "unavailable"],
        })
        self.assertEqual(report["schema"], 1)
        self.assertTrue(report["simulated"])
        self.assertEqual(report["execution_kind"], "offline_save_demo")
        self.assertFalse(report["live_backend"])
        self.assertEqual(report["live_execution"], "not_performed")
        self.assertEqual(report["modes"], ["persist", "discard", "unavailable"])
        self.assertEqual(report["outcomes"], ["passed", "failed", "inconclusive"])

        by_mode = {item["mode"]: item for item in report["results"]}
        for mode in ("persist", "discard", "unavailable"):
            item = by_mode[mode]
            self.assertEqual(item["ui_toast"], "Saved")
            self.assertEqual(item["service"]["mode"], "simulated")
            self.assertEqual(item["service"]["status_codes"], [200])
            self.assertEqual(item["explanation"]["runner"], "passed")
            self.assertTrue(item["explanation"]["next_check"]["read_only"])

        self.assertEqual(by_mode["persist"]["outcome_report"]["matching_rows"], 1)
        self.assertEqual(by_mode["persist"]["outcome_report"]["changes"]["outcome"], "passed")
        self.assertEqual(by_mode["discard"]["outcome_report"]["matching_rows"], 0)
        self.assertEqual(by_mode["discard"]["explanation"]["first_discrepancy"], "persistence.count")
        self.assertIn("Outcome: failed (first discrepancy: persistence.count)", by_mode["discard"]["explanation_text"])
        self.assertIsNone(by_mode["unavailable"]["outcome_report"]["matching_rows"])
        self.assertEqual(by_mode["unavailable"]["outcome_report"]["reason"], "unavailable")
        self.assertIn("observer", by_mode["unavailable"]["explanation"]["missing"])

    def test_failure_case_disabled_reader_never_turns_green_despite_toast_and_repeated_http_200(self):
        report = evaluate({
            "schema": 1,
            "mode": "unavailable",
            "http_requests": 5,
        })
        self.assertEqual(report["ui_toast"], "Saved")
        self.assertEqual(report["service"]["status_codes"], [200, 200, 200, 200, 200])
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["outcome_report"]["runner"], "passed")
        self.assertEqual(report["outcome_report"]["persistence"], "inconclusive")
        self.assertEqual(report["outcome_report"]["changes"]["outcome"], "inconclusive")
        self.assertEqual(report["explanation"]["outcome"], "inconclusive")
        self.assertIn("Outcome: inconclusive", report["explanation_text"])

    def test_sqlite_file_backed_reopen_matches_in_memory_and_preserves_db_bytes(self):
        for mode, expected in [("persist", "passed"), ("discard", "failed"), ("unavailable", "inconclusive")]:
            with self.subTest(mode=mode):
                req = default_request(mode)
                memory_report = evaluate(req)
                reports = []
                for _ in range(2):
                    with tempfile.TemporaryDirectory() as tmp:
                        db_path = Path(tmp).resolve() / "demo.sqlite"
                        with patch("socket.socket", side_effect=AssertionError), \
                                patch("subprocess.Popen", side_effect=AssertionError):
                            sqlite_report = run_sqlite_demo(req, db_path)
                        self.assertEqual(sqlite_report, memory_report)
                        self.assertEqual(sqlite_report["outcome"], expected)
                        self.assertTrue(db_path.is_file())
                        reports.append(sqlite_report)
                self.assertEqual(reports[0], reports[1])

    def test_project_independence_unrelated_record_type_and_string_key(self):
        custom = {
            "schema": 1,
            "modes": ["persist", "discard", "unavailable"],
            "case_id": "ledger.invoice.survives-reopen",
            "actor": "clerk",
            "unrelated_actor": "auditor",
            "collection": "invoices",
            "resource_key": "inv-2026-09",
            "field": "state",
            "saved_value": "posted",
            "unrelated_value": "archived",
            "route": "/invoices/save",
            "service_id": "ledger-sim",
        }
        report = evaluate(custom)
        self.assertEqual(report["outcomes"], ["passed", "failed", "inconclusive"])
        self.assertEqual(report["results"][1]["explanation"]["case_id"], "ledger.invoice.survives-reopen")
        self.assertEqual(report["results"][1]["service"]["service_id"], "ledger-sim")
        self.assertEqual(report["results"][1]["service"]["routes"], ["/invoices/save"])

        # File-backed SQLite must handle string keys identically to integer keys.
        for mode, expected in [("persist", "passed"), ("discard", "failed"), ("unavailable", "inconclusive")]:
            single = {k: v for k, v in custom.items() if k != "modes"}
            single["mode"] = mode
            with tempfile.TemporaryDirectory() as tmp:
                sqlite_report = run_sqlite_demo(single, Path(tmp).resolve() / "custom.sqlite")
                self.assertEqual(sqlite_report["outcome"], expected)
                self.assertEqual(sqlite_report, evaluate(single))

    def test_rejects_invalid_inputs_and_credential_literals(self):
        for bad in (
            {"schema": True, "mode": "persist"},
            {"schema": 1, "mode": "unknown"},
            {"schema": 1, "mode": "persist", "modes": ["persist"]},
            {"schema": 1, "modes": []},
            {"schema": 1, "mode": "persist", "http_requests": True},
            {"schema": 1, "mode": "persist", "http_requests": 0},
            {"schema": 1, "mode": "persist", "actor": "A", "unrelated_actor": "A"},
            {"schema": 1, "mode": "persist", "actor": "bearer:secret"},
            {"schema": 1, "mode": "persist", "route": "http://example.com/save"},
            {"schema": 1, "mode": "persist", "resource_key": True},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                evaluate(bad)

    def test_cli_is_deterministic_offline_and_supports_mode_text_and_sqlite_flags(self):
        fixture = decode(read(EXAMPLES / "demos" / "save-demo-discard.json"))
        repeat(self, "save-demo", fixture, evaluate, 1)

        passing = dict(fixture, mode="persist")
        repeat(self, "save-demo", passing, evaluate, 0)

        for mode, expected_code, snippet in (
            ("persist", 0, "Outcome: passed"),
            ("discard", 1, "Outcome: failed (first discrepancy: persistence.count)"),
            ("unavailable", 1, "Outcome: inconclusive"),
        ):
            with self.subTest(mode=mode):
                out = io.StringIO()
                with patch("socket.socket", side_effect=AssertionError), \
                        patch("subprocess.Popen", side_effect=AssertionError), redirect_stdout(out):
                    code = main(["save-demo", "--mode", mode, "--text", "--sqlite"])
                self.assertEqual(code, expected_code)
                self.assertIn(snippet, out.getvalue())

        # Verify request file bytes stay unchanged even with --sqlite.
        with tempfile.TemporaryDirectory() as tmp:
            req_path = Path(tmp) / "demo.json"
            original = encode(fixture)
            req_path.write_bytes(original)
            out = io.StringIO()
            with patch("socket.socket", side_effect=AssertionError), \
                    patch("subprocess.Popen", side_effect=AssertionError), redirect_stdout(out):
                self.assertEqual(main(["save-demo", str(req_path), "--sqlite"]), 1)
            self.assertEqual(req_path.read_bytes(), original)

        # --all runs all three modes and emits JSON or --text deterministically.
        out = io.StringIO()
        with patch("socket.socket", side_effect=AssertionError), \
                patch("subprocess.Popen", side_effect=AssertionError), redirect_stdout(out):
            self.assertEqual(main(["save-demo", "--all", "--sqlite"]), 1)
        batch_json = json.loads(out.getvalue())
        self.assertEqual(batch_json["outcomes"], ["passed", "failed", "inconclusive"])

        # Missing or conflicting CLI selectors fail closed with exit 2.
        for bad_args in (["save-demo"], ["save-demo", "--mode", "persist", "--all"]):
            with self.subTest(bad_args=bad_args):
                err = io.StringIO()
                with redirect_stderr(err):
                    self.assertEqual(main(bad_args), 2)

    def test_sqlite_handles_relative_paths_symlinked_tmpdir_and_rejects_user_symlinks(self):
        # Batch run_sqlite_demo and relative db_path both work cleanly.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            batch_dir = root / "batch"
            batch_dir.mkdir()
            batch_req = {"schema": 1, "modes": ["persist", "discard", "unavailable"]}
            batch_report = run_sqlite_demo(batch_req, batch_dir)
            self.assertEqual(batch_report["outcomes"], ["passed", "failed", "inconclusive"])
            self.assertEqual(batch_report, evaluate(batch_req))

            rel_dir = root / "rel"
            rel_dir.mkdir()
            old_cwd = Path.cwd()
            try:
                os.chdir(rel_dir)
                rel_report = run_sqlite_demo(default_request("persist"), "relative.sqlite")
                self.assertEqual(rel_report["outcome"], "passed")
                self.assertTrue((rel_dir / "relative.sqlite").is_file())
            finally:
                os.chdir(old_cwd)

            # Symlinked TMPDIR (macOS /var -> /private/var shape) works in run_temp_sqlite_demo.
            real_tmp = root / "real_tmp"
            real_tmp.mkdir()
            sym_tmp = root / "sym_tmp"
            sym_tmp.symlink_to(real_tmp, target_is_directory=True)
            with patch.dict(os.environ, {"TMPDIR": str(sym_tmp)}):
                temp_report = run_temp_sqlite_demo(default_request("persist"))
                self.assertEqual(temp_report["outcome"], "passed")

            # Caller-supplied symlinked parent or target file is still rejected.
            with self.assertRaises(ValueError):
                run_sqlite_demo(default_request("persist"), sym_tmp / "escape.sqlite")
            target_link = root / "link.sqlite"
            target_link.symlink_to(root / "target.sqlite")
            with self.assertRaises(ValueError):
                run_sqlite_demo(default_request("persist"), target_link)
