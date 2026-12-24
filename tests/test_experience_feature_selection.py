"""Tests for N04 reachable feature test selection (shadow mode)."""

from __future__ import annotations

import copy
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.experience import feature_selection


class FeatureSelectionTests(unittest.TestCase):
    def _rich_graph_request(self) -> dict:
        return {
            "schema": 1,
            "mode": "shadow",
            "graph_revision": "rev-2026-12-24-a",
            "expected_revision": "rev-2026-12-24-a",
            "changed_files": ["auth/login_form.ts"],
            "component_imports": {
                "auth/login_form.ts": ["ui/button.ts"],
                "auth/login_service.ts": ["auth/login_form.ts"],
                "search/search_bar.ts": ["ui/input.ts"],
                "settings/profile.ts": ["ui/button.ts"],
                "ui/button.ts": [],
                "ui/input.ts": [],
            },
            "screen_components": {
                "login_screen": ["auth/login_service.ts", "auth/login_form.ts"],
                "search_screen": ["search/search_bar.ts"],
                "settings_screen": ["settings/profile.ts"],
            },
            "screen_cases": {
                "login_screen": ["case_login"],
                "search_screen": ["case_search"],
                "settings_screen": ["case_settings"],
            },
            "cases": [
                {"case_id": "case_setup", "mandatory": False, "prerequisites": []},
                {"case_id": "case_seed", "mandatory": False, "prerequisites": ["case_setup"]},
                {"case_id": "case_login", "mandatory": False, "prerequisites": ["case_seed"]},
                {"case_id": "case_search", "mandatory": False, "prerequisites": []},
                {"case_id": "case_settings", "mandatory": False, "prerequisites": []},
                {"case_id": "case_smoke", "mandatory": True, "prerequisites": []},
            ],
            "shared_modules": ["app/bootstrap.ts"],
            "retained_full_results": {
                "case_setup": "passed",
                "case_seed": "passed",
                "case_login": "passed",
                "case_search": "passed",
                "case_settings": "passed",
                "case_smoke": "passed",
            },
        }

    def test_worked_example_unknown_shared_expands_to_full(self) -> None:
        request = {
            "schema": 1,
            "given": {
                "changed": ["login", "unknown_shared"],
                "cases": ["login", "search", "setup"],
            },
        }
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "full")
        self.assertEqual(report["included"], ["login", "search", "setup"])
        self.assertEqual(report["excluded"], [])
        self.assertEqual(report["unknown_modules"], ["unknown_shared"])
        self.assertEqual(report["uncertainty"], "high")
        self.assertEqual(report["mode"], "shadow")
        self.assertFalse(report["ci_required_checks_changed"])
        self.assertEqual(report["live_execution"], "not_performed")

    def test_compact_top_level_form_supported(self) -> None:
        request = {
            "schema": 1,
            "changed": ["login", "unknown_shared"],
            "cases": ["login", "search", "setup"],
        }
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "full")
        self.assertEqual(report["included"], ["login", "search", "setup"])

    def test_narrow_selection_includes_transitive_prerequisites_and_mandatory_smoke(self) -> None:
        request = self._rich_graph_request()
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "narrow")
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(
            report["included"],
            ["case_login", "case_seed", "case_setup", "case_smoke"],
        )
        self.assertEqual(report["excluded"], ["case_search", "case_settings"])
        self.assertEqual(report["mandatory_cases"], ["case_smoke"])
        self.assertEqual(report["prerequisites_included"], ["case_seed", "case_setup"])
        self.assertEqual(report["missed_failing_cases"], [])
        self.assertEqual(report["mapping_gaps"], [])
        self.assertEqual(report["uncertainty"], "low")
        self.assertFalse(report["require_full"])
        self.assertFalse(report["ci_required_checks_changed"])

    def test_acceptance_withheld_changed_module_expands_to_full(self) -> None:
        request = self._rich_graph_request()
        request["changed_files"] = ["auth/login_form.ts", "core/unindexed_helper.ts"]
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "full")
        self.assertTrue(report["require_full"])
        self.assertEqual(report["unknown_modules"], ["core/unindexed_helper.ts"])
        self.assertEqual(
            report["included"],
            [
                "case_login",
                "case_search",
                "case_seed",
                "case_settings",
                "case_setup",
                "case_smoke",
            ],
        )
        self.assertEqual(report["uncertainty"], "high")
        self.assertTrue(any(g["target"] == "core/unindexed_helper.ts" for g in report["mapping_gaps"]))

    def test_failure_case_withheld_component_missed_regression_demands_full(self) -> None:
        request = self._rich_graph_request()
        # Withhold settings/profile.ts from screen_components/search mapping so
        # changing settings/profile.ts? Better: change ui/button.ts where
        # settings_screen component edge is withheld, while case_settings fails.
        request["changed_files"] = ["ui/button.ts"]
        request["screen_components"]["settings_screen"] = []
        request["retained_full_results"]["case_settings"] = "failed"
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "full")
        self.assertTrue(report["require_full"])
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["missed_failing_cases"], ["case_settings"])
        self.assertIn("selection_miss_detected", report["reasons"])
        self.assertEqual(report["uncertainty"], "high")
        self.assertTrue(
            any(g["kind"] == "missed_failing_case" and g["target"] == "case_settings" for g in report["mapping_gaps"])
        )
        self.assertIn("case_settings", report["included"])
        self.assertEqual(report["excluded"], [])

    def test_rename_normalizes_both_old_and_new_paths(self) -> None:
        request = self._rich_graph_request()
        request["changed_files"] = [
            {"from": "auth/login_form.ts", "to": "search/search_bar.ts"}
        ]
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "narrow")
        self.assertEqual(
            report["changed_modules"],
            ["auth/login_form.ts", "search/search_bar.ts"],
        )
        self.assertEqual(
            report["renamed_files"],
            [{"from": "auth/login_form.ts", "to": "search/search_bar.ts"}],
        )
        self.assertEqual(
            report["included"],
            ["case_login", "case_search", "case_seed", "case_setup", "case_smoke"],
        )
        self.assertEqual(report["excluded"], ["case_settings"])

    def test_rename_with_unknown_side_expands_to_full(self) -> None:
        request = self._rich_graph_request()
        request["changed_files"] = [
            {"from": "auth/login_form.ts", "to": "auth/login_v2.ts"}
        ]
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "full")
        self.assertEqual(report["unknown_modules"], ["auth/login_v2.ts"])

    def test_cyclic_imports_and_prerequisites_terminate(self) -> None:
        request = self._rich_graph_request()
        request["component_imports"] = {
            "mod/a.ts": ["mod/b.ts"],
            "mod/b.ts": ["mod/a.ts"],
            "mod/c.ts": ["mod/c.ts"],
        }
        request["screen_components"] = {
            "screen_a": ["mod/a.ts"],
            "screen_c": ["mod/c.ts"],
        }
        request["screen_cases"] = {
            "screen_a": ["case_a"],
            "screen_c": ["case_c"],
        }
        request["cases"] = [
            {"case_id": "case_a", "prerequisites": ["case_b"]},
            {"case_id": "case_b", "prerequisites": ["case_a"]},
            {"case_id": "case_c", "prerequisites": []},
            {"case_id": "case_smoke", "mandatory": True, "prerequisites": []},
        ]
        request["changed_files"] = ["mod/a.ts"]
        request["retained_full_results"] = {
            "case_a": "passed",
            "case_b": "passed",
            "case_c": "passed",
            "case_smoke": "passed",
        }
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "narrow")
        self.assertEqual(report["included"], ["case_a", "case_b", "case_smoke"])
        self.assertEqual(report["excluded"], ["case_c"])

    def test_stale_graph_revision_expands_to_full(self) -> None:
        request = self._rich_graph_request()
        request["expected_revision"] = "rev-2026-12-24-b"
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "full")
        self.assertIn("stale_graph", report["reasons"])
        self.assertEqual(report["uncertainty"], "high")
        self.assertTrue(report["graph_stale"])

    def test_explicit_graph_stale_flag_expands_to_full(self) -> None:
        request = self._rich_graph_request()
        request["graph_stale"] = True
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "full")
        self.assertIn("stale_graph", report["reasons"])

    def test_shared_module_change_expands_to_full(self) -> None:
        request = self._rich_graph_request()
        request["changed_files"] = ["app/bootstrap.ts"]
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "full")
        self.assertEqual(report["shared_modules_affected"], ["app/bootstrap.ts"])
        self.assertIn("shared_module_changed", report["reasons"])

    def test_green_vs_broken_consumer_comparison(self) -> None:
        green = self._rich_graph_request()
        broken = copy.deepcopy(green)
        broken["screen_components"]["settings_screen"] = []
        broken["changed_files"] = ["ui/button.ts"]
        broken["retained_full_results"]["case_settings"] = "failed"

        green_report = feature_selection.evaluate(green)
        broken_report = feature_selection.evaluate(broken)
        self.assertEqual(green_report["outcome"], "passed")
        self.assertEqual(green_report["scope"], "narrow")
        self.assertEqual(broken_report["outcome"], "failed")
        self.assertEqual(broken_report["scope"], "full")
        self.assertEqual(broken_report["missed_failing_cases"], ["case_settings"])

    def test_project_independence_renamed_modules_and_cases(self) -> None:
        request = {
            "schema": 1,
            "mode": "shadow",
            "graph_revision": "ledger-v7",
            "expected_revision": "ledger-v7",
            "changed_files": ["billing_calc"],
            "component_imports": {
                "billing_calc": [],
                "invoice_widget": ["billing_calc"],
                "help_panel": [],
            },
            "screen_components": {
                "invoice_screen": ["invoice_widget"],
                "help_screen": ["help_panel"],
            },
            "case_screens": {
                "case_export_pdf": ["invoice_screen"],
                "case_open_help": ["help_screen"],
            },
            "cases": [
                {"case_id": "case_export_pdf", "prerequisites": ["case_open_ledger"]},
                {"case_id": "case_open_ledger", "prerequisites": []},
                {"case_id": "case_open_help", "prerequisites": []},
                {"case_id": "case_boot_check", "mandatory": True},
            ],
            "retained_full_results": {
                "case_export_pdf": "passed",
                "case_open_ledger": "passed",
                "case_open_help": "passed",
                "case_boot_check": "passed",
            },
        }
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "narrow")
        self.assertEqual(
            report["included"],
            ["case_boot_check", "case_export_pdf", "case_open_ledger"],
        )
        self.assertEqual(report["excluded"], ["case_open_help"])

    def test_determinism_no_mutation_no_network_no_subprocess(self) -> None:
        fixture_path = REPO_ROOT / "examples" / "ci" / "feature-selection.json"
        if not fixture_path.exists():
            payload = self._rich_graph_request()
        else:
            payload = feature_selection.load_request(fixture_path)
        original_copy = copy.deepcopy(payload)
        raw_bytes = json.dumps(payload, sort_keys=True, indent=2).encode("utf-8")

        def forbid(*_args, **_kwargs):
            raise AssertionError("network or subprocess access is forbidden")

        reports = []
        with mock.patch.object(socket, "create_connection", forbid), \
             mock.patch.object(subprocess, "run", forbid), \
             mock.patch.object(subprocess, "Popen", forbid):
            for _ in range(2):
                with tempfile.TemporaryDirectory() as tmp:
                    in_path = Path(tmp) / "input.json"
                    out_path = Path(tmp) / "report.json"
                    in_path.write_bytes(raw_bytes)
                    loaded = feature_selection.load_request(in_path)
                    report = feature_selection.evaluate(loaded)
                    feature_selection.write_report_atomic(out_path, report)
                    self.assertEqual(in_path.read_bytes(), raw_bytes)
                    self.assertEqual(loaded, original_copy)
                    reports.append(out_path.read_text(encoding="utf-8"))
        self.assertEqual(reports[0], reports[1])

    def test_withheld_dependent_expands_without_any_retained_results(self) -> None:
        request = self._rich_graph_request()
        request["changed_files"] = ["ui/button.ts"]
        request["screen_components"]["settings_screen"] = []
        del request["retained_full_results"]
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "full")
        self.assertEqual(report["uncertainty"], "high")
        self.assertIn("mapping_gap", report["reasons"])
        self.assertIn(
            {"kind": "unmapped_component", "target": "settings/profile.ts"},
            [{"kind": g["kind"], "target": g["target"]} for g in report["mapping_gaps"]],
        )
        self.assertEqual(report["unknown_modules"], [])

    def test_affected_screen_without_observed_case_expands(self) -> None:
        request = self._rich_graph_request()
        request["changed_files"] = ["ui/button.ts"]
        request["screen_cases"]["settings_screen"] = []
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "full")
        self.assertIn(
            ("screen_without_cases", "settings_screen"),
            [(g["kind"], g["target"]) for g in report["mapping_gaps"]],
        )

    def _assert_full_with_gap(self, request: dict, kind: str, target: str) -> None:
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "full")
        self.assertEqual(report["uncertainty"], "high")
        self.assertIn((kind, target), [(g["kind"], g["target"]) for g in report["mapping_gaps"]])

    def test_holes_anywhere_in_the_graph_expand_and_are_named(self) -> None:
        # None of these are reachable from the changed module, so they can only be
        # seen by checking the graph itself.
        no_record = self._rich_graph_request()
        del no_record["component_imports"]["settings/profile.ts"]
        self._assert_full_with_gap(no_record, "missing_import_record", "settings/profile.ts")

        no_components = self._rich_graph_request()
        del no_components["screen_components"]["settings_screen"]
        self._assert_full_with_gap(no_components, "screen_without_components", "settings_screen")

        no_screen = self._rich_graph_request()
        no_screen["cases"].append({"case_id": "case_checkout"})
        no_screen["retained_full_results"]["case_checkout"] = "passed"
        self._assert_full_with_gap(no_screen, "unmapped_case", "case_checkout")

        no_imports = self._rich_graph_request()
        del no_imports["component_imports"]
        self._assert_full_with_gap(no_imports, "missing_import_record", "search/search_bar.ts")

    def test_excluded_prerequisite_without_a_screen_expands(self) -> None:
        # case_setup and case_seed have no screen. A login change selects them as
        # prerequisites; a search change would exclude them without knowing why.
        request = self._rich_graph_request()
        request["changed_files"] = ["search/search_bar.ts"]
        self._assert_full_with_gap(request, "unmapped_case", "case_setup")

    def test_case_that_depends_on_an_affected_case_is_included(self) -> None:
        # case_settings logs in first, so it runs the changed login code as well.
        request = self._rich_graph_request()
        request["cases"][4]["prerequisites"] = ["case_login"]
        request["cases"].append({"case_id": "case_logout", "prerequisites": ["case_settings"]})
        request["screen_cases"]["settings_screen"].append("case_logout")
        request["retained_full_results"].update(case_settings="failed", case_logout="passed")
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "narrow")
        self.assertEqual(report["excluded"], ["case_search"])
        self.assertEqual(report["prerequisites_included"], ["case_seed", "case_setup"])
        self.assertEqual(report["missed_failing_cases"], [])
        self.assertEqual(report["outcome"], "passed")

    def test_excluded_case_behind_an_unobserved_prerequisite_expands(self) -> None:
        # case_smoke is always included, but nobody observed which screens it uses,
        # so whether the change reaches case_settings through it is unknown.
        request = self._rich_graph_request()
        request["cases"][4]["prerequisites"] = ["case_smoke"]
        self._assert_full_with_gap(request, "unmapped_case", "case_smoke")

    def test_one_module_can_select_several_cases(self) -> None:
        request = self._rich_graph_request()
        request["changed_files"] = ["ui/button.ts"]
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "narrow")
        self.assertEqual(report["excluded"], ["case_search"])

    def test_change_reaching_a_shared_module_through_imports_expands(self) -> None:
        request = self._rich_graph_request()
        request["shared_modules"] = ["core/theme.ts"]
        request["component_imports"]["core/palette.ts"] = []
        request["component_imports"]["core/theme.ts"] = ["core/palette.ts"]
        request["component_imports"]["auth/login_form.ts"].append("core/theme.ts")
        request["changed_files"] = ["core/palette.ts"]
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "full")
        self.assertEqual(report["shared_modules_affected"], ["core/theme.ts"])
        self.assertEqual(report["uncertainty"], "medium")

    def test_missing_graph_never_narrows(self) -> None:
        for cases in (["login", "search"], [{"case_id": "login"}, {"case_id": "search"}]):
            report = feature_selection.evaluate(
                {"schema": 1, "changed": ["login"], "cases": cases, "component_imports": None}
            )
            self.assertEqual(report["scope"], "full")
            self.assertIn("missing_graph", report["reasons"])
            self.assertEqual(report["uncertainty"], "high")

    def test_change_is_followed_through_several_import_hops(self) -> None:
        request = self._rich_graph_request()
        request["component_imports"]["base/a.ts"] = []
        request["component_imports"]["base/b.ts"] = ["base/a.ts"]
        request["component_imports"]["base/c.ts"] = ["base/b.ts"]
        request["component_imports"]["search/search_bar.ts"].append("base/c.ts")
        request["changed_files"] = ["base/a.ts"]
        request["screen_cases"]["login_screen"] += ["case_setup", "case_seed"]
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "narrow")
        self.assertEqual(report["included"], ["case_search", "case_smoke"])

    def test_miss_alone_forces_full_scope(self) -> None:
        # The graph is complete, so only the retained failure can expand the selection.
        request = self._rich_graph_request()
        request["changed_files"] = ["search/search_bar.ts"]
        request["retained_full_results"]["case_login"] = "failed"
        request["screen_cases"]["login_screen"] += ["case_setup", "case_seed"]
        report = feature_selection.evaluate(request)
        self.assertEqual(report["reasons"], ["selection_miss_detected"])
        self.assertEqual(report["scope"], "full")
        self.assertTrue(report["require_full"])
        self.assertTrue(report["audit"]["require_full"])
        self.assertEqual(report["missed_failing_cases"], ["case_login"])

    def test_periodic_index_alone_forces_full_scope(self) -> None:
        request = self._rich_graph_request()
        del request["retained_full_results"]
        request["audit_index"] = 9
        self.assertEqual(feature_selection.evaluate(request)["scope"], "narrow")
        request["audit_index"] = 10
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "full")
        self.assertEqual(report["reasons"], ["periodic_shadow_audit"])

    def test_credential_words_in_project_names_are_allowed(self) -> None:
        request = json.loads(
            json.dumps(self._rich_graph_request())
            .replace("settings/profile.ts", "auth/password_field.ts")
            .replace("settings_screen", "reset_password_screen")
            .replace("case_settings", "case_reset_token")
        )
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "narrow")
        self.assertIn("case_reset_token", report["excluded"])
        request["component_imports"]["ghp_" + "A" * 20] = []
        with self.assertRaises(ValueError):
            feature_selection.evaluate(request)

    def test_mapping_gaps_do_not_depend_on_change_order(self) -> None:
        request = self._rich_graph_request()
        request["changed_files"] = ["zeta.ts", "alpha.ts"]
        forward = feature_selection.evaluate(request)
        request["changed_files"] = ["alpha.ts", "zeta.ts"]
        self.assertEqual(forward, feature_selection.evaluate(request))

    def test_large_shared_graph_is_walked_once(self) -> None:
        count = 6000
        modules = [f"m{index}" for index in range(count)]
        imports = {name: modules[index + 1:index + 2] for index, name in enumerate(modules)}
        request = {
            "schema": 1,
            "graph_revision": "r",
            "expected_revision": "r",
            "changed_files": modules,
            "component_imports": imports,
            "screen_components": {"home": [modules[0]]},
            "screen_cases": {"home": ["case_home"]},
            "cases": ["case_home"],
        }
        walked = 0
        original = feature_selection._closure

        def counting(starts, edges):
            nonlocal walked
            result = original(starts, edges)
            walked += len(result)
            return result

        with mock.patch.object(feature_selection, "_closure", counting):
            report = feature_selection.evaluate(request)
        self.assertEqual(report["included"], ["case_home"])
        self.assertLessEqual(walked, 4 * count)

    def test_unverifiable_graph_revision_expands(self) -> None:
        for missing in (("expected_revision",), ("graph_revision",), ("graph_revision", "expected_revision")):
            with self.subTest(missing=missing):
                request = self._rich_graph_request()
                for key in missing:
                    del request[key]
                report = feature_selection.evaluate(request)
                self.assertEqual(report["scope"], "full")
                self.assertIn("unverified_graph_revision", report["reasons"])
                self.assertEqual(report["uncertainty"], "high")

    def test_incomplete_retained_results_cannot_prove_a_clean_audit(self) -> None:
        for retained in ({}, {"case_login": "passed"}):
            with self.subTest(retained=retained):
                request = self._rich_graph_request()
                request["retained_full_results"] = retained
                report = feature_selection.evaluate(request)
                self.assertEqual(report["outcome"], "inconclusive")
                self.assertEqual(report["scope"], "full")
                self.assertIn("incomplete_retained_results", report["reasons"])
                self.assertIn("case_search", report["retained_results_missing"])

    def test_partial_retained_results_can_still_prove_a_miss(self) -> None:
        request = self._rich_graph_request()
        request["retained_full_results"] = {"case_search": "failed"}
        report = feature_selection.evaluate(request)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "selection_miss_detected")
        self.assertEqual(report["missed_failing_cases"], ["case_search"])

    def test_report_names_what_the_change_reaches(self) -> None:
        report = feature_selection.evaluate(self._rich_graph_request())
        self.assertEqual(
            report["affected_components"], ["auth/login_form.ts", "auth/login_service.ts"]
        )
        self.assertEqual(report["affected_screens"], ["login_screen"])
        self.assertEqual(report["reason"], "reachable_selection")
        self.assertEqual(report["audit_baseline"], "narrow")
        self.assertEqual(len(report["rationale"]), 1)

    def test_ambiguous_requests_are_rejected(self) -> None:
        duplicate_case = self._rich_graph_request()
        duplicate_case["cases"].append({"case_id": "case_login"})
        unknown_need = self._rich_graph_request()
        unknown_need["cases"][3]["prerequisites"] = ["case_absent"]
        two_change_lists = self._rich_graph_request()
        two_change_lists["changed"] = ["search/search_bar.ts"]
        two_places = {"schema": 1, "cases": ["a"], "given": {"cases": ["a"], "changed": ["a"]}}
        for name, request in (
            ("duplicate case", duplicate_case),
            ("unknown prerequisite", unknown_need),
            ("two change lists", two_change_lists),
            ("top level and given", two_places),
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                feature_selection.evaluate(request)

    def test_policy_expansion_is_not_reported_as_a_selection_miss(self) -> None:
        # Shared modules, empty diffs and suite_impact's always-full paths never
        # rely on the narrow mapping, so an outside failure is not a mapping miss.
        for changed in (["app/bootstrap.ts"], [], ["scripts/deploy.py"], ["package.json"]):
            with self.subTest(changed=changed):
                request = self._rich_graph_request()
                request["changed_files"] = changed
                request["component_imports"]["scripts/deploy.py"] = []
                request["screen_components"]["login_screen"].append("scripts/deploy.py")
                request["retained_full_results"]["case_search"] = "failed"
                report = feature_selection.evaluate(request)
                self.assertEqual(report["scope"], "full")
                self.assertEqual(report["missed_failing_cases"], [])
                self.assertEqual(report["audit_baseline"], "full")
                self.assertEqual(report["outcome"], "passed")

    def test_periodic_audit_still_checks_the_narrow_selection(self) -> None:
        request = self._rich_graph_request()
        request["audit_index"] = 10
        request["retained_full_results"]["case_search"] = "failed"
        report = feature_selection.evaluate(request)
        self.assertEqual(report["scope"], "full")
        self.assertEqual(report["audit_baseline"], "narrow")
        self.assertEqual(report["missed_failing_cases"], ["case_search"])
        self.assertEqual(report["outcome"], "failed")

    def test_validation_rejects_unknown_keys_bad_schema_and_secrets(self) -> None:
        base = {
            "schema": 1,
            "changed": ["login"],
            "cases": ["login", "setup"],
        }
        with self.assertRaises(ValueError):
            feature_selection.evaluate({**base, "schema": True})
        with self.assertRaises(ValueError):
            feature_selection.evaluate({**base, "schema": 2})
        with self.assertRaises(ValueError):
            feature_selection.evaluate({**base, "extra": 1})
        with self.assertRaises(ValueError):
            feature_selection.evaluate({**base, "mode": "enforce"})
        with self.assertRaises(ValueError):
            feature_selection.evaluate({**base, "api_key": "abc"})
        with self.assertRaises(ValueError):
            feature_selection.evaluate({
                "schema": 1,
                "changed": ["ghp_" + "A" * 20],
                "cases": ["login"],
            })
        # Ordinary hyphenated words must be allowed.
        ok = feature_selection.evaluate({
            "schema": 1,
            "changed": ["task-1", "disk-full"],
            "cases": ["task-1", "disk-full"],
        })
        self.assertEqual(ok["schema"], 1)

    def test_io_security_rejects_symlinks_traversal_dangling_dir_oversized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_dir = root / "real"
            real_dir.mkdir()
            valid = real_dir / "req.json"
            valid.write_text(json.dumps({"schema": 1, "changed": ["a"], "cases": ["a"]}), encoding="utf-8")

            link_file = root / "link.json"
            os.symlink(valid, link_file)
            with self.assertRaises(ValueError):
                feature_selection.load_request(link_file)

            dangling = root / "dangling.json"
            os.symlink(root / "missing.json", dangling)
            with self.assertRaises(ValueError):
                feature_selection.load_request(dangling)

            link_dir = root / "dirlink"
            os.symlink(real_dir, link_dir)
            with self.assertRaises(ValueError):
                feature_selection.load_request(link_dir / "req.json")
            with self.assertRaises(ValueError):
                feature_selection.load_request(link_dir / ".." / "real" / "req.json")
            with self.assertRaises(ValueError):
                feature_selection.write_report_atomic(link_dir / ".." / "out.json", {"schema": 1})
            with self.assertRaises(ValueError):
                feature_selection.write_report_atomic(dangling, {"schema": 1})
            with self.assertRaises(ValueError):
                feature_selection.write_report_atomic(real_dir, {"schema": 1})
            with self.assertRaises(ValueError):
                feature_selection.load_request(real_dir)

            oversized = root / "big.json"
            oversized.write_bytes(b" " * (1024 * 1024 + 1))
            with self.assertRaises(ValueError):
                feature_selection.load_request(oversized)


if __name__ == "__main__":
    unittest.main()
