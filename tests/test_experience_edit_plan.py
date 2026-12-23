"""Unit tests for D01 edit classification (scripts.experience.edit_plan)."""

from __future__ import annotations

import copy
import json
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.experience.edit_plan import evaluate
from tests.fixtures.experience.checks import repeat

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_PATH = REPO_ROOT / "examples" / "development" / "edit-plan.json"


class EditPlanTests(unittest.TestCase):
    def test_worked_example_and_copy_only(self) -> None:
        fixture = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
        result = evaluate(fixture)
        self.assertEqual(result["mode"], "native_rebuild")
        self.assertIs(result["refresh_only"], False)
        self.assertEqual(result["outcome"], "passed")
        self.assertEqual(result["live_execution"], "not_performed")

        copy_only = evaluate({"schema": 1, "changed": ["copy.ts"]})
        self.assertEqual(copy_only["mode"], "refresh")
        self.assertIs(copy_only["refresh_only"], True)
        self.assertEqual(copy_only["install_mode"], "none")
        self.assertIs(copy_only["data_preserving_install"], False)
        self.assertIn("native_binary", copy_only["reused"])
        self.assertIn("metro_cache", copy_only["reused"])
        self.assertIn("installed_data", copy_only["reused"])
        self.assertEqual(copy_only["invalidation_reasons"], ["component_only"])

    def test_acceptance_scenarios_and_reset_separation(self) -> None:
        text_change = evaluate({
            "schema": 1,
            "changed": ["src/copy/welcome.ts"],
            "runtime": {
                "base_native_fingerprint": "fp-abc123",
                "candidate_native_fingerprint": "fp-abc123",
                "base_abi": "arm64-v8a",
                "candidate_abi": "arm64-v8a",
                "app_installed": True,
            },
        })
        self.assertEqual(text_change["mode"], "refresh")
        self.assertIs(text_change["refresh_only"], True)
        self.assertIn("native_binary", text_change["reused"])

        metro_config = evaluate({
            "schema": 1,
            "changed": ["metro.config.js"],
            "runtime": {
                "base_native_fingerprint": "fp-abc123",
                "candidate_native_fingerprint": "fp-abc123",
                "app_installed": True,
            },
        })
        self.assertEqual(metro_config["mode"], "restart")
        self.assertIs(metro_config["refresh_only"], False)
        self.assertEqual(metro_config["reused"], ["native_binary", "installed_data"])
        self.assertEqual(metro_config["invalidation_reasons"], ["module_init"])

        added_native = evaluate({
            "schema": 1,
            "changed": [{"path": "modules/native/camera/CameraModule.kt", "change_type": "added"}],
        })
        self.assertEqual(added_native["mode"], "native_rebuild")
        self.assertIs(added_native["refresh_only"], False)
        self.assertEqual(added_native["install_mode"], "data_preserving_install")
        self.assertIs(added_native["data_preserving_install"], True)
        self.assertEqual(added_native["reset_state"], "not_requested")
        self.assertIs(added_native["issues_reset"], False)
        self.assertEqual(added_native["reused"], ["installed_data"])
        self.assertIn("native_root", added_native["invalidation_reasons"])

        changed_abi = evaluate({
            "schema": 1,
            "changed": ["src/copy/label.ts"],
            "runtime": {
                "base_abi": "armeabi-v7a",
                "candidate_abi": "arm64-v8a",
                "data_reset_requested": True,
            },
        })
        self.assertEqual(changed_abi["mode"], "native_rebuild")
        self.assertIn("abi_changed", changed_abi["invalidation_reasons"])
        self.assertEqual(changed_abi["install_mode"], "data_preserving_install")
        self.assertEqual(changed_abi["reset_state"], "requires_operator_approval")
        self.assertIs(changed_abi["issues_reset"], False)

        not_installed = evaluate({
            "schema": 1,
            "changed": [],
            "runtime": {"app_installed": False},
        })
        self.assertEqual(not_installed["mode"], "reinstall")
        self.assertIn("app_not_installed", not_installed["invalidation_reasons"])
        self.assertEqual(not_installed["install_mode"], "data_preserving_install")

        prebuilt = evaluate({"schema": 1, "changed": ["dist/app-debug.apk"]})
        self.assertEqual(prebuilt["mode"], "reinstall")
        self.assertIn("prebuilt_artifact", prebuilt["invalidation_reasons"])

        no_op = evaluate({"schema": 1, "changed": []})
        self.assertEqual(no_op["mode"], "no_op")
        self.assertIs(no_op["refresh_only"], False)
        self.assertEqual(no_op["invalidation_reasons"], [])

        fp_mismatch = evaluate({
            "schema": 1,
            "changed": ["copy.ts"],
            "runtime": {
                "base_native_fingerprint": "fp-1",
                "candidate_native_fingerprint": "fp-2",
            },
        })
        self.assertEqual(fp_mismatch["mode"], "native_rebuild")
        self.assertIn("native_fingerprint_changed", fp_mismatch["invalidation_reasons"])

    def test_failure_cases_and_no_host_or_network_calls(self) -> None:
        with (
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")),
            mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
        ):
            forward = evaluate({
                "schema": 1,
                "changed": ["src/copy/label.ts", "android/app/build.gradle"],
            })
            reversed_order = evaluate({
                "schema": 1,
                "changed": ["android/app/build.gradle", "src/copy/label.ts"],
            })
            self.assertEqual(forward["mode"], "native_rebuild")
            self.assertIs(forward["refresh_only"], False)
            self.assertEqual(forward, reversed_order)

            unknown = evaluate({"schema": 1, "changed": ["assets/shader.bin"]})
            self.assertEqual(unknown["mode"], "native_rebuild")
            self.assertEqual(unknown["path_decisions"][0]["category"], "unknown_native_impact")
            self.assertIn("unknown_native_impact", unknown["invalidation_reasons"])

            renamed_from_native = evaluate({
                "schema": 1,
                "changed": [{
                    "path": "src/components/Bridge.ts",
                    "change_type": "renamed",
                    "old_path": "android/src/Bridge.kt",
                }],
            })
            self.assertEqual(renamed_from_native["mode"], "native_rebuild")
            self.assertEqual(renamed_from_native["path_decisions"][0]["category"], "native_code_or_build")

            deleted_native = evaluate({
                "schema": 1,
                "changed": [{"path": "ios/App/Info.plist", "change_type": "deleted"}],
            })
            self.assertEqual(deleted_native["mode"], "native_rebuild")

            deleted_component = evaluate({
                "schema": 1,
                "changed": [{"path": "src/components/Banner.tsx", "change_type": "deleted"}],
            })
            self.assertEqual(deleted_component["mode"], "restart")
            self.assertIn("component_deleted", deleted_component["invalidation_reasons"])

    def test_project_independence_custom_layout(self) -> None:
        custom_layout = {
            "component_roots": ["packages/ui/"],
            "component_extensions": [".tsx"],
            "init_paths": ["custom.config."],
            "fixture_roots": ["sample-data/"],
            "native_roots": ["mobile-native/"],
            "native_files": ["NativeSpec.toml"],
            "reinstall_extensions": [".bundlepkg"],
        }
        ui_edit = evaluate({
            "schema": 1,
            "changed": ["packages/ui/Button.tsx"],
            "layout": custom_layout,
        })
        self.assertEqual(ui_edit["mode"], "refresh")

        cfg_edit = evaluate({
            "schema": 1,
            "changed": ["custom.config.ts"],
            "layout": custom_layout,
        })
        self.assertEqual(cfg_edit["mode"], "restart")

        native_edit = evaluate({
            "schema": 1,
            "changed": ["mobile-native/core.rs"],
            "layout": custom_layout,
        })
        self.assertEqual(native_edit["mode"], "native_rebuild")

        spec_edit = evaluate({
            "schema": 1,
            "changed": ["crates/NativeSpec.toml"],
            "layout": custom_layout,
        })
        self.assertEqual(spec_edit["mode"], "native_rebuild")

        pkg_edit = evaluate({
            "schema": 1,
            "changed": ["out/app.bundlepkg"],
            "layout": custom_layout,
        })
        self.assertEqual(pkg_edit["mode"], "reinstall")

        fallback = evaluate({
            "schema": 1,
            "changed": ["src/copy/hello.ts"],
            "layout": custom_layout,
        })
        self.assertEqual(fallback["mode"], "native_rebuild")
        self.assertEqual(fallback["path_decisions"][0]["category"], "unknown_native_impact")

    def test_validation_rejects_malformed_inputs(self) -> None:
        invalid_cases = [
            {"schema": True, "changed": []},
            {"schema": 2, "changed": []},
            {"schema": 1, "changed": [], "extra": 1},
            {"schema": 1, "changed": ["../escape.ts"]},
            {"schema": 1, "changed": ["/abs/path.ts"]},
            {"schema": 1, "changed": ["token:secret/path.ts"]},
            {"schema": 1, "changed": [{"path": "a.ts", "change_type": "renamed"}]},
            {"schema": 1, "changed": [{"path": "a.ts", "change_type": "modified", "old_path": "b.ts"}]},
            {"schema": 1, "changed": [], "native_change": 1},
            {"schema": 1, "changed": [], "runtime": {"app_installed": "yes"}},
            {"schema": 1, "changed": [], "runtime": {"base_native_fingerprint": "token:secret"}},
            {"schema": 1, "changed": [], "runtime": {"unknown_key": True}},
            {"schema": 1, "changed": [], "layout": {"unknown_key": []}},
            {"schema": 1, "changed": [], "layout": {"component_roots": ["../bad/"]}},
        ]
        for payload in invalid_cases:
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    evaluate(payload)

    def test_offline_determinism_and_immutability(self) -> None:
        request = {
            "schema": 1,
            "changed": [
                "src/components/Card.tsx",
                {"path": "fixtures/sample.json", "change_type": "added"},
            ],
            "runtime": {
                "base_native_fingerprint": "fp-same",
                "candidate_native_fingerprint": "fp-same",
                "app_installed": True,
            },
        }
        snapshot = copy.deepcopy(request)
        with tempfile.TemporaryDirectory() as dir_a, tempfile.TemporaryDirectory() as dir_b:
            path_a = Path(dir_a) / "input.json"
            path_b = Path(dir_b) / "input.json"
            raw = json.dumps(request, sort_keys=True)
            path_a.write_text(raw, encoding="utf-8")
            path_b.write_text(raw, encoding="utf-8")

            first = evaluate(json.loads(path_a.read_text(encoding="utf-8")))
            second = evaluate(json.loads(path_b.read_text(encoding="utf-8")))

            self.assertEqual(path_a.read_text(encoding="utf-8"), raw)
            self.assertEqual(path_b.read_text(encoding="utf-8"), raw)
            self.assertEqual(
                json.dumps(first, sort_keys=True),
                json.dumps(second, sort_keys=True),
            )
        self.assertEqual(request, snapshot)

    def test_cli_is_deterministic_offline_and_preserves_input_bytes(self) -> None:
        fixture = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
        repeat(self, "edit-plan", fixture, evaluate, 0)

    def test_case_insensitive_native_and_init_paths(self) -> None:
        native = evaluate({"schema": 1, "changed": ["app.config.TS"]})
        self.assertEqual(native["mode"], "native_rebuild")
        self.assertIn("native_file", native["invalidation_reasons"])

        metro = evaluate({"schema": 1, "changed": ["METRO.CONFIG.JS"]})
        self.assertEqual(metro["mode"], "restart")
        self.assertIn("module_init", metro["invalidation_reasons"])

    def test_custom_component_roots_strict_containment_and_boundary(self) -> None:
        root_file = evaluate({
            "schema": 1,
            "changed": ["bootstrap.tsx"],
            "layout": {
                "component_roots": ["packages/ui/"],
                "component_extensions": [".tsx"],
            },
        })
        self.assertEqual(root_file["mode"], "native_rebuild")
        self.assertEqual(root_file["path_decisions"][0]["category"], "unknown_native_impact")

        sibling = evaluate({
            "schema": 1,
            "changed": ["src/ui-native/bridge.ts"],
            "layout": {
                "component_roots": ["src/ui"],
                "component_extensions": [".ts"],
            },
        })
        self.assertEqual(sibling["mode"], "native_rebuild")
        self.assertEqual(sibling["path_decisions"][0]["category"], "unknown_native_impact")

    def test_deduplicates_identical_changed_entries(self) -> None:
        result = evaluate({"schema": 1, "changed": ["copy.ts", "copy.ts"]})
        self.assertEqual(result["mode"], "refresh")
        self.assertEqual(len(result["path_decisions"]), 1)


if __name__ == "__main__":
    unittest.main()
