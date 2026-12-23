"""Tests for C08 export preview, redaction, and withholding."""

from __future__ import annotations

import copy
import io
import json
import socket
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from scripts.experience import export_preview
from scripts.experience.__main__ import main
from tests.fixtures.experience.checks import repeat


ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_PATH = ROOT / "examples" / "debugging" / "export-preview.json"


class ExportPreviewTests(unittest.TestCase):
    def test_worked_example_removes_secret_and_lists_withheld_items(self) -> None:
        fixture = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
        before = copy.deepcopy(fixture)

        result = export_preview.evaluate(fixture)

        self.assertEqual(fixture, before)
        self.assertEqual(result["outcome"], "passed")
        self.assertEqual(result["live_execution"], "not_performed")
        self.assertEqual(result["unsafe_names"], [])
        self.assertEqual(result["preview_sha256"], result["export_sha256"])
        self.assertEqual(len(result["export_sha256"]), 64)
        self.assertEqual(result["exported_count"], 2)
        self.assertEqual(result["withheld_count"], 1)
        self.assertIn("debug_note", result["withheld_fields"])

        serialized = json.dumps(result, sort_keys=True)
        self.assertNotIn("TEST_SECRET_719", serialized)
        self.assertIn("raw_frame_withheld", serialized)

        url_entry = next(item for item in result["exported"] if item["id"] == "url-checkout")
        self.assertTrue(url_entry["filename_sanitized"])
        self.assertEqual(url_entry["filename"], "url-checkout.txt")
        self.assertEqual(url_entry["content"], "https://example.invalid/checkout")

        frame_withheld = next(item for item in result["withheld"] if item["id"] == "frame-screen")
        self.assertEqual(frame_withheld["reason"], "raw_frame_withheld")
        self.assertNotIn("content", frame_withheld)
        self.assertNotIn("filename", frame_withheld)

    def test_acceptance_strips_canaries_across_nested_content_and_metadata(self) -> None:
        canaries = [
            "CANARY_USERINFO_101",
            "CANARY_QUERY_102",
            "CANARY_FRAG_103",
            "CANARY_PATH_104",
            "CANARY_HOME_105",
            "CANARY_EMAIL_106",
            "CANARY_META_107",
            "CANARY_FRAME_108",
            "CANARY_TOKEN_109",
        ]
        request = {
            "schema": 1,
            "audience": "public_issue",
            "expiry_hours": 48,
            "policy": {
                "public_fields": ["summary", "step", "nested", "note"],
                "private_fields": ["internal_memo"],
                "frame_policy": "omit",
            },
            "artifacts": [
                {
                    "id": "report-main",
                    "type": "report",
                    "filename": "report-main.json",
                    "content": {
                        "summary": (
                            "See https://alice:CANARY_USERINFO_101@app.invalid/run"
                            "?q=CANARY_QUERY_102#CANARY_FRAG_103 "
                            "and /Users/alice/CANARY_PATH_104/file.txt "
                            "and /home/bob/CANARY_HOME_105/log.txt "
                            "contact CANARY_EMAIL_106@example.invalid "
                            "Bearer CANARY_TOKEN_109"
                        ),
                        "nested": {
                            "note": "ok",
                            "internal_memo": "CANARY_META_107",
                        },
                        "authorization": "Bearer CANARY_TOKEN_109",
                    },
                },
                {
                    "id": "meta-extra",
                    "type": "metadata",
                    "filename": "meta?token=CANARY_META_107.json",
                    "content": {
                        "summary": "clean",
                        "internal_memo": "CANARY_META_107",
                    },
                },
                {
                    "id": "frame-raw",
                    "type": "frame",
                    "filename": "frame-raw.png",
                    "content": {"summary": "CANARY_FRAME_108"},
                    "reviewed": False,
                },
                {
                    "id": "log-raw",
                    "type": "log",
                    "filename": "console.log",
                    "content": "raw log CANARY_TOKEN_109",
                },
            ],
        }

        result = export_preview.evaluate(request)
        serialized = json.dumps(result, sort_keys=True)
        for canary in canaries:
            self.assertNotIn(canary, serialized, f"canary leaked: {canary}")
        self.assertEqual(result["unsafe_names"], [])
        self.assertEqual(result["preview_sha256"], result["export_sha256"])
        self.assertIn("internal_memo", result["withheld_fields"])
        self.assertIn("authorization", result["withheld_fields"])
        reasons = {item["id"]: item["reason"] for item in result["withheld"]}
        self.assertEqual(reasons["frame-raw"], "raw_frame_withheld")
        self.assertEqual(reasons["log-raw"], "free_form_log_withheld")

    def test_failure_cases_withhold_without_fallback(self) -> None:
        def failing_sanitizer(_value: object) -> object:
            raise RuntimeError("boom: LEAK_FROM_ERROR_999")

        request = {
            "schema": 1,
            "audience": "public_issue",
            "expiry_hours": 24,
            "policy": {
                "public_fields": ["summary"],
                "private_fields": [],
                "frame_policy": "omit",
            },
            "artifacts": [
                {
                    "id": "core-dump-1",
                    "type": "core_dump",
                    "filename": "core.dmp",
                    "content": "CORE_SECRET_111",
                },
                {
                    "id": "private-report-1",
                    "type": "report",
                    "filename": "private.json",
                    "content": {"summary": "PRIVATE_LOCAL_SECRET_222"},
                    "audience": "private_local",
                },
                {
                    "id": "report-boom-1",
                    "type": "report",
                    "filename": "boom.json",
                    "content": {"summary": "SANITIZER_ERROR_SECRET_333"},
                },
            ],
        }

        result = export_preview.evaluate(request, sanitizer=failing_sanitizer)
        serialized = json.dumps(result, sort_keys=True)
        for secret in (
            "CORE_SECRET_111",
            "PRIVATE_LOCAL_SECRET_222",
            "SANITIZER_ERROR_SECRET_333",
            "LEAK_FROM_ERROR_999",
        ):
            self.assertNotIn(secret, serialized)
        self.assertEqual(result["exported_count"], 0)
        self.assertEqual(result["withheld_count"], 3)
        reasons = {item["id"]: item["reason"] for item in result["withheld"]}
        self.assertEqual(reasons["core-dump-1"], "unrecognized_attachment_type")
        self.assertEqual(reasons["private-report-1"], "audience_restricted")
        self.assertEqual(reasons["report-boom-1"], "redaction_error")

    def test_project_independence_enforces_supplied_policy(self) -> None:
        request = {
            "schema": 1,
            "audience": "team_internal",
            "expiry_hours": 72,
            "policy": {
                "public_fields": ["case_label", "step_ms"],
                "private_fields": ["patient_ssn", "internal_host_path"],
                "frame_policy": "reviewed_redacted",
            },
            "artifacts": [
                {
                    "id": "bundle-b-report",
                    "type": "report",
                    "filename": "bundle-b.json",
                    "content": {
                        "case_label": "intake",
                        "step_ms": 17,
                        "patient_ssn": "SSN_CANARY_555",
                        "internal_host_path": "/srv/CANARY_556",
                    },
                    "audience": "team_internal",
                },
                {
                    "id": "bundle-b-frame",
                    "type": "frame",
                    "filename": "bundle-b-frame.png",
                    "content": {
                        "case_label": "screen",
                        "patient_ssn": "FRAME_SSN_557",
                    },
                    "audience": "team_internal",
                    "reviewed": True,
                },
            ],
        }

        result = export_preview.evaluate(request)
        serialized = json.dumps(result, sort_keys=True)
        self.assertNotIn("SSN_CANARY_555", serialized)
        self.assertNotIn("CANARY_556", serialized)
        self.assertNotIn("FRAME_SSN_557", serialized)
        self.assertEqual(result["exported_count"], 2)
        self.assertEqual(result["withheld_fields"], ["internal_host_path", "patient_ssn"])

    def test_validation_and_offline_determinism(self) -> None:
        base = {
            "schema": 1,
            "audience": "public_issue",
            "expiry_hours": 24,
            "policy": {"public_fields": ["summary"]},
            "artifacts": [
                {
                    "id": "a1",
                    "type": "report",
                    "filename": "a1.json",
                    "content": {"summary": "hello"},
                }
            ],
        }

        bad_cases = [
            {**base, "extra": 1},
            {**base, "schema": True},
            {**base, "expiry_hours": True},
            {**base, "expiry_hours": 0},
            {**base, "audience": "everyone"},
            {**base, "policy": {"public_fields": ["summary"], "frame_policy": "raw"}},
            {**base, "policy": {"public_fields": []}},
            {
                **base,
                "artifacts": [
                    {**base["artifacts"][0], "reviewed": 1},
                ],
            },
        ]
        for case in bad_cases:
            with self.assertRaises(ValueError):
                export_preview.evaluate(case)

        credential_cases = [
            {**base, "policy": {"public_fields": ["token:abc"]}},
            {
                **base,
                "artifacts": [
                    {**base["artifacts"][0], "id": "token:bad"},
                ],
            },
        ]
        for case in credential_cases:
            with self.assertRaisesRegex(ValueError, "credential literal"):
                export_preview.evaluate(case)

        snapshot = copy.deepcopy(base)
        with (
            mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")),
        ):
            first = export_preview.evaluate(base)
            second = export_preview.evaluate(base)

        self.assertEqual(first, second)
        self.assertEqual(base, snapshot)

    def test_cli_is_deterministic_offline_and_preserves_input_bytes(self) -> None:
        fixture = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
        repeat(self, "export-preview", fixture, export_preview.evaluate, 0)

    def test_url_dict_content_enforces_public_fields_allowlist(self) -> None:
        request = {
            "schema": 1,
            "audience": "public_issue",
            "expiry_hours": 24,
            "policy": {"public_fields": ["summary"]},
            "artifacts": [
                {
                    "id": "url-dict",
                    "type": "url",
                    "filename": "url.json",
                    "content": {
                        "summary": "https://example.invalid?q=1",
                        "unlisted_private": "CANARY_URL_DICT",
                    },
                }
            ],
        }

        result = export_preview.evaluate(request)
        serialized = json.dumps(result, sort_keys=True)
        self.assertNotIn("CANARY_URL_DICT", serialized)
        self.assertIn("unlisted_private", result["withheld_fields"])
        self.assertEqual(result["exported"][0]["content"], {"summary": "https://example.invalid"})

    def test_api_key_and_passwd_stripped_even_when_allowlisted(self) -> None:
        request = {
            "schema": 1,
            "audience": "public_issue",
            "expiry_hours": 24,
            "policy": {"public_fields": ["summary", "api_key", "passwd"]},
            "artifacts": [
                {
                    "id": "creds-report",
                    "type": "report",
                    "filename": "api_key_dump.json",
                    "content": {
                        "summary": "ok",
                        "api_key": "CANARY_API_KEY_123",
                        "passwd": "CANARY_PASSWD_456",
                    },
                }
            ],
        }

        result = export_preview.evaluate(request)
        serialized = json.dumps(result, sort_keys=True)
        self.assertNotIn("CANARY_API_KEY_123", serialized)
        self.assertNotIn("CANARY_PASSWD_456", serialized)
        self.assertIn("api_key", result["withheld_fields"])
        self.assertIn("passwd", result["withheld_fields"])
        self.assertTrue(result["exported"][0]["filename_sanitized"])
        self.assertEqual(result["outcome"], "passed")

    def test_sanitized_filename_collision_disambiguates_deterministically(self) -> None:
        request = {
            "schema": 1,
            "audience": "public_issue",
            "expiry_hours": 24,
            "policy": {"public_fields": ["summary"]},
            "artifacts": [
                {
                    "id": "a",
                    "type": "url",
                    "filename": "bad?secret.txt",
                    "content": "https://example.invalid/one",
                },
                {
                    "id": "b",
                    "type": "url",
                    "filename": "a.txt",
                    "content": "https://example.invalid/two",
                },
            ],
        }

        result = export_preview.evaluate(request)
        self.assertEqual(result["outcome"], "passed")
        self.assertEqual(result["unsafe_names"], [])
        filenames = [item["filename"] for item in result["exported"]]
        self.assertEqual(len(filenames), 2)
        self.assertEqual(len(set(filenames)), 2)
        by_id = {item["id"]: item for item in result["exported"]}
        self.assertEqual(by_id["a"]["filename"], "a.txt")
        self.assertTrue(by_id["a"]["filename_sanitized"])
        self.assertEqual(by_id["b"]["filename"], "b.txt")
        self.assertTrue(by_id["b"]["filename_sanitized"])

    def test_fallback_filenames_are_safe_and_disambiguate_collisions(self) -> None:
        long_id = "a" * 62
        request = {
            "schema": 1,
            "audience": "public_issue",
            "expiry_hours": 24,
            "policy": {"public_fields": ["summary"]},
            "artifacts": [
                {
                    "id": "trace:login",
                    "type": "url",
                    "filename": "bad?secret.txt",
                    "content": "https://example.invalid/login",
                },
                {
                    "id": long_id,
                    "type": "url",
                    "filename": "bad?secret.txt",
                    "content": "https://example.invalid/long-1",
                },
                {
                    "id": f"{long_id[:60]}",
                    "type": "url",
                    "filename": "bad?secret.txt",
                    "content": "https://example.invalid/long-2",
                },
                {
                    "id": "report-token-1",
                    "type": "url",
                    "filename": "bad?secret.txt",
                    "content": "https://example.invalid/token",
                },
            ],
        }

        result = export_preview.evaluate(request)
        self.assertEqual(result["outcome"], "passed")
        self.assertEqual(result["unsafe_names"], [])
        self.assertEqual(result["exported_count"], 4)
        filenames = [item["filename"] for item in result["exported"]]
        self.assertEqual(len(set(filenames)), 4)
        for item in result["exported"]:
            fname = item["filename"]
            self.assertTrue(
                export_preview._is_safe_filename(fname, private_fields_lower=set()),
                f"unsafe filename exported: {fname}",
            )
            self.assertLessEqual(len(fname), 64)
            self.assertNotIn("secret", fname.casefold())
            self.assertNotIn("token", fname.casefold())
            self.assertNotIn(":", fname)
            self.assertTrue(item["filename_sanitized"])

    def test_unrecognized_type_with_secret_is_sanitized(self) -> None:
        request = {
            "schema": 1,
            "audience": "public_issue",
            "expiry_hours": 24,
            "policy": {"public_fields": ["summary"]},
            "artifacts": [
                {
                    "id": "bad-type",
                    "type": "unknown?token=TYPE_SECRET_999",
                    "filename": "bad.bin",
                    "content": "ignored",
                }
            ],
        }

        result = export_preview.evaluate(request)
        serialized = json.dumps(result, sort_keys=True)
        self.assertNotIn("TYPE_SECRET_999", serialized)
        self.assertEqual(result["withheld"][0]["type"], "unrecognized")
        self.assertIn("unrecognized", result["preview_text"])
        self.assertNotIn("TYPE_SECRET_999", result["preview_text"])

    def test_cli_malformed_json_does_not_leak_secret_on_stderr(self) -> None:
        secret = "CLI_BAD_JSON_SECRET_888"
        with tempfile.TemporaryDirectory() as tmp:
            bad_path = Path(tmp) / "bad.json"
            bad_path.write_text(f'{{"broken": "{secret}"', encoding="utf-8")
            err = io.StringIO()
            with redirect_stderr(err):
                code = main(["export-preview", str(bad_path)])
        self.assertEqual(code, 2)
        self.assertNotIn(secret, err.getvalue())


if __name__ == "__main__":
    unittest.main()
