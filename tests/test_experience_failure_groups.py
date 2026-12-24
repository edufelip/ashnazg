"""Tests for offline failure grouping (C04)."""

from __future__ import annotations

import copy
import json
import os
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.experience import failure_groups


FIXTURE_PATH = Path(__file__).resolve().parent.parent / "examples" / "debugging" / "failure-groups.json"


class FailureGroupsTests(unittest.TestCase):
    def test_worked_example_compact_tuples(self) -> None:
        request = {
            "schema": 1,
            "failures": [
                ["en", "save.count", "Store.save"],
                ["pt", "save.count", "Store.save"],
                ["en", "auth.expired", "Auth.check"],
            ],
        }
        snapshot = copy.deepcopy(request)
        report = failure_groups.evaluate(request)

        self.assertEqual(request, snapshot, "evaluate must not mutate input request")
        self.assertEqual(report["schema"], 1)
        self.assertEqual(report["group_sizes"], [2, 1])
        self.assertEqual(report["totals"]["failures"], 3)
        self.assertEqual(report["totals"]["groups"], 2)
        self.assertEqual(report["totals"]["first_attempts"], 3)
        self.assertEqual(report["totals"]["recoveries"], 0)
        self.assertEqual(report["live_execution"], "not_performed")

        keys = [g["cluster_key"] for g in report["groups"]]
        self.assertEqual(len(keys), len(set(keys)))

    def test_three_languages_group_together_with_recovery_counts_and_links(self) -> None:
        request = failure_groups.load_request(FIXTURE_PATH)
        report = failure_groups.evaluate(request)

        self.assertEqual(report["group_sizes"], [3, 1])
        self.assertEqual(report["totals"]["failures"], 4)
        self.assertEqual(report["totals"]["groups"], 2)
        self.assertEqual(report["totals"]["first_attempts"], 3)
        self.assertEqual(report["totals"]["recoveries"], 1)

        save_group = report["groups"][0]
        self.assertEqual(save_group["first_attempt_count"], 2)
        self.assertEqual(save_group["recovery_count"], 1)
        self.assertEqual(save_group["signature"]["assertion_id"], "save.count")
        self.assertEqual(save_group["signature"]["exception_class"], "AssertionError")
        self.assertEqual(
            save_group["signature"]["endpoint_template"],
            "/v1/projects/{id}/items/{uuid}",
        )
        # Members sorted by (attempt, case_id, record_index)
        self.assertEqual(
            [m["case_id"] for m in save_group["members"]],
            ["save-flow-en", "save-flow-pt", "save-flow-es"],
        )
        self.assertEqual(
            [m["attempt_ref"] for m in save_group["members"]],
            [
                "recordings/0/receipt.json",
                "recordings/1/receipt.json",
                "recordings/2/receipt.json",
            ],
        )

        summary = failure_groups.render_summary(report)
        self.assertIn(save_group["cluster_key"], summary)
        self.assertIn("first=2", summary)
        self.assertIn("recovery=1", summary)
        self.assertIn("recordings/0/receipt.json", summary)
        self.assertIn("recordings/2/receipt.json", summary)

    def test_same_screen_different_assertions_stay_separate(self) -> None:
        request = {
            "schema": 1,
            "failures": [
                {
                    "case_id": "case-a",
                    "screen": "CheckoutScreen",
                    "stage": "submit",
                    "assertion_id": "total.matches",
                    "stack": ["Checkout.submit"],
                },
                {
                    "case_id": "case-b",
                    "screen": "CheckoutScreen",
                    "stage": "submit",
                    "assertion_id": "tax.present",
                    "stack": ["Checkout.submit"],
                },
            ],
        }
        report = failure_groups.evaluate(request)
        self.assertEqual(report["group_sizes"], [1, 1])

    def test_missing_stack_and_unknown_signatures_never_merge(self) -> None:
        request = {
            "schema": 1,
            "failures": [
                {
                    "case_id": "unknown-1",
                    "screen": "HomeScreen",
                    "stage": "render",
                    "message": "Something went wrong",
                },
                {
                    "case_id": "unknown-2",
                    "screen": "HomeScreen",
                    "stage": "render",
                    "message": "Something went wrong",
                },
                {
                    "case_id": "unknown-3",
                    "locale": "pt",
                    "screen": "HomeScreen",
                    "stage": "render",
                    "message": "Algo deu errado",
                },
            ],
        }
        report = failure_groups.evaluate(request)
        self.assertEqual(report["group_sizes"], [1, 1, 1])
        for group in report["groups"]:
            self.assertFalse(group["signature_known"])

    def test_build_family_separates_symbolicated_and_unsymbolicated(self) -> None:
        request = {
            "schema": 1,
            "failures": [
                {
                    "case_id": "sym-1",
                    "assertion_id": "save.count",
                    "stack": ["Store.save"],
                    "build_family": "android-symbolicated",
                },
                {
                    "case_id": "raw-1",
                    "assertion_id": "save.count",
                    "stack": ["Store.save"],
                    "build_family": "android-unsymbolicated",
                },
            ],
        }
        report = failure_groups.evaluate(request)
        self.assertEqual(report["group_sizes"], [1, 1])
        families = {g["signature"]["build_family"] for g in report["groups"]}
        self.assertEqual(families, {"android-symbolicated", "android-unsymbolicated"})

    def test_path_and_request_id_normalization_preserves_identity(self) -> None:
        request = {
            "schema": 1,
            "failures": [
                {
                    "case_id": "run-1",
                    "assertion_id": "cart.total",
                    "exception_class": "ValueError",
                    "stack": ["/Users/alice/work/repo/src/Cart.py:12:3 Cart.total"],
                    "endpoint": "/api/v2/carts/9001/items/550e8400-e29b-41d4-a716-446655440000?ts=111",
                    "request_id": "req-12345",
                },
                {
                    "case_id": "run-2",
                    "assertion_id": "cart.total",
                    "exception_class": "ValueError",
                    "stack": ["/home/runner/builds/repo/src/Cart.py:99:7 Cart.total"],
                    "endpoint": "/api/v2/carts/104/items/123e4567-e89b-12d3-a456-426614174000?ts=222",
                    "request_id": "req-99887",
                },
            ],
        }
        report = failure_groups.evaluate(request)
        self.assertEqual(report["group_sizes"], [2])
        sig = report["groups"][0]["signature"]
        self.assertEqual(sig["exception_class"], "ValueError")
        self.assertEqual(sig["assertion_id"], "cart.total")
        self.assertEqual(sig["stack"], ["<build>/src/Cart.py Cart.total"])
        self.assertEqual(sig["endpoint_template"], "/api/v2/carts/{id}/items/{uuid}?ts={val}")
        self.assertEqual(sig["request_class"], "req-{num}")

    def test_project_independence_namespace_isolation(self) -> None:
        base_failures = [
            {
                "case_id": "alpha-1",
                "namespace": "alpha-app",
                "assertion_id": "save.count",
                "stack": ["Store.save"],
            },
            {
                "case_id": "beta-1",
                "namespace": "beta-app",
                "assertion_id": "save.count",
                "stack": ["Store.save"],
            },
        ]
        isolated = failure_groups.evaluate({"schema": 1, "failures": base_failures})
        self.assertEqual(isolated["group_sizes"], [1, 1])

        compared = failure_groups.evaluate(
            {"schema": 1, "compare_namespaces": True, "failures": base_failures}
        )
        self.assertEqual(compared["group_sizes"], [2])

    def test_determinism_unchanged_input_and_no_network_or_subprocess(self) -> None:
        original_bytes = FIXTURE_PATH.read_bytes()
        reports = []
        with (
            mock.patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden")),
            mock.patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")),
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")),
            mock.patch.object(subprocess, "run", side_effect=AssertionError("subprocess forbidden")),
        ):
            for _ in range(2):
                with tempfile.TemporaryDirectory() as tmp:
                    in_path = Path(tmp) / "input.json"
                    out_path = Path(tmp) / "report.json"
                    in_path.write_bytes(original_bytes)
                    loaded = failure_groups.load_request(in_path)
                    report = failure_groups.evaluate(loaded)
                    failure_groups.write_report_atomic(out_path, report)
                    self.assertEqual(in_path.read_bytes(), original_bytes)
                    self.assertEqual(os.stat(out_path).st_mode & 0o777, 0o600)
                    reports.append(report)

        self.assertEqual(reports[0], reports[1])
        self.assertEqual(FIXTURE_PATH.read_bytes(), original_bytes)

    def test_validation_rejects_bad_schema_and_unknown_keys(self) -> None:
        with self.assertRaises(ValueError):
            failure_groups.evaluate({"schema": 2, "failures": []})
        with self.assertRaises(ValueError):
            failure_groups.evaluate({"schema": True, "failures": []})
        with self.assertRaises(ValueError):
            failure_groups.evaluate({"schema": 1, "extra": 1, "failures": []})
        with self.assertRaises(ValueError):
            failure_groups.evaluate(
                {"schema": 1, "failures": [{"case_id": "x", "unknown_field": "y"}]}
            )
        with self.assertRaises(ValueError):
            failure_groups.evaluate(
                {"schema": 1, "failures": [{"case_id": "x", "attempt": True}]}
            )

    def test_security_rejects_secret_keys_literals_and_token_prefixes(self) -> None:
        cases = [
            {"schema": 1, "failures": [{"case_id": "x", "password": "abc"}]},
            {"schema": 1, "failures": [{"case_id": "x", "api_key": "abc"}]},
            {"schema": 1, "failures": [{"case_id": "x", "message": "Authorization: Bearer supersecret"}]},
            {"schema": 1, "failures": [{"case_id": "x", "message": "leaked ghp_1234567890abcdef"}]},
            {"schema": 1, "failures": [{"case_id": "x", "message": "leaked sk-1234567890abcdef"}]},
        ]
        for payload in cases:
            with self.assertRaises(ValueError) as ctx:
                failure_groups.evaluate(payload)
            msg = str(ctx.exception)
            self.assertNotIn("supersecret", msg)
            self.assertNotIn("ghp_1234567890abcdef", msg)
            self.assertNotIn("sk-1234567890abcdef", msg)

    def test_loader_rejects_symlinks_and_oversized_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_file = root / "real.json"
            real_file.write_text(json.dumps({"schema": 1, "failures": []}), encoding="utf-8")
            link_file = root / "link.json"
            link_file.symlink_to(real_file)
            with self.assertRaises(ValueError):
                failure_groups.load_request(link_file)

            real_dir = root / "real_dir"
            real_dir.mkdir()
            nested = real_dir / "req.json"
            nested.write_text(json.dumps({"schema": 1, "failures": []}), encoding="utf-8")
            link_dir = root / "link_dir"
            link_dir.symlink_to(real_dir)
            with self.assertRaises(ValueError):
                failure_groups.load_request(link_dir / "req.json")

            big_file = root / "big.json"
            big_file.write_bytes(b" " * (1024 * 1024 + 1))
            with self.assertRaises(ValueError):
                failure_groups.load_request(big_file)

            with self.assertRaises(ValueError):
                failure_groups.write_report_atomic(link_file, {"schema": 1})
            with self.assertRaises(ValueError):
                failure_groups.write_report_atomic(real_dir, {"schema": 1})

    def test_validate_ref_rejects_unsafe_schemes_controls_and_traversal(self) -> None:
        bad_refs = [
            "javascript:alert(1)",
            "http://evil.com/a",
            "data:text/html,<script>",
            "file:///etc/passwd",
            "C:/Windows/win.ini",
            "a\nb",
            "a\rb",
            "a\x00b",
            "a\x7fb",
            "a\\b",
            "../escape",
            "dir/../escape",
            "/abs/path",
            " /abs/path.json",
            " ../secret.json",
            " recordings/0/receipt.json",
            "recordings/0/receipt.json ",
            "",
            "   ",
        ]
        for field in ("attempt_ref", "artifact_ref"):
            for bad_ref in bad_refs:
                with self.subTest(field=field, bad_ref=bad_ref):
                    with self.assertRaises(ValueError):
                        failure_groups.evaluate(
                            {
                                "schema": 1,
                                "failures": [{"case_id": "x", field: bad_ref}],
                            }
                        )

    def test_distinct_messages_without_typed_key_stay_separate(self) -> None:
        # Without stack or typed key: distinct messages stay separate and signature_known is False.
        no_stack = failure_groups.evaluate(
            {
                "schema": 1,
                "failures": [
                    {
                        "case_id": "case-funds",
                        "exception_class": "ValueError",
                        "message": "Insufficient funds",
                    },
                    {
                        "case_id": "case-camera",
                        "exception_class": "ValueError",
                        "message": "Camera permission denied",
                    },
                ],
            }
        )
        self.assertEqual(no_stack["group_sizes"], [1, 1])
        self.assertTrue(all(not g["signature_known"] for g in no_stack["groups"]))

        # Even with matching stack, distinct messages without assertion_id/error_key stay separate.
        with_stack = failure_groups.evaluate(
            {
                "schema": 1,
                "failures": [
                    {
                        "case_id": "case-funds",
                        "exception_class": "ValueError",
                        "stack": ["App.handle"],
                        "message": "Insufficient funds",
                    },
                    {
                        "case_id": "case-camera",
                        "exception_class": "ValueError",
                        "stack": ["App.handle"],
                        "message": "Camera permission denied",
                    },
                ],
            }
        )
        self.assertEqual(with_stack["group_sizes"], [1, 1])

    def test_token_prefix_allows_ordinary_hyphenated_words(self) -> None:
        result = failure_groups.evaluate(
            {
                "schema": 1,
                "failures": [
                    {
                        "case_id": "task-1",
                        "assertion_id": "disk-full",
                        "stage": "risk-check",
                        "stack": ["MaskBox.render"],
                        "message": "ask-user retry mask-value",
                    }
                ],
            }
        )
        self.assertEqual(result["group_sizes"], [1])
        with self.assertRaises(ValueError):
            failure_groups.evaluate(
                {
                    "schema": 1,
                    "failures": [{"case_id": "x", "message": "sk-1234567890abcdef"}],
                }
            )


if __name__ == "__main__":
    unittest.main()
