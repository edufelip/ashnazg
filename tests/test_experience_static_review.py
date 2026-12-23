"""Tests for offline static PR review walkthroughs (L06)."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import socket
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.experience import static_review
from scripts.experience.__main__ import main as cli_main
from tests.fixtures.experience.checks import repeat
import contextlib
import io


_BASE_DIGEST = "0" * 64
_CAND_DIGEST = "1" * 64
_FRAME_SHA = "a" * 64
_EXAMPLE_PATH = Path(__file__).resolve().parent.parent / "examples" / "debugging" / "static-review.json"


def _worked_request() -> dict:
    return {
        "schema": 1,
        "version": "v1.2.3-review",
        "base_digest": _BASE_DIGEST,
        "candidate_digest": _CAND_DIGEST,
        "verdict": "failed",
        "cases": [
            {
                "case_id": "checkout_submit",
                "base_status": "passed",
                "candidate_status": "failed",
                "events": [
                    {
                        "step_id": "step_color",
                        "kind": "color_change",
                        "status": "observed",
                        "message": "accent tint changed",
                    },
                    {
                        "step_id": "step_assert",
                        "kind": "assertion_failed",
                        "status": "failed",
                        "assertion_id": "assert_total_visible",
                        "message": "total label missing",
                        "candidate_frame": {
                            "state": "withheld",
                            "reason": "redacted_screen",
                        },
                    },
                ],
            },
            {
                "case_id": "settings_unchanged",
                "base_status": "passed",
                "candidate_status": "passed",
                "events": [
                    {
                        "step_id": "step_settings_ok",
                        "kind": "step_passed",
                        "status": "passed",
                    }
                ],
            },
        ],
    }


class StaticReviewTests(unittest.TestCase):
    def test_worked_example_selects_failed_assertion_over_color_change(self) -> None:
        report = static_review.evaluate(_worked_request())
        self.assertEqual(report["selected_case_id"], "checkout_submit")
        self.assertEqual(report["selected_index"], 1)
        self.assertEqual(report["selected_step_id"], "step_assert")
        self.assertEqual(report["selected_assertion_id"], "assert_total_visible")
        self.assertEqual(report["visible_placeholder"], "withheld")
        self.assertEqual(report["changed_cases"], ["checkout_submit"])
        self.assertEqual(report["unchanged_cases"], ["settings_unchanged"])
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["live_execution"], "not_performed")

    def test_example_json_file_is_valid_and_offline(self) -> None:
        data = json.loads(_EXAMPLE_PATH.read_text(encoding="utf-8"))
        report = static_review.evaluate(data)
        self.assertEqual(report["selected_index"], 1)
        self.assertEqual(report["visible_placeholder"], "withheld")
        self.assertEqual(report["unchanged_cases"], ["profile_open"])
        doc = static_review.render_html(report)
        self.assertEqual(hashlib.sha256(doc.encode("utf-8")).hexdigest(), report["html_sha256"])
        self.assertNotIn("<script", doc.casefold())
        self.assertNotIn("http://", doc.casefold())
        self.assertNotIn("https://", doc.casefold())

    def test_acceptance_offline_html_structure(self) -> None:
        report = static_review.evaluate(_worked_request())
        doc = static_review.render_html(report)
        self.assertIn("OFFLINE STATIC REVIEW — NO LIVE DEVICE OR RUNNER CONNECTION", doc)
        self.assertIn(
            'content="default-src \'none\'; img-src data:; style-src \'unsafe-inline\'"',
            doc,
        )
        self.assertNotIn("<script", doc.casefold())
        self.assertNotIn("http://", doc.casefold())
        self.assertNotIn("https://", doc.casefold())
        self.assertIn("@media (max-width: 640px)", doc)
        self.assertIn('href="#case-checkout_submit-step-1"', doc)
        self.assertIn('id="case-checkout_submit-step-1"', doc)
        self.assertIn("settings_unchanged", doc)

    def test_failure_case_escapes_html_log_and_withholds_frame(self) -> None:
        req = _worked_request()
        req["cases"][0]["events"][1]["message"] = (
            "<script>alert('xss')</script><img src=\"https://runner.invalid/x\">"
        )
        report = static_review.evaluate(req)
        doc = static_review.render_html(report)
        self.assertNotIn("<script>", doc.casefold())
        self.assertNotIn('<img src="https://', doc.casefold())
        self.assertNotIn("https://", doc.casefold())
        self.assertIn("&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;", doc)
        self.assertIn("frame withheld (offline placeholder)", doc)

    def test_failure_case_rejects_external_runner_url_in_asset(self) -> None:
        for bad_url in (
            "https://runner.invalid/frame.png",
            "http://runner.invalid/frame.png",
            "file:///tmp/frame.png",
            "//runner.invalid/frame.png",
        ):
            req = _worked_request()
            req["cases"][0]["events"][1]["candidate_frame"] = {
                "state": "present",
                "asset": bad_url,
            }
            with self.assertRaises(ValueError, msg=bad_url):
                static_review.evaluate(req)

    def test_failure_case_scrubs_secrets_and_paths(self) -> None:
        req = _worked_request()
        req["cases"][0]["events"][1]["message"] = (
            "Bearer secret-tok-123 api_key=mykey999 passwd=hunter2 "
            "user@example.com /Users/dev/secret.txt"
        )
        report = static_review.evaluate(req)
        msg = report["cases"][0]["events"][1]["message"]
        doc = static_review.render_html(report)
        for leaked in ("secret-tok-123", "mykey999", "hunter2", "user@example.com", "/Users/dev/secret.txt"):
            self.assertNotIn(leaked, msg)
            self.assertNotIn(leaked, doc)

    def test_failure_case_scrubs_quoted_secrets_and_auth_schemes(self) -> None:
        req = _worked_request()
        req["cases"][0]["events"][0]["message"] = (
            'basic check failed; payload {"api_key": "json-secret-999", "token": "json-tok-888"}'
        )
        req["cases"][0]["events"][1]["message"] = (
            'api_key="my-secret-123" password=\'hunter2\' '
            'Bearer "secret-tok-123" Authorization: Basic dXNlcjpwYXNz; '
            'Authorization: Digest username="Mufasa", realm="test@host.com", response="6629fae49"'
        )
        report = static_review.evaluate(req)
        msg0 = report["cases"][0]["events"][0]["message"]
        msg1 = report["cases"][0]["events"][1]["message"]
        doc = static_review.render_html(report)
        self.assertIn("basic check failed", msg0)
        for leaked in (
            "json-secret-999",
            "json-tok-888",
            "my-secret-123",
            "hunter2",
            "secret-tok-123",
            "dXNlcjpwYXNz",
            "Mufasa",
            "6629fae49",
        ):
            self.assertNotIn(leaked, msg0)
            self.assertNotIn(leaked, msg1)
            self.assertNotIn(leaked, doc)

    def test_failure_case_scrubs_escaped_quotes_in_json_secrets_and_auth(self) -> None:
        req = _worked_request()
        req["cases"][0]["events"][0]["message"] = (
            '{"Authorization": "Digest username=\\"Mufasa\\", realm=\\"test@host.com\\", response=\\"6629fae49\\"", "ok": true}'
        )
        req["cases"][0]["events"][1]["message"] = (
            '{"api_key": "foo\\"bar-secret", "token": "escaped\\\\", "keep": "ok"}'
        )
        req["cases"][1]["events"][0]["message"] = 'Bearer "foo\\"bar-tok"'
        report = static_review.evaluate(req)
        msg0 = report["cases"][0]["events"][0]["message"]
        msg1 = report["cases"][0]["events"][1]["message"]
        msg2 = report["cases"][1]["events"][0]["message"]
        doc = static_review.render_html(report)

        self.assertIn('"ok": true', msg0)
        parsed0 = json.loads(msg0)
        self.assertEqual(parsed0, {"Authorization": "<redacted>", "ok": True})
        for leaked in ("Mufasa", "test@host.com", "6629fae49"):
            self.assertNotIn(leaked, msg0)
            self.assertNotIn(leaked, doc)

        self.assertIn('"keep": "ok"', msg1)
        parsed1 = json.loads(msg1)
        self.assertEqual(
            parsed1,
            {"api_key": "<redacted>", "token": "<redacted>", "keep": "ok"},
        )
        for leaked in ("bar-secret", "escaped"):
            self.assertNotIn(leaked, msg1)
            self.assertNotIn(leaked, doc)

        self.assertNotIn("bar-tok", msg2)
        self.assertNotIn("bar-tok", doc)

    def test_failure_case_scrubs_prefixed_and_suffixed_secret_keys(self) -> None:
        req = _worked_request()
        req["cases"][0]["events"][0]["message"] = (
            '{"x-api-key": "hdr-secret-1", "access_token": "tok-secret-2", "ok": true}'
        )
        req["cases"][0]["events"][1]["message"] = (
            "x-api-key: hdr-secret-3 access_token=tok-secret-4 tokenize input"
        )
        report = static_review.evaluate(req)
        msg0 = report["cases"][0]["events"][0]["message"]
        msg1 = report["cases"][0]["events"][1]["message"]
        doc = static_review.render_html(report)

        self.assertIn('"ok": true', msg0)
        self.assertEqual(
            json.loads(msg0),
            {"x-api-key": "<redacted>", "access_token": "<redacted>", "ok": True},
        )
        for leaked in ("hdr-secret-1", "tok-secret-2"):
            self.assertNotIn(leaked, msg0)
            self.assertNotIn(leaked, doc)

        self.assertIn("tokenize input", msg1)
        for leaked in ("hdr-secret-3", "tok-secret-4"):
            self.assertNotIn(leaked, msg1)
            self.assertNotIn(leaked, doc)

    def test_project_independence_write_html_atomic_outside_repo(self) -> None:
        report = static_review.evaluate(_worked_request())
        doc = static_review.render_html(report)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "review.html"
            written = static_review.write_html_atomic(target, doc)
            self.assertEqual(written, target)
            raw = target.read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), report["html_sha256"])
            mode = stat.S_IMODE(os.stat(target).st_mode)
            self.assertEqual(mode, 0o600)
            text = raw.decode("utf-8")
            self.assertIn("assert_total_visible", text)
            self.assertIn("withheld", text)

            link = Path(tmp) / "link.html"
            link.symlink_to(target)
            with self.assertRaises(ValueError):
                static_review.write_html_atomic(link, doc)

    def test_divergence_rows_integration(self) -> None:
        req = _worked_request()
        req["divergence_rows"] = {
            "base": [
                {
                    "case_id": "checkout_submit",
                    "replica": 0,
                    "step_id": "step_assert",
                    "status": "passed",
                    "frame_sha256": _FRAME_SHA,
                }
            ],
            "branch": [
                {
                    "case_id": "checkout_submit",
                    "replica": 0,
                    "step_id": "step_assert",
                    "status": "failed",
                    "frame_sha256": "b" * 64,
                }
            ],
        }
        report = static_review.evaluate(req)
        self.assertEqual(report["first_divergence"]["key"], ["checkout_submit", 0, "step_assert"])
        self.assertEqual(report["first_divergence"]["kind"], "status")

    def test_validation_and_offline_determinism(self) -> None:
        unknown = _worked_request()
        unknown["extra"] = 1
        with self.assertRaises(ValueError):
            static_review.evaluate(unknown)

        bool_schema = _worked_request()
        bool_schema["schema"] = True
        with self.assertRaises(ValueError):
            static_review.evaluate(bool_schema)

        bad_digest = _worked_request()
        bad_digest["base_digest"] = "ABCDEF"
        with self.assertRaises(ValueError):
            static_review.evaluate(bad_digest)

        bad_id = _worked_request()
        bad_id["version"] = "token:abc123"
        with self.assertRaisesRegex(ValueError, "credential"):
            static_review.evaluate(bad_id)

        req = _worked_request()
        snapshot = copy.deepcopy(req)
        with (
            mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")),
        ):
            r1 = static_review.evaluate(req)
            h1 = static_review.render_html(r1)
            r2 = static_review.evaluate(req)
            h2 = static_review.render_html(r2)
        self.assertEqual(r1, r2)
        self.assertEqual(h1, h2)
        self.assertEqual(req, snapshot)

    def test_cli_is_deterministic_offline_and_preserves_input_bytes(self) -> None:
        fixture = json.loads(_EXAMPLE_PATH.read_text(encoding="utf-8"))
        repeat(self, "static-review", fixture, static_review.evaluate, 1)
        passing = {
            **fixture,
            "verdict": "passed",
            "cases": [fixture["cases"][1]],
        }
        repeat(self, "static-review", passing, static_review.evaluate, 0)

    def test_divergence_anchor_resolves_from_first_divergence_or_unlinks(self) -> None:
        req = _worked_request()
        req["divergence_rows"] = {
            "base": [
                {
                    "case_id": "settings_unchanged",
                    "replica": 0,
                    "step_id": "step_settings_ok",
                    "status": "passed",
                    "frame_sha256": _FRAME_SHA,
                }
            ],
            "branch": [
                {
                    "case_id": "settings_unchanged",
                    "replica": 0,
                    "step_id": "step_settings_ok",
                    "status": "failed",
                    "frame_sha256": "b" * 64,
                }
            ],
        }
        report = static_review.evaluate(req)
        doc = static_review.render_html(report)
        self.assertIn('<a href="#case-settings_unchanged-step-0">', doc)
        self.assertNotIn('<a href="#case-checkout_submit-step-1">', doc)

        ghost = _worked_request()
        ghost["divergence_rows"] = {
            "base": [
                {
                    "case_id": "ghost_case",
                    "replica": 0,
                    "step_id": "step_missing",
                    "status": "passed",
                    "frame_sha256": _FRAME_SHA,
                }
            ],
            "branch": [
                {
                    "case_id": "ghost_case",
                    "replica": 0,
                    "step_id": "step_missing",
                    "status": "failed",
                    "frame_sha256": "b" * 64,
                }
            ],
        }
        ghost_report = static_review.evaluate(ghost)
        ghost_doc = static_review.render_html(ghost_report)
        self.assertIn("<dt>First divergence</dt><dd>ghost_case / 0 / step_missing (status)</dd>", ghost_doc)
        self.assertNotIn('<a href="#case-checkout_submit-step-1">', ghost_doc)

    def test_scrubs_protocol_relative_url_in_json_and_html(self) -> None:
        req = _worked_request()
        req["cases"][0]["events"][1]["message"] = "fetch //runner.invalid/x.png failed"
        report = static_review.evaluate(req)
        msg = report["cases"][0]["events"][1]["message"]
        doc = static_review.render_html(report)
        self.assertEqual(msg, "fetch <redacted-url> failed")
        self.assertNotIn("//runner.invalid", msg)
        self.assertNotIn("//runner.invalid", doc)
        self.assertIn("fetch &lt;redacted-url&gt; failed", doc)

    def test_preserves_prose_with_hash_and_question_mark(self) -> None:
        req = _worked_request()
        req["cases"][0]["events"][0]["message"] = "Assertion #2 failed: total mismatch"
        req["cases"][0]["events"][1]["message"] = "Retry succeeded? expected 10, got 0"
        report = static_review.evaluate(req)
        self.assertEqual(
            report["cases"][0]["events"][0]["message"],
            "Assertion #2 failed: total mismatch",
        )
        self.assertEqual(
            report["cases"][0]["events"][1]["message"],
            "Retry succeeded? expected 10, got 0",
        )
        doc = static_review.render_html(report)
        self.assertIn("Assertion #2 failed: total mismatch", doc)
        self.assertIn("Retry succeeded? expected 10, got 0", doc)

    def test_cli_malformed_json_with_secret_exits_2_without_leak(self) -> None:
        secret = "sk-super-secret-value-987654"
        with tempfile.TemporaryDirectory() as tmp:
            bad_path = Path(tmp) / "bad.json"
            bad_path.write_text(f'{{"token": "{secret}', encoding="utf-8")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = cli_main(["static-review", str(bad_path)])
        self.assertEqual(code, 2)
        self.assertNotIn(secret, stderr.getvalue())

    def test_scrubs_urls_with_json_escapes_and_unclosed_quotes(self) -> None:
        cases = [
            (
                '{"api_key": "https://example.com/?k=1\\"secret-tail", "ok": true}',
                {"api_key": "<redacted>", "ok": True},
                "secret-tail",
            ),
            (
                '{"Authorization": "Bearer https://example.com/?k=1\\"secret-tail", "ok": true}',
                {"Authorization": "<redacted>", "ok": True},
                "secret-tail",
            ),
            (
                '{"api_key": "//example.com/a\\"secret-tail", "ok": true}',
                {"api_key": "<redacted>", "ok": True},
                "secret-tail",
            ),
            (
                '{"api_key": "https://example.com/a\\\\", "ok": true}',
                {"api_key": "<redacted>", "ok": True},
                None,
            ),
        ]
        for raw, expected, leaked in cases:
            with self.subTest(raw=raw):
                req = _worked_request()
                req["cases"][0]["events"][0]["message"] = raw
                report = static_review.evaluate(req)
                msg = report["cases"][0]["events"][0]["message"]
                doc = static_review.render_html(report)
                self.assertEqual(json.loads(msg), expected)
                if leaked is not None:
                    self.assertNotIn(leaked, msg)
                    self.assertNotIn(leaked, doc)

        with self.subTest(case="query_params_redacted_in_one_shot"):
            req = _worked_request()
            req["cases"][0]["events"][0]["message"] = (
                "GET https://example.com/path?token=secret123&next=abc"
            )
            report = static_review.evaluate(req)
            msg = report["cases"][0]["events"][0]["message"]
            doc = static_review.render_html(report)
            self.assertEqual(msg, "GET <redacted-url>")
            self.assertNotIn("secret123", msg)
            self.assertNotIn("next=abc", msg)
            self.assertNotIn("secret123", doc)
            self.assertNotIn("next=abc", doc)

        with self.subTest(case="unclosed_quoted_secret"):
            req = _worked_request()
            req["cases"][0]["events"][0]["message"] = '{"api_key": "unclosed-secret'
            report = static_review.evaluate(req)
            msg = report["cases"][0]["events"][0]["message"]
            doc = static_review.render_html(report)
            self.assertNotIn("unclosed-secret", msg)
            self.assertNotIn("unclosed-secret", doc)

        dangling_cases = [
            ('{"api_key": "unclosed-secret\\', "unclosed-secret"),
            ('Bearer "unclosed-tok\\', "unclosed-tok"),
            ('Authorization: Bearer "unclosed-tok\\', "unclosed-tok"),
            ("api_key='unclosed-sq-secret\\", "unclosed-sq-secret"),
        ]
        for raw, leaked in dangling_cases:
            with self.subTest(case="dangling_backslash", raw=raw):
                req = _worked_request()
                req["cases"][0]["events"][0]["message"] = raw
                report = static_review.evaluate(req)
                msg = report["cases"][0]["events"][0]["message"]
                doc = static_review.render_html(report)
                self.assertNotIn(leaked, msg)
                self.assertNotIn(leaked, doc)

        with self.subTest(case="escaped_newline_in_json_secret"):
            req = _worked_request()
            req["cases"][0]["events"][0]["message"] = (
                '{"api_key": "line1\\\nline2-secret", "ok": true}'
            )
            report = static_review.evaluate(req)
            msg = report["cases"][0]["events"][0]["message"]
            doc = static_review.render_html(report)
            self.assertNotIn("line1", msg)
            self.assertNotIn("line2-secret", msg)
            self.assertNotIn("line1", doc)
            self.assertNotIn("line2-secret", doc)
            self.assertIn('"ok": true', msg)


if __name__ == "__main__":
    unittest.main()
