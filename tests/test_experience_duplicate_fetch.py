"""Tests for offline duplicate fetch detection after navigation (D05)."""

from __future__ import annotations

import copy
import json
import os
import socket
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.experience import duplicate_fetch


FIXTURE_PATH = (
    Path(__file__).resolve().parent.parent
    / "examples"
    / "development"
    / "duplicate-fetch.json"
)


class DuplicateFetchTests(unittest.TestCase):
    def test_worked_example_compact_form(self) -> None:
        request = {
            "schema": 1,
            "given": {"focus": 7, "pages": [1, 1, 2], "same_query": True},
        }
        snapshot = copy.deepcopy(request)
        report = duplicate_fetch.evaluate(request)

        self.assertEqual(request, snapshot, "evaluate must not mutate input request")
        self.assertEqual(report["schema"], 1)
        self.assertEqual(report["duplicate_count"], 1)
        self.assertEqual(report["unique_pages"], [1, 2])
        self.assertEqual(report["distinct_pagination_count"], 1)
        self.assertEqual(report["logical_request_count"], 2)
        self.assertEqual(report["unclassified_count"], 0)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["live_execution"], "not_performed")

    def test_worked_example_different_queries_not_duplicates(self) -> None:
        request = {
            "schema": 1,
            "given": {"focus": 7, "pages": [1, 1, 2], "same_query": False},
        }
        report = duplicate_fetch.evaluate(request)

        self.assertEqual(report["duplicate_count"], 0)
        self.assertEqual(report["unique_pages"], [1, 2])
        self.assertEqual(report["logical_request_count"], 3)
        self.assertEqual(report["outcome"], "passed")

    def test_acceptance_control_vs_faulty_build_comparison(self) -> None:
        request = duplicate_fetch.load_request(FIXTURE_PATH)
        snapshot = copy.deepcopy(request)
        report = duplicate_fetch.evaluate(request)

        self.assertEqual(request, snapshot)
        self.assertEqual(report["schema"], 1)
        self.assertEqual(report["live_execution"], "not_performed")
        self.assertEqual(report["outcome"], "failed")

        control = report["runs"]["control"]
        faulty = report["runs"]["faulty"]

        self.assertEqual(control["duplicate_count"], 0)
        self.assertEqual(control["unclassified_count"], 0)
        self.assertEqual(control["outcome"], "passed")
        self.assertEqual(control["unique_pages"], [1, 2])
        self.assertEqual(control["intentional_counts"]["refreshes"], 1)

        self.assertEqual(faulty["duplicate_count"], 1)
        self.assertEqual(faulty["unclassified_count"], 0)
        self.assertEqual(faulty["outcome"], "failed")
        self.assertEqual(faulty["unique_pages"], [1, 2])
        self.assertEqual(faulty["intentional_counts"]["refreshes"], 1)
        self.assertEqual(faulty["duplicate_request_ids"], ["faulty-home-1-dup"])
        self.assertEqual(len(faulty["duplicate_groups"]), 1)
        self.assertEqual(faulty["duplicate_groups"][0]["focus_seq"], 1)
        self.assertEqual(
            faulty["duplicate_groups"][0]["endpoint_template"],
            "/api/home/feed",
        )

        # Only the faulty build's repeated call is highlighted in comparison summary.
        highlighted = report["comparison"]["highlighted_duplicates"]
        self.assertEqual(len(highlighted), 1)
        self.assertEqual(highlighted[0]["run"], "faulty")
        self.assertEqual(highlighted[0]["duplicate_request_ids"], ["faulty-home-1-dup"])

    def test_two_separate_home_visits_are_not_duplicates(self) -> None:
        request = {
            "schema": 1,
            "events": [
                {
                    "request_id": "req-1",
                    "navigation_id": "nav-home",
                    "focus_seq": 1,
                    "method": "GET",
                    "endpoint": "/api/home/feed",
                    "query": {"page": 1},
                    "trigger": "effect",
                },
                {
                    "request_id": "req-2",
                    "navigation_id": "nav-home",
                    "focus_seq": 2,
                    "method": "GET",
                    "endpoint": "/api/home/feed",
                    "query": {"page": 1},
                    "trigger": "effect",
                },
            ],
        }
        report = duplicate_fetch.evaluate(request)

        self.assertEqual(report["duplicate_count"], 0)
        self.assertEqual(report["logical_request_count"], 2)
        self.assertEqual(report["unclassified_count"], 0)
        self.assertEqual(report["outcome"], "passed")

    def test_failure_case_distinct_cursors_and_intentional_traffic_stay_separate(self) -> None:
        request = {
            "schema": 1,
            "events": [
                {
                    "request_id": "req-p1",
                    "navigation_id": "nav-1",
                    "focus_seq": 10,
                    "method": "GET",
                    "endpoint": "/api/feed",
                    "query": {"cursor": "a"},
                    "trigger": "initial",
                },
                {
                    "request_id": "req-p2",
                    "navigation_id": "nav-1",
                    "focus_seq": 10,
                    "method": "GET",
                    "endpoint": "/api/feed",
                    "query": {"cursor": "b"},
                    "trigger": "pagination",
                },
                {
                    "request_id": "req-refresh",
                    "navigation_id": "nav-1",
                    "focus_seq": 10,
                    "method": "GET",
                    "endpoint": "/api/feed",
                    "query": {"cursor": "a"},
                    "trigger": "pull_to_refresh",
                },
                {
                    "request_id": "req-retry",
                    "navigation_id": "nav-1",
                    "focus_seq": 10,
                    "method": "GET",
                    "endpoint": "/api/feed",
                    "query": {"cursor": "a"},
                    "trigger": "retry",
                    "retry_reason": "timeout",
                },
                {
                    "request_id": "req-prefetch",
                    "navigation_id": "nav-1",
                    "focus_seq": 10,
                    "method": "GET",
                    "endpoint": "/api/feed",
                    "query": {"cursor": "c"},
                    "trigger": "prefetch",
                },
            ],
        }
        report = duplicate_fetch.evaluate(request)

        self.assertEqual(report["duplicate_count"], 0)
        self.assertEqual(report["unclassified_count"], 0)
        self.assertEqual(report["unique_pages"], ["a", "b"])
        self.assertEqual(report["intentional_counts"]["refreshes"], 1)
        self.assertEqual(report["intentional_counts"]["retries"], 1)
        self.assertEqual(report["intentional_counts"]["prefetches"], 1)
        self.assertEqual(report["outcome"], "passed")

    def test_failure_case_missing_focus_produces_unclassified_traffic(self) -> None:
        request = {
            "schema": 1,
            "events": [
                {
                    "request_id": "req-no-focus",
                    "navigation_id": "nav-1",
                    "focus_seq": None,
                    "method": "GET",
                    "endpoint": "/api/feed",
                    "query": {"page": 1},
                    "trigger": "effect",
                },
            ],
        }
        report = duplicate_fetch.evaluate(request)

        self.assertEqual(report["duplicate_count"], 0)
        self.assertEqual(report["unclassified_count"], 1)
        self.assertEqual(len(report["unclassified_requests"]), 1)
        self.assertEqual(report["unclassified_requests"][0]["request_id"], "req-no-focus")
        self.assertEqual(report["outcome"], "inconclusive")

    def test_query_values_redacted_before_recording(self) -> None:
        request = {
            "schema": 1,
            "events": [
                {
                    "request_id": "req-1",
                    "navigation_id": "nav-search",
                    "focus_seq": 3,
                    "method": "GET",
                    "endpoint": "/api/users/search?email=a@b.com&search=private",
                    "trigger": "effect",
                },
                {
                    "request_id": "req-2",
                    "navigation_id": "nav-search",
                    "focus_seq": 3,
                    "method": "GET",
                    "endpoint": "/api/users/search",
                    "query": {"email": "a@b.com", "search": "private"},
                    "trigger": "effect",
                },
                {
                    "request_id": "req-3",
                    "navigation_id": "nav-search",
                    "focus_seq": 3,
                    "method": "GET",
                    "endpoint": "/api/users/search?email=a@b.com&search=different",
                    "trigger": "effect",
                },
            ],
        }
        report = duplicate_fetch.evaluate(request)
        serialized = json.dumps(report)

        self.assertEqual(report["duplicate_count"], 1)
        self.assertEqual(report["duplicate_request_ids"], ["req-2"])
        self.assertNotIn("a@b.com", serialized)
        self.assertNotIn("private", serialized)
        self.assertNotIn("different", serialized)
        self.assertEqual(
            report["duplicate_groups"][0]["query_redacted"],
            {"email": "<redacted>", "search": "<redacted>"},
        )

    def test_project_independence_custom_endpoint_focus_and_pagination_key(self) -> None:
        request = {
            "schema": 1,
            "pagination_key": "offset_token",
            "declared_identity_fields": ["method", "endpoint", "offset_token"],
            "events": [
                {
                    "request_id": "inv-1",
                    "navigation_id": "warehouse",
                    "focus": "visit-alpha",
                    "method": "GET",
                    "route_template": "/v2/inventory/skus",
                    "params": {"offset_token": "tok-page-1"},
                    "reason": "effect",
                },
                {
                    "request_id": "inv-2",
                    "navigation_id": "warehouse",
                    "focus": "visit-alpha",
                    "method": "GET",
                    "route_template": "/v2/inventory/skus",
                    "params": {"offset_token": "tok-page-1"},
                    "reason": "effect",
                },
                {
                    "request_id": "inv-3",
                    "navigation_id": "warehouse",
                    "focus": "visit-alpha",
                    "method": "GET",
                    "route_template": "/v2/inventory/skus",
                    "params": {"offset_token": "tok-page-2"},
                    "reason": "pagination",
                },
            ],
        }
        report = duplicate_fetch.evaluate(request)

        self.assertEqual(report["duplicate_count"], 1)
        self.assertEqual(report["duplicate_request_ids"], ["inv-2"])
        self.assertEqual(report["unique_pages"], ["tok-page-1", "tok-page-2"])
        self.assertEqual(report["duplicate_groups"][0]["endpoint_template"], "/v2/inventory/skus")
        self.assertEqual(report["duplicate_groups"][0]["focus_seq"], "visit-alpha")
        self.assertEqual(report["outcome"], "failed")

    def test_determinism_and_no_network_or_subprocess(self) -> None:
        source_bytes = FIXTURE_PATH.read_bytes()
        reports = []
        with mock.patch.object(socket, "create_connection", side_effect=AssertionError("network disallowed")), \
                mock.patch.object(socket, "socket", side_effect=AssertionError("socket disallowed")), \
                mock.patch.object(subprocess, "run", side_effect=AssertionError("subprocess disallowed")), \
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("Popen disallowed")):
            for _ in range(2):
                with tempfile.TemporaryDirectory() as tmp:
                    tmp_path = Path(tmp)
                    in_path = tmp_path / "request.json"
                    out_path = tmp_path / "report.json"
                    in_path.write_bytes(source_bytes)
                    loaded = duplicate_fetch.load_request(in_path)
                    report = duplicate_fetch.evaluate(loaded)
                    duplicate_fetch.write_report_atomic(out_path, report)

                    self.assertEqual(in_path.read_bytes(), source_bytes)
                    mode = stat.S_IMODE(out_path.stat().st_mode)
                    self.assertEqual(mode, 0o600)
                    reports.append(json.loads(out_path.read_text(encoding="utf-8")))

        self.assertEqual(reports[0], reports[1])

    def test_validation_rejects_unknown_keys_and_bad_enums(self) -> None:
        with self.assertRaises(ValueError):
            duplicate_fetch.evaluate({"schema": 2, "events": []})
        with self.assertRaises(ValueError):
            duplicate_fetch.evaluate({"schema": True, "events": []})
        with self.assertRaises(ValueError):
            duplicate_fetch.evaluate({"schema": 1, "unknown_key": 1, "events": []})
        with self.assertRaises(ValueError):
            duplicate_fetch.evaluate(
                {
                    "schema": 1,
                    "events": [
                        {
                            "request_id": "r1",
                            "navigation_id": "n1",
                            "focus_seq": 1,
                            "method": "GET",
                            "endpoint": "/a",
                            "extra_field": "bad",
                        }
                    ],
                }
            )
        with self.assertRaises(ValueError):
            duplicate_fetch.evaluate(
                {
                    "schema": 1,
                    "events": [
                        {
                            "request_id": "r1",
                            "navigation_id": "n1",
                            "focus_seq": 1,
                            "method": "GET",
                            "endpoint": "/a",
                            "trigger": "arbitrary_unlisted_trigger",
                        }
                    ],
                }
            )

    def test_secret_rejection_and_safe_hyphenated_words(self) -> None:
        # Ordinary hyphenated words must be allowed.
        safe_request = {
            "schema": 1,
            "events": [
                {
                    "request_id": "task-1",
                    "navigation_id": "disk-full",
                    "focus_seq": 1,
                    "method": "GET",
                    "endpoint": "/api/tasks",
                    "trigger": "effect",
                }
            ],
        }
        report = duplicate_fetch.evaluate(safe_request)
        self.assertEqual(report["outcome"], "passed")

        # Secret-named keys must be rejected.
        with self.assertRaises(ValueError):
            duplicate_fetch.evaluate(
                {
                    "schema": 1,
                    "events": [
                        {
                            "request_id": "r1",
                            "navigation_id": "n1",
                            "focus_seq": 1,
                            "method": "GET",
                            "endpoint": "/a",
                            "query": {"api_key": "abc"},
                        }
                    ],
                }
            )

        # Credential literals and anchored token prefixes must be rejected.
        for bad_val in (
            "ghp_1234567890abcdef",
            "sk-1234567890abcdef",
            "xoxb-1234567890",
            "AIzaSy1234567890",
            "AKIA1234567890AB",
            "password=hunter2",
            "Bearer abcdef123456",
        ):
            with self.assertRaises(ValueError, msg=f"should reject {bad_val!r}"):
                duplicate_fetch.evaluate(
                    {
                        "schema": 1,
                        "events": [
                            {
                                "request_id": "r1",
                                "navigation_id": "n1",
                                "focus_seq": 1,
                                "method": "GET",
                                "endpoint": "/a",
                                "query": {"note": bad_val},
                            }
                        ],
                    }
                )

    def test_io_safety_symlinks_duplicate_keys_nan_and_size_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_file = root / "real.json"
            real_file.write_text('{"schema": 1, "events": []}', encoding="utf-8")

            # Direct symlink
            sym_file = root / "sym.json"
            sym_file.symlink_to(real_file)
            with self.assertRaises(ValueError):
                duplicate_fetch.load_request(sym_file)

            # Dangling symlink
            dangling = root / "dangling.json"
            dangling.symlink_to(root / "missing.json")
            with self.assertRaises(ValueError):
                duplicate_fetch.load_request(dangling)

            # Symlink ancestor directory
            real_dir = root / "real_dir"
            real_dir.mkdir()
            nested = real_dir / "req.json"
            nested.write_text('{"schema": 1, "events": []}', encoding="utf-8")
            sym_dir = root / "sym_dir"
            sym_dir.symlink_to(real_dir)
            with self.assertRaises(ValueError):
                duplicate_fetch.load_request(sym_dir / "req.json")
            with self.assertRaises(ValueError):
                duplicate_fetch.write_report_atomic(sym_dir / "out.json", {"schema": 1})

            # Output to symlink or directory
            with self.assertRaises(ValueError):
                duplicate_fetch.write_report_atomic(sym_file, {"schema": 1})
            with self.assertRaises(ValueError):
                duplicate_fetch.write_report_atomic(real_dir, {"schema": 1})

            # Oversized (> 1 MiB)
            big = root / "big.json"
            big.write_bytes(b" " * (1024 * 1024 + 1))
            with self.assertRaises(ValueError):
                duplicate_fetch.load_request(big)

            # Duplicate JSON keys
            dup = root / "dup.json"
            dup.write_text('{"schema": 1, "schema": 1, "events": []}', encoding="utf-8")
            with self.assertRaises(ValueError):
                duplicate_fetch.load_request(dup)

            # Non-finite NaN / Infinity
            nan_file = root / "nan.json"
            nan_file.write_text('{"schema": 1, "events": [], "focus": NaN}', encoding="utf-8")
            with self.assertRaises(ValueError):
                duplicate_fetch.load_request(nan_file)

    def test_declared_keys_reject_secret_substrings_while_allowing_safe_pagination_tokens(self) -> None:
        forbidden_keys = (
            "auth_token",
            "access_token",
            "session_cookie",
            "client_secret",
            "user_password",
            "x_api_key",
        )
        for bad_key in forbidden_keys:
            with self.subTest(field="pagination_key", key=bad_key):
                with self.assertRaises(ValueError):
                    duplicate_fetch.evaluate(
                        {
                            "schema": 1,
                            "pagination_key": bad_key,
                            "events": [
                                {
                                    "request_id": "r1",
                                    "navigation_id": "n1",
                                    "focus_seq": 1,
                                    "method": "GET",
                                    "endpoint": "/items",
                                    "query": {bad_key: "plain-value"},
                                    "trigger": "effect",
                                }
                            ],
                        }
                    )
            with self.subTest(field="declared_identity_fields", key=bad_key):
                with self.assertRaises(ValueError):
                    duplicate_fetch.evaluate(
                        {
                            "schema": 1,
                            "declared_identity_fields": ["method", "endpoint", bad_key],
                            "events": [
                                {
                                    "request_id": "r1",
                                    "navigation_id": "n1",
                                    "focus_seq": 1,
                                    "method": "GET",
                                    "endpoint": "/items",
                                    "query": {bad_key: "plain-value"},
                                    "trigger": "effect",
                                }
                            ],
                        }
                    )

        # Known non-secret pagination token name remains allowed.
        report = duplicate_fetch.evaluate(
            {
                "schema": 1,
                "pagination_key": "offset_token",
                "events": [
                    {
                        "request_id": "r1",
                        "navigation_id": "n1",
                        "focus_seq": 1,
                        "method": "GET",
                        "endpoint": "/items",
                        "query": {"offset_token": "tok-1"},
                        "trigger": "effect",
                    }
                ],
            }
        )
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["unique_pages"], ["tok-1"])

    def test_cross_run_declared_keys_do_not_bleed_into_sibling_runs(self) -> None:
        request = {
            "schema": 1,
            "runs": {
                "a": {
                    "pagination_key": "offset_token",
                    "events": [
                        {
                            "request_id": "a-1",
                            "navigation_id": "n1",
                            "focus_seq": 1,
                            "method": "GET",
                            "endpoint": "/items",
                            "query": {"offset_token": "tok-1"},
                            "trigger": "effect",
                        }
                    ],
                },
                "b": {
                    "events": [
                        {
                            "request_id": "b-1",
                            "navigation_id": "n1",
                            "focus_seq": 1,
                            "method": "GET",
                            "endpoint": "/items",
                            "query": {"offset_token": "tok-2"},
                            "trigger": "effect",
                        }
                    ],
                },
            },
        }
        with self.assertRaises(ValueError):
            duplicate_fetch.evaluate(request)

    def test_duplicate_request_id_rejected_within_same_event_stream(self) -> None:
        request = {
            "schema": 1,
            "events": [
                {
                    "request_id": "r1",
                    "navigation_id": "n1",
                    "focus_seq": 1,
                    "method": "GET",
                    "endpoint": "/items",
                    "query": {"page": 1},
                    "trigger": "retry",
                    "retry_reason": "timeout",
                },
                {
                    "request_id": "r1",
                    "navigation_id": "n1",
                    "focus_seq": 1,
                    "method": "GET",
                    "endpoint": "/items",
                    "query": {"page": 1},
                    "trigger": "retry",
                    "retry_reason": "timeout",
                },
            ],
        }
        with self.assertRaisesRegex(ValueError, "duplicate request_id in events"):
            duplicate_fetch.evaluate(request)

    def test_pagination_query_rejects_non_scalar_even_when_page_is_set(self) -> None:
        request = {
            "schema": 1,
            "pagination_key": "cursor_token",
            "events": [
                {
                    "request_id": "r1",
                    "navigation_id": "n1",
                    "focus_seq": 1,
                    "method": "GET",
                    "endpoint": "/items",
                    "page": 1,
                    "query": {"cursor_token": {"nested": "raw-value"}},
                    "trigger": "effect",
                }
            ],
        }
        with self.assertRaises(ValueError):
            duplicate_fetch.evaluate(request)


if __name__ == "__main__":
    unittest.main()
