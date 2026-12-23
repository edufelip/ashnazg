import base64
import contextlib
import copy
import io
import json
import re
import socket
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from scripts.experience import __main__ as cli
from scripts.experience import static_review


def _make_png_bytes(red: int = 12, green: int = 34, blue: int = 56) -> bytes:
    raw = b"\x00" + bytes((red, green, blue, 255))

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _png_data_uri(red: int = 12, green: int = 34, blue: int = 56) -> str:
    encoded = base64.b64encode(_make_png_bytes(red, green, blue)).decode("ascii")
    return f"data:image/png;base64,{encoded}"


BASE_DIGEST = "a" * 64
CAND_DIGEST = "b" * 64


class StaticReviewTests(unittest.TestCase):
    def _base_request(self, **overrides):
        req = {
            "schema": 1,
            "version": "pr-57",
            "base_digest": BASE_DIGEST,
            "candidate_digest": CAND_DIGEST,
            "terminal_verdict": "failed",
            "events": [
                {
                    "step_id": "s0",
                    "kind": "color_change",
                    "case_id": "checkout.total",
                    "message": "header tint shifted",
                },
                {
                    "step_id": "s1",
                    "kind": "assertion_failed",
                    "case_id": "checkout.total",
                    "assertion_id": "assert_total_matches",
                    "message": "expected $42.00 got $45.00",
                    "frame": {
                        "state": "withheld",
                        "export_reviewed": False,
                        "path": "frames/s1.png",
                    },
                },
            ],
        }
        req.update(overrides)
        return req

    def test_worked_example_selects_failed_assertion_with_withheld_frame(self):
        request = self._base_request()
        snapshot = copy.deepcopy(request)
        report = static_review.evaluate(request)

        self.assertEqual(request, snapshot)
        self.assertEqual(report["selected_index"], 1)
        self.assertEqual(report["visible_placeholder"], "withheld")
        self.assertEqual(report["selected_step"]["kind"], "assertion_failed")
        self.assertEqual(report["selected_step"]["assertion_id"], "assert_total_matches")
        self.assertEqual(report["terminal_verdict"], "failed")
        self.assertEqual(report["live_execution"], "not_performed")
        self.assertTrue(report["offline_only"])
        self.assertFalse(report["device_authority"])
        self.assertFalse(report["network_required"])
        self.assertIn("step:s1:frame_withheld", report["missing_evidence"])

    def test_acceptance_offline_html_contains_anchor_unchanged_csp_and_no_urls(self):
        request = self._base_request(
            events=[
                {
                    "step_id": "s0",
                    "kind": "color_change",
                    "case_id": "checkout.total",
                    "message": "color changed on http://runner.local:8080/run?token=supersecret",
                    "frame": {
                        "state": "present",
                        "export_reviewed": True,
                        "side": "pair",
                        "base_data_uri": _png_data_uri(10, 20, 30),
                        "candidate_data_uri": _png_data_uri(200, 30, 40),
                    },
                },
                {
                    "step_id": "s1",
                    "kind": "assertion_failed",
                    "case_id": "checkout.total",
                    "assertion_id": "assert_total_matches",
                    "message": "Bearer secret_tok_999 failed at https://runner.internal/api localhost:9090 127.0.0.1:4444",
                    "frame": {
                        "state": "withheld",
                        "export_reviewed": False,
                        "path": "frames/s1.png",
                    },
                },
            ],
            base_rows=[
                {"case_id": "checkout.total", "replica": 0, "step_id": "s1", "status": "passed",
                 "assertions": [{"id": "assert_total_matches", "status": "passed"}]},
                {"case_id": "guest.home", "replica": 0, "step_id": "home.ready", "status": "passed",
                 "assertions": [{"id": "home_ready", "status": "passed"}]},
            ],
            branch_rows=[
                {"case_id": "checkout.total", "replica": 0, "step_id": "s1", "status": "failed",
                 "assertions": [{"id": "assert_total_matches", "status": "failed"}]},
                {"case_id": "guest.home", "replica": 0, "step_id": "home.ready", "status": "passed",
                 "assertions": [{"id": "home_ready", "status": "passed"}]},
            ],
        )
        report = static_review.evaluate(request)
        doc = static_review.render_html(report)

        self.assertIn("OFFLINE STATIC REVIEW", doc)
        self.assertIn("default-src 'none'; img-src data:; style-src 'unsafe-inline';", doc)
        self.assertIn("@media (max-width: 640px)", doc)
        self.assertIn(".frame-pair", doc)
        self.assertIn('href="#assertion-1-assert_total_matches"', doc)
        self.assertIn('id="assertion-1-assert_total_matches"', doc)
        self.assertIn("Unchanged cases", doc)
        self.assertIn("guest.home", doc)
        self.assertIn("withheld", doc)
        self.assertIn(BASE_DIGEST, doc)
        self.assertIn(CAND_DIGEST, doc)
        self.assertNotIn("http://", doc.lower())
        self.assertNotIn("https://", doc.lower())
        self.assertNotIn("ws://", doc.lower())
        self.assertNotIn("wss://", doc.lower())
        self.assertNotIn("<script", doc.lower())
        self.assertNotIn("supersecret", doc)
        self.assertNotIn("secret_tok_999", doc)
        self.assertNotIn("localhost:9090", doc)
        self.assertNotIn("127.0.0.1:4444", doc)
        self.assertNotIn("supersecret", json.dumps(report))
        self.assertNotIn("runner.local", json.dumps(report))
        self.assertNotIn("runner.internal", json.dumps(report))

    def test_failure_case_html_log_escaped_missing_image_and_unreviewed_frame_downgraded(self):
        png_uri = _png_data_uri(9, 8, 7)
        request = self._base_request(
            events=[
                {
                    "step_id": "log_xss",
                    "kind": "log",
                    "case_id": "security.log",
                    "message": '<script>alert("xss")</script> <img src="https://runner.invalid/x.png" onerror="alert(1)">',
                },
                {
                    "step_id": "unreviewed_img",
                    "kind": "frame_diff",
                    "case_id": "security.frame",
                    "frame": {
                        "state": "present",
                        "export_reviewed": False,
                        "data_uri": png_uri,
                    },
                },
                {
                    "step_id": "missing_img",
                    "kind": "assertion_failed",
                    "case_id": "security.missing",
                    "assertion_id": "img_present",
                    "message": "image missing from bundle",
                    "frame": {
                        "state": "missing",
                        "export_reviewed": True,
                        "path": "frames/missing.png",
                    },
                },
            ]
        )
        report = static_review.evaluate(request)
        doc = static_review.render_html(report)

        self.assertEqual(report["events"][1]["frame"]["state"], "withheld")
        self.assertEqual(report["events"][1]["frame"]["reason"], "export_unreviewed")
        self.assertIsNone(report["events"][1]["frame"].get("data_uri"))
        self.assertEqual(report["selected_index"], 2)
        self.assertEqual(report["visible_placeholder"], "missing")
        self.assertNotIn("<script", doc.lower())
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;", doc)
        self.assertNotIn("https://runner.invalid/x.png", doc)
        self.assertNotIn(png_uri, doc)
        self.assertIn("missing", doc)
        self.assertIn("step:unreviewed_img:frame_withheld", report["missing_evidence"])
        self.assertIn("step:missing_img:frame_missing", report["missing_evidence"])

    def test_evaluate_bundles_uses_diff_bundles_and_preserves_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base_dir = root / "base"
            branch_dir = root / "branch"
            for bundle, rows in (
                (
                    base_dir,
                    [
                        {"case_id": "checkout.pay", "replica": 0, "status": "passed",
                         "assertions": [{"id": "paid", "status": "passed"}]},
                        {"case_id": "settings.open", "replica": 0, "status": "passed",
                         "assertions": [{"id": "opened", "status": "passed"}]},
                    ],
                ),
                (
                    branch_dir,
                    [
                        {"case_id": "checkout.pay", "replica": 0, "status": "failed",
                         "assertions": [{"id": "paid", "status": "failed"}]},
                        {"case_id": "settings.open", "replica": 0, "status": "passed",
                         "assertions": [{"id": "opened", "status": "passed"}]},
                    ],
                ),
            ):
                for idx, row in enumerate(rows):
                    rec = bundle / "recordings" / str(idx)
                    rec.mkdir(parents=True)
                    (rec / "receipt.json").write_text(json.dumps(row), encoding="utf-8")

            report = static_review.evaluate_bundles(
                base_dir,
                branch_dir,
                version="v0.4.0",
                base_digest="1" * 64,
                candidate_digest="2" * 64,
                terminal_verdict="failed",
            )
            self.assertEqual(report["version"], "v0.4.0")
            self.assertEqual(report["base_digest"], "1" * 64)
            self.assertEqual(report["candidate_digest"], "2" * 64)
            self.assertEqual(report["terminal_verdict"], "failed")
            self.assertEqual(report["first_divergence"]["key"], ["checkout.pay", 0, "paid"])
            self.assertIn("settings.open", report["unchanged_cases"])
            self.assertEqual(report["selected_step"]["case_id"], "checkout.pay")

    def test_project_independence_second_app_workspace(self):
        request = {
            "schema": 1,
            "version": "org.acme.ledger-mobile-1.9.0",
            "base_digest": "c" * 64,
            "candidate_digest": "d" * 64,
            "terminal_verdict": "failed",
            "events": [
                {
                    "step_id": "ledger.transfer_confirm",
                    "kind": "assertion_failed",
                    "case_id": "ledger.transfer",
                    "assertion_id": "balance_debited_once",
                    "message": "duplicate debit entry detected",
                    "frame": {
                        "state": "present",
                        "export_reviewed": True,
                        "data_uri": _png_data_uri(1, 2, 3),
                    },
                }
            ],
        }
        report = static_review.evaluate(request)
        doc = static_review.render_html(report)
        self.assertEqual(report["selected_step"]["case_id"], "ledger.transfer")
        self.assertEqual(report["selected_step"]["frame"]["state"], "present")
        self.assertIsNone(report["visible_placeholder"])
        self.assertIn("org.acme.ledger-mobile-1.9.0", doc)
        self.assertIn("balance_debited_once", doc)

    def test_offline_determinism_and_no_network_or_subprocess(self):
        payload = self._base_request(
            events=[
                {
                    "step_id": "s0",
                    "kind": "color_change",
                    "case_id": "flow.main",
                },
                {
                    "step_id": "s1",
                    "kind": "assertion_failed",
                    "case_id": "flow.main",
                    "assertion_id": "main_ok",
                    "frame": {"state": "withheld", "export_reviewed": False},
                },
            ]
        )
        raw_input = json.dumps(payload, sort_keys=True).encode("utf-8")

        def forbid(*_args, **_kwargs):
            raise AssertionError("network or subprocess access forbidden during offline review")

        with mock.patch.object(socket, "socket", side_effect=forbid), \
             mock.patch.object(subprocess, "run", side_effect=forbid), \
             mock.patch.object(subprocess, "Popen", side_effect=forbid):
            outputs = []
            for _ in range(2):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    in_file = root / "request.json"
                    out_json = root / "report.json"
                    out_html = root / "report.html"
                    in_file.write_bytes(raw_input)

                    loaded = static_review.load_review_request(in_file)
                    report = static_review.evaluate(loaded)
                    doc = static_review.render_html(report)
                    static_review.write_report(out_json, report)
                    static_review.write_html_atomic(out_html, doc)

                    self.assertEqual(in_file.read_bytes(), raw_input)
                    outputs.append((out_json.read_bytes(), out_html.read_bytes()))

            self.assertEqual(outputs[0], outputs[1])

    def test_strict_validation_and_symlink_rejection(self):
        # Unknown key
        bad = self._base_request(extra="nope")
        with self.assertRaises(ValueError):
            static_review.evaluate(bad)

        # Invalid schema type (bool)
        with self.assertRaises(ValueError):
            static_review.evaluate(self._base_request(schema=True))

        # Invalid SHA-256
        with self.assertRaises(ValueError):
            static_review.evaluate(self._base_request(base_digest="XYZ"))

        # Non-data:image URL in data_uri
        with self.assertRaises(ValueError):
            static_review.evaluate(
                self._base_request(
                    events=[
                        {
                            "step_id": "s0",
                            "kind": "frame_diff",
                            "frame": {
                                "state": "present",
                                "export_reviewed": True,
                                "data_uri": "https://evil.example/img.png",
                            },
                        }
                    ]
                )
            )

        # Symlink rejection for loader and writer
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real = root / "real.json"
            real.write_text(json.dumps(self._base_request()), encoding="utf-8")
            link = root / "link.json"
            link.symlink_to(real)
            with self.assertRaises(ValueError):
                static_review.load_review_request(link)

            html_target = root / "real.html"
            html_target.write_text("old", encoding="utf-8")
            html_link = root / "link.html"
            html_link.symlink_to(html_target)
            with self.assertRaises(ValueError):
                static_review.write_html_atomic(html_link, "<p>new</p>")

        # Empty events and rows rejected
        with self.assertRaises(ValueError):
            static_review.evaluate(self._base_request(events=[]))

        # Non-finite float rejected
        with self.assertRaises(ValueError):
            static_review.evaluate(
                self._base_request(
                    base_rows=[
                        {"case_id": "a", "replica": 0, "step_id": "s0", "status": "passed",
                         "elapsed_ns": float("nan")}
                    ]
                )
            )

        # Credential literal in identifier rejected
        with self.assertRaisesRegex(ValueError, "credential"):
            static_review.evaluate(self._base_request(version="token:abc123"))

    def test_example_fixture_evaluates_and_renders_cleanly(self):
        fixture = Path("examples/review/static-review.json")
        request = static_review.load_review_request(fixture)
        report = static_review.evaluate(request)
        doc = static_review.render_html(report)

        self.assertEqual(report["selected_index"], 1)
        self.assertEqual(report["visible_placeholder"], "withheld")
        self.assertEqual(report["terminal_verdict"], "failed")
        self.assertIn("guest.home", report["unchanged_cases"])
        self.assertIn("OFFLINE STATIC REVIEW", doc)
        self.assertNotIn("http://", doc.lower())
        self.assertNotIn("https://", doc.lower())
        self.assertNotIn("<script", doc.lower())

    def test_caller_supplied_unchanged_cases_filtered_against_changed_and_failure_events(self):
        request = self._base_request(
            events=[
                {
                    "step_id": "s0",
                    "kind": "assertion_failed",
                    "case_id": "event.only_fail",
                    "assertion_id": "failed_in_event",
                }
            ],
            base_rows=[
                {"case_id": "checkout.total", "replica": 0, "step_id": "s1", "status": "passed",
                 "assertions": [{"id": "total", "status": "passed"}]},
                {"case_id": "guest.home", "replica": 0, "step_id": "home.ready", "status": "passed",
                 "assertions": [{"id": "home_ready", "status": "passed"}]},
            ],
            branch_rows=[
                {"case_id": "checkout.total", "replica": 0, "step_id": "s1", "status": "failed",
                 "assertions": [{"id": "total", "status": "failed"}]},
                {"case_id": "guest.home", "replica": 0, "step_id": "home.ready", "status": "passed",
                 "assertions": [{"id": "home_ready", "status": "passed"}]},
            ],
            unchanged_cases=["checkout.total", "event.only_fail", "guest.home"],
        )
        report = static_review.evaluate(request)
        self.assertEqual(report["unchanged_cases"], ["guest.home"])

    def test_safe_anchor_collisions_produce_unique_ids_and_exact_jump_target(self):
        request = self._base_request(
            events=[
                {
                    "step_id": "step.one",
                    "kind": "color_change",
                    "case_id": "ui.theme",
                    "assertion_id": "foo.bar",
                },
                {
                    "step_id": "step:one",
                    "kind": "assertion_failed",
                    "case_id": "ui.theme",
                    "assertion_id": "foo:bar",
                },
            ]
        )
        report = static_review.evaluate(request)
        doc = static_review.render_html(report)

        self.assertEqual(report["selected_index"], 1)
        self.assertNotEqual(report["events"][0]["anchor_id"], report["events"][1]["anchor_id"])
        self.assertNotEqual(report["events"][0]["step_anchor_id"], report["events"][1]["step_anchor_id"])
        ids = re.findall(r'\bid="([^"]+)"', doc)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn(f'href="#{report["events"][1]["anchor_id"]}"', doc)
        self.assertIn(f'id="{report["events"][1]["anchor_id"]}"', doc)
        self.assertIn(f'id="{report["events"][0]["anchor_id"]}"', doc)

    def test_prose_hash_color_codes_preserved_in_report_and_html(self):
        expected = "Badge background shifted from #1f2937 to #2563eb before assertion."
        fixture = Path("examples/review/static-review.json")
        request = static_review.load_review_request(fixture)
        report = static_review.evaluate(request)
        doc = static_review.render_html(report)

        self.assertEqual(report["events"][0]["message"], expected)
        self.assertIn(expected, doc)

    def test_bare_ipv6_loopback_redacted(self):
        request = self._base_request(
            events=[
                {
                    "step_id": "s0",
                    "kind": "error",
                    "case_id": "net.local",
                    "message": "connect [::1]:8080/runner failed and retry [::1] aborted",
                }
            ]
        )
        report = static_review.evaluate(request)
        doc = static_review.render_html(report)

        self.assertNotIn("[::1]", report["events"][0]["message"])
        self.assertNotIn("[::1]", doc)
        self.assertIn("[REDACTED]", report["events"][0]["message"])

    def test_present_frame_without_inline_uri_downgraded_to_missing(self):
        request = self._base_request(
            events=[
                {
                    "step_id": "no_inline_uri",
                    "kind": "assertion_failed",
                    "case_id": "media.frame",
                    "assertion_id": "frame_rendered",
                    "frame": {
                        "state": "present",
                        "export_reviewed": True,
                        "path": "frames/missing_inline.png",
                    },
                }
            ]
        )
        report = static_review.evaluate(request)
        doc = static_review.render_html(report)

        frame = report["events"][0]["frame"]
        self.assertEqual(frame["state"], "missing")
        self.assertEqual(frame["placeholder"], "missing")
        self.assertEqual(frame["reason"], "inline_frame_missing")
        self.assertEqual(report["visible_placeholder"], "missing")
        self.assertIn("step:no_inline_uri:frame_missing", report["missing_evidence"])
        self.assertIn('<div class="placeholder">missing (inline_frame_missing)</div>', doc)
        self.assertNotIn('<div class="placeholder">present', doc)

    def test_cli_static_review_exit_codes_html_and_large_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1. Fixture with failed outcome -> exit 1 and valid HTML written
            out_html = root / "out.html"
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli.main(["static-review", "examples/review/static-review.json", "--html", str(out_html)])
            self.assertEqual(code, 1, stderr.getvalue())
            self.assertTrue(out_html.is_file())
            html_doc = out_html.read_text(encoding="utf-8")
            self.assertIn("OFFLINE STATIC REVIEW", html_doc)
            self.assertIn("Badge background shifted from #1f2937 to #2563eb before assertion.", html_doc)
            parsed = json.loads(stdout.getvalue())
            self.assertEqual(parsed["outcome"], "failed")

            # 2. Passing review request -> exit 0
            passing_path = root / "passing.json"
            passing_req = {
                "schema": 1,
                "version": "pr-pass",
                "base_digest": BASE_DIGEST,
                "candidate_digest": CAND_DIGEST,
                "terminal_verdict": "passed",
                "events": [
                    {
                        "step_id": "s0",
                        "kind": "assertion_passed",
                        "case_id": "guest.home",
                        "assertion_id": "home_ready",
                        "message": "ok",
                    }
                ],
            }
            passing_path.write_text(json.dumps(passing_req), encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli.main(["static-review", str(passing_path)])
            self.assertEqual(code, 0, stderr.getvalue())
            self.assertEqual(json.loads(stdout.getvalue())["outcome"], "passed")

            # 3. Invalid JSON/schema -> exit 2
            bad_json = root / "bad.json"
            bad_json.write_text("{not valid json", encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli.main(["static-review", str(bad_json)])
            self.assertEqual(code, 2)

            bad_schema = root / "bad_schema.json"
            bad_schema.write_text(json.dumps({"schema": 99}), encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli.main(["static-review", str(bad_schema)])
            self.assertEqual(code, 2)

            # 4. Symlink input -> exit 2
            link = root / "link.json"
            link.symlink_to(passing_path)
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli.main(["static-review", str(link)])
            self.assertEqual(code, 2)

            # 5. >1 MiB valid payload succeeds via CLI
            large_path = root / "large.json"
            padding = "A" * (1_200_000)
            large_data_uri = f"data:image/png;base64,{padding}"
            large_req = {
                "schema": 1,
                "version": "pr-large",
                "base_digest": BASE_DIGEST,
                "candidate_digest": CAND_DIGEST,
                "terminal_verdict": "passed",
                "events": [
                    {
                        "step_id": "s_large",
                        "kind": "assertion_passed",
                        "case_id": "media.large",
                        "assertion_id": "large_ok",
                        "frame": {
                            "state": "present",
                            "export_reviewed": True,
                            "data_uri": large_data_uri,
                        },
                    }
                ],
            }
            raw_large = json.dumps(large_req).encode("utf-8")
            self.assertGreater(len(raw_large), 1024 * 1024)
            large_path.write_bytes(raw_large)
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli.main(["static-review", str(large_path)])
            self.assertEqual(code, 0, stderr.getvalue())
            self.assertEqual(json.loads(stdout.getvalue())["outcome"], "passed")


if __name__ == "__main__":
    unittest.main()
