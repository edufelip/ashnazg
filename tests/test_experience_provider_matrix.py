"""Unit tests for G01 provider capability matrix (scripts.experience.provider_matrix)."""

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

from scripts.experience.provider_matrix import evaluate, load_request, write_report_atomic

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_PATH = REPO_ROOT / "examples" / "social" / "provider-matrix.json"


class ProviderMatrixTests(unittest.TestCase):
    def test_worked_example_fixture(self) -> None:
        fixture = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
        with (
            mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")),
        ):
            report = evaluate(fixture)

        self.assertEqual(report["schema"], 1)
        self.assertEqual(report["outcome"], "failed")
        self.assertIs(report["available"], False)
        self.assertEqual(report["outbound_requests"], 0)
        self.assertIs(report["remote_write_exposed"], False)
        self.assertEqual(report["drafts_created"], 0)
        self.assertEqual(report["uploads_performed"], 0)
        self.assertEqual(report["live_execution"], "not_performed")

        rows = {row["id"]: row for row in report["results"]}
        tiktok = rows["tiktok_internal_direct_post"]
        self.assertEqual(tiktok["status"], "unavailable")
        self.assertIs(tiktok["available"], False)
        self.assertEqual(tiktok["outbound_requests"], 0)
        self.assertIn("provider_audience_restricted", tiktok["reasons"])
        self.assertTrue(tiktok["human_export_alternative"])

        local_preview = rows["local_preview_without_account"]
        self.assertEqual(local_preview["status"], "available_locally")
        self.assertIs(local_preview["available"], True)
        self.assertIs(local_preview["requires_account_connection"], False)
        self.assertEqual(local_preview["outbound_requests"], 0)

    def test_internal_tiktok_stays_unavailable_with_all_scopes_and_approvals(self) -> None:
        request = {
            "schema": 1,
            "as_of_date": "2026-12-23",
            "queries": [
                {
                    "provider": "tiktok",
                    "operation": "tiktok_direct_post",
                    "profile": "internal_only",
                    "account_class": "creator",
                    "credentials_present": True,
                    "granted_scopes": ["video.publish", "user.info.basic"],
                    "user_approved": True,
                    "operator_confirmed": True,
                    "policy_fixture": "internal_uploader_ineligible",
                    "policy_current": True,
                }
            ],
        }
        report = evaluate(request)

        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["status"], "unavailable")
        self.assertIs(report["available"], False)
        self.assertIn("provider_audience_restricted", report["reasons"])
        self.assertEqual(report["human_export_alternative"], "local_crop_preview_and_manual_upload")
        self.assertEqual(report["outbound_requests"], 0)
        self.assertIs(report["remote_write_exposed"], False)

    def test_local_preview_and_export_without_account(self) -> None:
        for operation in ("local_crop_preview", "local_handoff_export"):
            with self.subTest(operation=operation):
                report = evaluate({
                    "schema": 1,
                    "as_of_date": "2026-12-23",
                    "queries": [
                        {
                            "provider": "local",
                            "operation": operation,
                            "intended_use": "internal_only",
                            "credentials_present": False,
                        }
                    ],
                })
                self.assertEqual(report["outcome"], "passed")
                self.assertEqual(report["status"], "available_locally")
                self.assertIs(report["available"], True)
                self.assertEqual(report["missing_conditions"], [])
                self.assertEqual(report["outbound_requests"], 0)

    def test_instagram_professional_vs_personal(self) -> None:
        request = {
            "schema": 1,
            "as_of_date": "2026-12-23",
            "queries": [
                {
                    "id": "ig_pro_publish_ok",
                    "provider": "instagram",
                    "operation": "instagram_publish",
                    "profile": "internal_only",
                    "account_class": "professional",
                    "credentials_present": True,
                    "granted_scopes": ["instagram_content_publish"],
                    "user_approved": True,
                },
                {
                    "id": "ig_personal_publish_blocked",
                    "provider": "instagram",
                    "operation": "instagram_publish",
                    "profile": "internal_only",
                    "account_class": "personal",
                    "credentials_present": True,
                    "granted_scopes": ["instagram_content_publish"],
                    "user_approved": True,
                },
                {
                    "id": "ig_pro_insights_ok",
                    "provider": "instagram",
                    "operation": "instagram_insights",
                    "profile": "public_creator_app",
                    "account_class": "professional",
                    "credentials_present": True,
                    "granted_scopes": ["instagram_basic", "instagram_manage_insights"],
                },
                {
                    "id": "ig_pro_insights_missing_scope",
                    "provider": "instagram",
                    "operation": "instagram_insights",
                    "profile": "public_creator_app",
                    "account_class": "professional",
                    "credentials_present": True,
                    "granted_scopes": ["instagram_basic"],
                },
            ],
        }
        report = evaluate(request)
        rows = {row["id"]: row for row in report["results"]}

        self.assertEqual(rows["ig_pro_publish_ok"]["status"], "eligible_for_review")
        self.assertIs(rows["ig_pro_publish_ok"]["available"], True)
        self.assertIs(rows["ig_pro_publish_ok"]["remote_write_exposed"], False)

        self.assertEqual(rows["ig_personal_publish_blocked"]["status"], "unavailable")
        self.assertIs(rows["ig_personal_publish_blocked"]["available"], False)
        self.assertIn("account_class_ineligible", rows["ig_personal_publish_blocked"]["reasons"])

        self.assertEqual(rows["ig_pro_insights_ok"]["status"], "eligible_for_review")
        self.assertIs(rows["ig_pro_insights_ok"]["available"], True)

        self.assertEqual(rows["ig_pro_insights_missing_scope"]["status"], "unavailable")
        self.assertIn(
            "missing_scope:instagram_manage_insights",
            rows["ig_pro_insights_missing_scope"]["missing_conditions"],
        )
        self.assertEqual(rows["ig_pro_insights_missing_scope"]["human_export_alternative"], "manual_insights_export")

    def test_missing_conditions_collected_together(self) -> None:
        report = evaluate({
            "schema": 1,
            "as_of_date": "2026-12-23",
            "queries": [
                {
                    "provider": "tiktok",
                    "operation": "tiktok_direct_post",
                    "profile": "public_creator_app",
                    "account_class": "creator",
                    "credentials_present": False,
                    "granted_scopes": [],
                    "user_approved": False,
                }
            ],
        })
        self.assertEqual(report["status"], "unavailable")
        self.assertEqual(report["reasons"], ["missing_requirements"])
        self.assertEqual(
            report["missing_conditions"],
            ["missing_credentials", "missing_scope:video.publish", "missing_user_approval"],
        )

    def test_policy_freshness_and_completeness(self) -> None:
        # Unknown operation
        unknown = evaluate({
            "schema": 1,
            "as_of_date": "2026-12-23",
            "queries": [
                {
                    "provider": "unknown_network",
                    "operation": "mystery_op",
                    "profile": "internal_only",
                }
            ],
        })
        self.assertEqual(unknown["outcome"], "inconclusive")
        self.assertEqual(unknown["status"], "unknown")
        self.assertIs(unknown["available"], False)
        self.assertIn("policy_unknown", unknown["reasons"])

        # Expired via policy_current=False
        stale_flag = evaluate({
            "schema": 1,
            "as_of_date": "2026-12-23",
            "queries": [
                {
                    "provider": "local",
                    "operation": "local_crop_preview",
                    "profile": "internal_only",
                    "policy_current": False,
                }
            ],
        })
        self.assertEqual(stale_flag["outcome"], "inconclusive")
        self.assertEqual(stale_flag["status"], "unknown")
        self.assertIn("policy_expired", stale_flag["reasons"])

        # Expired via reviewed_date age > max_age_days
        expired = evaluate({
            "schema": 1,
            "as_of_date": "2026-12-23",
            "policy_rules": [
                {
                    "provider": "custom",
                    "operation": "post",
                    "category": "external_action",
                    "official_url": "https://example.invalid/policy",
                    "reviewed_date": "2026-01-01",
                    "max_age_days": 90,
                    "permitted_audiences": ["any"],
                    "eligible_account_classes": ["any"],
                    "required_scopes": [],
                    "requires_credentials": False,
                    "requires_user_approval": False,
                    "requires_app_review": False,
                    "human_export_alternative": "manual_export",
                }
            ],
            "queries": [{"provider": "custom", "operation": "post", "profile": "internal_only"}],
        })
        self.assertEqual(expired["outcome"], "inconclusive")
        self.assertEqual(expired["status"], "unknown")
        self.assertIn("policy_expired", expired["reasons"])

        # Future-dated policy
        future = evaluate({
            "schema": 1,
            "as_of_date": "2026-12-23",
            "policy_rules": [
                {
                    "provider": "custom",
                    "operation": "post",
                    "category": "external_action",
                    "official_url": "https://example.invalid/policy",
                    "reviewed_date": "2027-01-15",
                    "max_age_days": 90,
                    "permitted_audiences": ["any"],
                    "eligible_account_classes": ["any"],
                    "required_scopes": [],
                    "requires_credentials": False,
                    "requires_user_approval": False,
                    "requires_app_review": False,
                    "human_export_alternative": "manual_export",
                }
            ],
            "queries": [{"provider": "custom", "operation": "post", "profile": "internal_only"}],
        })
        self.assertEqual(future["outcome"], "inconclusive")
        self.assertEqual(future["status"], "unknown")
        self.assertIn("policy_future_dated", future["reasons"])

        # Incomplete rule (missing official_url / non-https official_url / missing permitted_audiences)
        for bad_rule in (
            {
                "provider": "custom",
                "operation": "incomplete",
                "category": "external_action",
                "reviewed_date": "2026-12-20",
                "max_age_days": 90,
                "permitted_audiences": ["any"],
                "eligible_account_classes": ["any"],
                "required_scopes": [],
                "requires_credentials": False,
                "requires_user_approval": False,
                "requires_app_review": False,
                "human_export_alternative": "manual_export",
            },
            {
                "provider": "custom",
                "operation": "incomplete",
                "category": "external_action",
                "official_url": "http://insecure.invalid/policy",
                "reviewed_date": "2026-12-20",
                "max_age_days": 90,
                "permitted_audiences": ["any"],
                "eligible_account_classes": ["any"],
                "required_scopes": [],
                "requires_credentials": False,
                "requires_user_approval": False,
                "requires_app_review": False,
                "human_export_alternative": "manual_export",
            },
            {
                "provider": "custom",
                "operation": "incomplete",
                "category": "external_action",
                "official_url": "https://example.invalid/policy",
                "reviewed_date": "2026-12-20",
                "max_age_days": 90,
                "eligible_account_classes": ["any"],
                "required_scopes": [],
                "requires_credentials": False,
                "requires_user_approval": False,
                "requires_app_review": False,
                "human_export_alternative": "manual_export",
            },
        ):
            with self.subTest(bad_rule=bad_rule):
                report = evaluate({
                    "schema": 1,
                    "as_of_date": "2026-12-23",
                    "policy_rules": [bad_rule],
                    "queries": [{"provider": "custom", "operation": "incomplete", "profile": "internal_only"}],
                })
                self.assertEqual(report["status"], "unknown")
                self.assertIn("policy_incomplete", report["reasons"])

    def test_invalid_official_url_fails_closed_and_is_scrubbed(self) -> None:
        bad_urls = (
            "https://user:pass@example.invalid/policy",
            "https://example.invalid/policy?mode=draft",
            "https://example.invalid/policy#section",
            "https://example.invalid/policy\nInjected: yes",
            "https://example.invalid/policy with space",
            "https:///missing-host",
        )
        for bad_url in bad_urls:
            with self.subTest(official_url=bad_url):
                report = evaluate({
                    "schema": 1,
                    "as_of_date": "2026-12-23",
                    "policy_rules": [
                        {
                            "provider": "custom",
                            "operation": "post",
                            "category": "external_action",
                            "official_url": bad_url,
                            "reviewed_date": "2026-12-20",
                            "max_age_days": 90,
                            "permitted_audiences": ["any"],
                            "eligible_account_classes": ["any"],
                            "required_scopes": [],
                            "requires_credentials": False,
                            "requires_user_approval": False,
                            "requires_app_review": False,
                            "human_export_alternative": "manual_export",
                        }
                    ],
                    "queries": [{"provider": "custom", "operation": "post", "profile": "internal_only"}],
                })
                self.assertEqual(report["status"], "unknown")
                self.assertIs(report["available"], False)
                self.assertIn("policy_incomplete", report["reasons"])
                self.assertIsNone(report["results"][0]["official_url"])
                self.assertNotIn("user:pass", json.dumps(report))

    def test_rejects_api_token_prefixes_in_granted_scopes(self) -> None:
        synthetic_tokens = (
            "ghp_" + "a" * 36,
            "sk-" + "b" * 24,
        )
        for tok in synthetic_tokens:
            with self.subTest(prefix=tok[:4]), self.assertRaises(ValueError):
                evaluate({
                    "schema": 1,
                    "as_of_date": "2026-12-23",
                    "queries": [
                        {
                            "provider": "tiktok",
                            "operation": "tiktok_direct_post",
                            "profile": "public_creator_app",
                            "account_class": "creator",
                            "credentials_present": True,
                            "granted_scopes": [tok],
                            "user_approved": True,
                        }
                    ],
                })

    def test_synthetic_provider_project_independence(self) -> None:
        synthetic_rules = [
            {
                "provider": "acme_feed",
                "operation": "acme_publish_clip",
                "category": "external_action",
                "official_url": "https://acme.example/docs/clips",
                "reviewed_date": "2026-12-20",
                "max_age_days": 120,
                "permitted_audiences": ["partner_studio"],
                "eligible_account_classes": ["verified_studio"],
                "required_scopes": ["clips.write", "media.upload"],
                "requires_credentials": True,
                "requires_user_approval": True,
                "requires_app_review": True,
                "human_export_alternative": "acme_bundle_zip",
            }
        ]
        ok = evaluate({
            "schema": 1,
            "as_of_date": "2026-12-23",
            "policy_rules": synthetic_rules,
            "queries": [
                {
                    "provider": "acme_feed",
                    "operation": "acme_publish_clip",
                    "intended_use": "partner_studio",
                    "account_class": "verified_studio",
                    "credentials_present": True,
                    "granted_scopes": ["clips.write", "media.upload"],
                    "user_approved": True,
                }
            ],
        })
        self.assertEqual(ok["outcome"], "passed")
        self.assertEqual(ok["status"], "eligible_for_review")
        self.assertIs(ok["available"], True)
        self.assertEqual(ok["outbound_requests"], 0)

        denied = evaluate({
            "schema": 1,
            "as_of_date": "2026-12-23",
            "policy_rules": synthetic_rules,
            "queries": [
                {
                    "provider": "acme_feed",
                    "operation": "acme_publish_clip",
                    "intended_use": "partner_studio",
                    "account_class": "hobbyist",
                    "credentials_present": True,
                    "granted_scopes": ["clips.write", "media.upload"],
                    "user_approved": True,
                }
            ],
        })
        self.assertEqual(denied["outcome"], "failed")
        self.assertEqual(denied["status"], "unavailable")
        self.assertIn("account_class_ineligible", denied["reasons"])
        self.assertEqual(denied["human_export_alternative"], "acme_bundle_zip")

    def test_validation_rejects_secrets_and_unknown_keys(self) -> None:
        base = {
            "schema": 1,
            "as_of_date": "2026-12-23",
            "queries": [{"provider": "local", "operation": "local_crop_preview", "profile": "internal_only"}],
        }
        # Secret key names
        for key in ("token", "secret", "password", "passwd", "api_key", "apikey", "authorization", "cookie"):
            bad = copy.deepcopy(base)
            bad["queries"][0][key] = "redacted"
            with self.subTest(secret_key=key), self.assertRaises(ValueError):
                evaluate(bad)

        # Credential literal embedded in value
        bad_lit = copy.deepcopy(base)
        bad_lit["queries"][0]["profile"] = "token=abc123"
        with self.assertRaises(ValueError):
            evaluate(bad_lit)

        # Unknown top-level key
        bad_top = copy.deepcopy(base)
        bad_top["extra"] = True
        with self.assertRaises(ValueError):
            evaluate(bad_top)

        # Bad schema type (bool is subclass of int)
        bad_schema = copy.deepcopy(base)
        bad_schema["schema"] = True
        with self.assertRaises(ValueError):
            evaluate(bad_schema)

        # Invalid calendar date
        bad_date = copy.deepcopy(base)
        bad_date["as_of_date"] = "2026-02-30"
        with self.assertRaises(ValueError):
            evaluate(bad_date)

        # Empty queries
        bad_empty = copy.deepcopy(base)
        bad_empty["queries"] = []
        with self.assertRaises(ValueError):
            evaluate(bad_empty)

    def test_file_backed_repeatability_and_no_side_effects(self) -> None:
        source_bytes = EXAMPLE_PATH.read_bytes()
        outputs: list[bytes] = []

        for _ in range(2):
            with tempfile.TemporaryDirectory() as tmp:
                req_path = Path(tmp) / "request.json"
                out_path = Path(tmp) / "report.json"
                req_path.write_bytes(source_bytes)
                loaded = load_request(req_path)
                with (
                    mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
                    mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")),
                ):
                    report = evaluate(loaded)
                write_report_atomic(out_path, report)
                outputs.append(out_path.read_bytes())
                self.assertEqual(req_path.read_bytes(), source_bytes)

        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(EXAMPLE_PATH.read_bytes(), source_bytes)

    def test_loader_rejects_symlink_and_oversize(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "real.json"
            link = Path(tmp) / "link.json"
            real.write_bytes(EXAMPLE_PATH.read_bytes())
            os.symlink(real, link)
            with self.assertRaises(ValueError):
                load_request(link)

            huge = Path(tmp) / "huge.json"
            huge.write_bytes(b" " * (1024 * 1024 + 1))
            with self.assertRaises(ValueError):
                load_request(huge)

    def test_loader_rejects_symlinked_parent_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            real_dir = Path(tmp) / "real_dir"
            real_dir.mkdir()
            req = real_dir / "req.json"
            req.write_bytes(EXAMPLE_PATH.read_bytes())
            sym_dir = Path(tmp) / "sym_dir"
            os.symlink(real_dir, sym_dir)
            with self.assertRaises(ValueError):
                load_request(sym_dir / "req.json")


if __name__ == "__main__":
    unittest.main()
