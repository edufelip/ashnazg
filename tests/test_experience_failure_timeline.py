import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts.experience.__main__ import main
from scripts.experience.explain_run import evaluate as evaluate_explain
from scripts.experience.external_results import evaluate as evaluate_external
from scripts.experience.failure_timeline import evaluate, load_native_attempt, render_html, write_html_atomic
from scripts.suite_evidence import FIELDS, verify
from scripts.suite_io import decode, encode, read, sha
from scripts.suite_runner import run_suite
from tests.fixtures.experience.checks import repeat
from tests.test_suite_runner import Worker, suite

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class FailureTimelineTests(unittest.TestCase):
    def test_worked_example_leads_with_missing_save_over_earlier_frame_drift(self):
        request = {
            "schema": 1,
            "identity": {
                "run_id": "run-1",
                "case_id": "fixture.record.survives-reopen",
                "replica": 0,
                "attempt": 1,
                "generation": 1,
            },
            "runner": "passed",
            "cleanup": "verified",
            "image": None,
            "events": [
                {
                    "step": 1,
                    "step_id": "frame_color_changed",
                    "kind": "frame",
                    "source": "frame",
                    "status": "changed",
                    "timestamp_ns": 100,
                },
                {
                    "step": 3,
                    "step_id": "save.count",
                    "kind": "outcome",
                    "source": "outcome",
                    "status": "failed",
                    "timestamp_ns": 300,
                    "expected": 1,
                    "actual": 0,
                },
            ],
        }
        report = evaluate(request)
        self.assertEqual(report["first_discrepancy"], "save.count")
        self.assertEqual(report["step"], 3)
        self.assertEqual(report["image"], "missing")
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual([e["step"] for e in report["events"]], [1, 3])
        self.assertEqual(report["first_discrepancy_detail"]["expected"], 1)
        self.assertEqual(report["first_discrepancy_detail"]["actual"], 0)

    def test_rejects_mixed_attempt_identities(self):
        base = {
            "schema": 1,
            "identity": {
                "run_id": "run-1",
                "case_id": "fixture.a",
                "replica": 0,
                "attempt": 1,
                "generation": 1,
            },
            "runner": "passed",
            "cleanup": "verified",
            "events": [
                {
                    "step": 1,
                    "step_id": "save.count",
                    "kind": "outcome",
                    "source": "outcome",
                    "status": "failed",
                    "identity": {
                        "run_id": "run-1",
                        "case_id": "fixture.a",
                        "replica": 0,
                        "attempt": 2,
                        "generation": 1,
                    },
                }
            ],
        }
        with self.assertRaisesRegex(ValueError, "mixed attempt"):
            evaluate(base)

    def test_html_viewer_is_offline_escaped_and_highlights_first_contradiction(self):
        request = decode(read(EXAMPLES / "explain" / "dropped-write.json"))
        request["events"][0]["label"] = '<script>alert("xss")</script><b>tint</b>'
        request["attachments"] = [
            {
                "kind": "diagnostic",
                "path": "logs/app.log",
                "state": "withheld",
                "bytes": 128,
            }
        ]
        timeline = evaluate(request)
        document = render_html(timeline)
        self.assertIn("Content-Security-Policy", document)
        self.assertIn("default-src 'none'", document)
        self.assertNotIn("http://", document)
        self.assertNotIn("https://", document)
        self.assertNotIn("file://", document)
        self.assertNotIn('<script>alert("xss")</script>', document)
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;", document)
        self.assertIn("save.count", document)
        self.assertIn("withheld", document)
        self.assertIn("missing", document)
        self.assertIn('data-selected="true"', document)
        self.assertIn("selectStep", document)

    def test_project_independence_custom_ids_agree_between_explain_and_timeline(self):
        request = {
            "schema": 1,
            "identity": {
                "run_id": "queue-run-9",
                "case_id": "queue.job.durable",
                "replica": 0,
                "attempt": 1,
                "generation": 1,
            },
            "runner": "passed",
            "cleanup": "verified",
            "image": None,
            "events": [
                {
                    "step": 1,
                    "step_id": "paint.shift",
                    "kind": "frame",
                    "source": "frame",
                    "status": "changed",
                    "timestamp_ns": 10,
                },
                {
                    "step": 5,
                    "step_id": "queue.ack",
                    "kind": "outcome",
                    "source": "outcome",
                    "status": "failed",
                    "timestamp_ns": 50,
                    "expected": 1,
                    "actual": 0,
                },
            ],
        }
        timeline = evaluate(request)
        explained = evaluate_explain(request)
        self.assertEqual(timeline["first_discrepancy"], "queue.ack")
        self.assertEqual(explained["first_discrepancy"], "queue.ack")
        self.assertEqual(timeline["step"], 5)
        self.assertEqual(timeline["image"], "missing")

    def test_loads_native_verified_bundle_without_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "run"
            shared = {"calls": [], "mutex": threading.Lock(), "busy": set()}
            result = run_suite(suite(1), root, [Worker(shared)])
            self.assertEqual(result["status"], "passed")
            original = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
            req = load_native_attempt(
                root,
                result["run_id"],
                result["manifest_sha256"],
                case_id="case0",
                replica=0,
            )
            timeline = evaluate(req)
            self.assertEqual(timeline["provenance"], "native_verified")
            self.assertEqual(timeline["runner"], "passed")
            self.assertEqual(timeline["cleanup"], "verified")
            self.assertEqual(timeline["outcome"], "passed")
            self.assertIsNone(timeline["first_discrepancy"])
            self.assertEqual({p: p.read_bytes() for p in root.rglob("*") if p.is_file()}, original)
            self.assertEqual(verify(root, result["run_id"], result["manifest_sha256"])["status"], "passed")

            # Tampering with a recording must fail closed rather than claiming native_verified.
            (root / "recordings" / "0" / "events.jsonl").write_bytes(b'{"tampered":true}\n')
            with self.assertRaises(ValueError):
                load_native_attempt(
                    root,
                    result["run_id"],
                    result["manifest_sha256"],
                    case_id="case0",
                    replica=0,
                )

    def test_flags_cross_clock_domain_events(self):
        report = evaluate({
            "schema": 1,
            "identity": {
                "run_id": "run-clock",
                "case_id": "fixture.clock",
                "replica": 0,
                "attempt": 1,
                "generation": 1,
            },
            "clock_domain": "host_monotonic",
            "runner": "passed",
            "cleanup": "verified",
            "events": [
                {
                    "step": 1,
                    "step_id": "guest.tap",
                    "kind": "action",
                    "source": "guest",
                    "status": "observed",
                    "timestamp_ns": 500,
                    "clock_domain": "guest_wall",
                }
            ],
        })
        self.assertTrue(report["events"][0]["clock_mismatch"])
        self.assertEqual(report["outcome"], "passed")

    def test_native_loader_rejects_bundle_tamper_handles_tombstone_and_sanitizes_event_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "run"
            shared = {"calls": [], "mutex": threading.Lock(), "busy": set()}
            result = run_suite(suite(1), root, [Worker(shared)])
            (root / "99.result").write_bytes(b"{}\n")
            with self.assertRaises(ValueError):
                load_native_attempt(root, result["run_id"], result["manifest_sha256"], case_id="case0", replica=0)

        # Tombstoned blocked case should load cleanly.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "blocked-run"
            plan = suite(2)
            plan["cases"]["case1"]["needs"] = ["case0"]
            workload = {k: plan[k] for k in ("cases", "inputs", "platform")}
            plan["workload_sha256"] = sha(encode(workload))
            shared = {"calls": [], "mutex": threading.Lock(), "busy": set()}
            result = run_suite(plan, root, [Worker(shared, error="failure")])
            req = load_native_attempt(root, result["run_id"], result["manifest_sha256"], case_id="case1", replica=0)
            tl = evaluate(req)
            self.assertEqual(tl["runner"], "blocked")
            self.assertEqual(tl["outcome"], "inconclusive")
            self.assertEqual(tl["first_discrepancy"], "tombstone.blocked")

        # Non-identifier event payload.id (spaces/slashes) in native recording should not crash evaluate().
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "nonid-run"
            shared = {"calls": [], "mutex": threading.Lock(), "busy": set()}

            class SpaceIdWorker(Worker):
                def perform(self, case, cancelled):
                    return "passed", [{"id": "visible", "status": "passed"}]

            result = run_suite(suite(1), root, [SpaceIdWorker(shared)])
            rec_events = root / "recordings" / "0" / "events.jsonl"
            new_events = b'{"index":0,"kind":"action","payload":{"id":"tap / with spaces"}}\n'
            rec_events.write_bytes(new_events)
            res_path = root / "0.result"
            res = decode(read(res_path))
            res["recording"]["events.jsonl"] = sha(new_events)
            res_path.write_bytes(encode(res))
            req = load_native_attempt(root, result["run_id"], result["manifest_sha256"], case_id="case0", replica=0)
            tl = evaluate(req)
            self.assertEqual(tl["outcome"], "passed")
            self.assertTrue(any(ev["step_id"] == "action.0" for ev in tl["events"]))

    def test_imported_results_are_isolated_to_pinned_case_and_never_promote_inconclusive(self):
        sidecar = evaluate_external({
            "schema": 1,
            "runner": "detox",
            "run_id": "r1",
            "expected_cases": ["login", "search"],
            "exit_code": 0,
            "cleanup": "verified",
            "report_records": [
                {"id": "login", "status": "passed"},
                {"id": "search", "status": "failed"},
            ],
        })
        tl_login = evaluate({
            "schema": 1,
            "identity": {"run_id": "r1", "case_id": "login", "replica": 0, "attempt": 1, "generation": 1},
            "imported_results": sidecar,
        })
        self.assertEqual(tl_login["outcome"], "passed")
        self.assertIsNone(tl_login["first_discrepancy"])

        # Whatever another planned case did, it is its own result.
        for others in ([], [{"id": "search", "status": "skipped"}], [{"id": "search", "status": "passed", "attempt": 1}] * 2,
                       [{"id": "search", "status": "failed", "attempt": 1}, {"id": "search", "status": "passed", "attempt": 2}]):
            imported = evaluate_external({
                "schema": 1, "runner": "detox", "run_id": "r1", "expected_cases": ["login", "search"], "exit_code": 0,
                "cleanup": "verified", "report_records": [{"id": "login", "status": "passed"}, *others]})
            self.assertNotEqual(imported["outcome"], "passed")
            with self.subTest(others=others):
                report = evaluate({"schema": 1, "imported_results": imported, "identity": tl_login["identity"]})
                self.assertEqual((report["outcome"], report["discrepancies"]), ("passed", []))

        with self.assertRaisesRegex(ValueError, "mixed attempt"):
            evaluate({
                "schema": 1,
                "identity": {"run_id": "r1", "case_id": "unknown_case", "replica": 0, "attempt": 1, "generation": 1},
                "imported_results": sidecar,
            })

        inconclusive_sidecar = evaluate_external({
            "schema": 1,
            "runner": "detox",
            "run_id": "r2",
            "expected_cases": ["login"],
            "exit_code": 0,
            "cleanup": "verified",
            "report_records": [
                {"id": "login", "status": "skipped", "attempt": 1},
                {"id": "login", "status": "passed", "attempt": 2},
            ],
        })
        tl_inc = evaluate({
            "schema": 1,
            "identity": {"run_id": "r2", "case_id": "login", "replica": 0, "attempt": 1, "generation": 1},
            "imported_results": inconclusive_sidecar,
        })
        self.assertEqual(tl_inc["outcome"], "inconclusive")
        self.assertEqual(tl_inc["first_discrepancy"], "login")

    def test_receipt_frame_attachments_set_present_or_withheld_image_state(self):
        base_receipt = {
            "schema": 1,
            "run_id": "r1",
            "manifest_sha256": "a" * 64,
            "case_id": "fixture.a",
            "replica": 0,
            "attempt": 1,
            "worker_id": "w0",
            "session_id": "s0",
            "generation": 1,
            "backend": "adb",
            "mode": "fresh",
            "status": "passed",
            "assertions": [{"id": "visible", "status": "passed"}],
            "diagnostics": [],
        }
        identity = {k: base_receipt[k] for k in ("run_id", "case_id", "replica", "attempt", "generation")}

        retained = dict(
            base_receipt,
            attachments=[{"kind": "frame", "path": "frames/a.png", "retained": True, "sha256": "b" * 64, "bytes": 42}],
        )
        self.assertEqual(
            evaluate({"schema": 1, "identity": identity, "receipt": retained, "cleanup": "verified"})["image"],
            "present",
        )

        withheld = dict(
            base_receipt,
            attachments=[{"kind": "frame", "path": None, "retained": False, "sha256": "b" * 64, "bytes": 42}],
        )
        self.assertEqual(
            evaluate({"schema": 1, "identity": identity, "receipt": withheld, "cleanup": "verified"})["image"],
            "withheld",
        )

    def test_render_html_rejects_nan_and_write_html_blocks_symlinked_parents(self):
        tl = evaluate(decode(read(EXAMPLES / "explain" / "dropped-write.json")))
        tl["events"][0]["actual"] = float("nan")
        with self.assertRaises(ValueError):
            render_html(tl)

        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "outside"
            outside.mkdir()
            link_dir = Path(tmp) / "link"
            link_dir.symlink_to(outside, target_is_directory=True)
            with self.assertRaises(ValueError):
                write_html_atomic(link_dir / "timeline.html", "<html></html>")

    def test_cli_is_deterministic_offline_and_writes_html(self):
        fixture = decode(read(EXAMPLES / "explain" / "dropped-write.json"))
        repeat(self, "timeline", fixture, evaluate, 1)

        with tempfile.TemporaryDirectory() as tmp:
            req_path = Path(tmp) / "req.json"
            html_path = Path(tmp) / "timeline.html"
            original = encode(fixture)
            req_path.write_bytes(original)
            out = io.StringIO()
            with patch("socket.socket", side_effect=AssertionError), \
                    patch("subprocess.Popen", side_effect=AssertionError), redirect_stdout(out):
                code = main(["timeline", str(req_path), "--html", str(html_path)])
            self.assertEqual(code, 1)
            self.assertTrue(html_path.is_file())
            self.assertIn("save.count", html_path.read_text(encoding="utf-8"))
            self.assertEqual(req_path.read_bytes(), original)
