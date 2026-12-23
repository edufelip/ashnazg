"""Offline unit tests for D01 edit classification (scripts/experience/edit_plan.py)."""

from __future__ import annotations

import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.experience import __main__ as cli_main
from scripts.experience import edit_plan
from scripts.suite_io import MIB

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_FIXTURE = REPO_ROOT / "examples" / "development" / "edit-plan.json"


def _base_request(
    changes: list,
    *,
    base_fp: str = "fp-1",
    candidate_fp: str = "fp-1",
    unknown_impact: bool = False,
    abi_changed: bool = False,
    installed: bool = True,
    runtime_fingerprint: str | None = "fp-1",
    current_abi: str | None = "arm64-v8a",
    target_abi: str | None = "arm64-v8a",
    data_schema_changed: bool = False,
    layout: dict | None = None,
) -> dict:
    app_state: dict = {
        "installed": installed,
        "data_schema_changed": data_schema_changed,
    }
    if runtime_fingerprint is not None:
        app_state["runtime_fingerprint"] = runtime_fingerprint
    if current_abi is not None:
        app_state["current_abi"] = current_abi
    if target_abi is not None:
        app_state["target_abi"] = target_abi

    request: dict = {
        "schema": 1,
        "changes": changes,
        "native_fingerprint": {
            "base": base_fp,
            "candidate": candidate_fp,
            "unknown_impact": unknown_impact,
            "abi_changed": abi_changed,
        },
        "app_state": app_state,
    }
    if layout is not None:
        request["layout"] = layout
    return request


class EditPlanTest(unittest.TestCase):
    def test_worked_example_copy_only_allows_refresh(self) -> None:
        result = edit_plan.evaluate(_base_request(["copy.ts"]))

        self.assertEqual(result["schema"], 1)
        self.assertEqual(result["live_execution"], "not_performed")
        self.assertEqual(result["host_commands_executed"], 0)
        self.assertEqual(result["outcome"], "passed")
        self.assertEqual(result["mode"], "refresh")
        self.assertIs(result["refresh_only"], True)
        self.assertIs(result["avoids_gradle"], True)
        self.assertEqual(
            result["reused"],
            ["app_data", "gradle_cache", "installed_apk", "native_binary"],
        )
        self.assertEqual(result["invalidation_reasons"], [])
        self.assertIs(result["install_policy"]["data_preserving_install"], False)
        self.assertIs(result["install_policy"]["reset_recommended"], False)
        self.assertIs(result["install_policy"]["reset_issued"], False)
        self.assertEqual(result["install_policy"]["reset_reasons"], [])
        self.assertEqual(
            result["counts_by_action"],
            {"refresh": 1, "restart": 0, "reinstall": 0, "native_rebuild": 0},
        )

    def test_worked_example_combined_js_first_escalates_to_native_rebuild(self) -> None:
        result = edit_plan.evaluate(
            _base_request(["copy.ts", "android/app/build.gradle"])
        )

        self.assertEqual(result["mode"], "native_rebuild")
        self.assertIs(result["refresh_only"], False)
        self.assertIs(result["avoids_gradle"], False)
        self.assertIs(result["install_policy"]["data_preserving_install"], True)
        self.assertIs(result["install_policy"]["reset_recommended"], False)
        self.assertIs(result["install_policy"]["reset_issued"], False)
        self.assertEqual(result["reused"], ["app_data"])
        self.assertIn("native_manifest_or_build", result["invalidation_reasons"])
        self.assertEqual(
            result["counts_by_action"],
            {"refresh": 1, "restart": 0, "reinstall": 0, "native_rebuild": 1},
        )

    def test_fixture_commits_preview_categories(self) -> None:
        # Text change -> refresh
        text_res = edit_plan.evaluate(_base_request(["src/copy/welcome.ts"]))
        self.assertEqual(text_res["mode"], "refresh")
        self.assertIs(text_res["refresh_only"], True)
        self.assertEqual(
            text_res["reused"],
            ["app_data", "gradle_cache", "installed_apk", "native_binary"],
        )
        self.assertEqual(text_res["invalidation_reasons"], [])

        # Metro config -> restart
        metro_res = edit_plan.evaluate(_base_request(["metro.config.js"]))
        self.assertEqual(metro_res["mode"], "restart")
        self.assertIs(metro_res["refresh_only"], False)
        self.assertIs(metro_res["avoids_gradle"], True)
        self.assertIn("metro_config", metro_res["invalidation_reasons"])
        self.assertEqual(
            metro_res["reused"],
            ["app_data", "gradle_cache", "installed_apk", "native_binary"],
        )
        self.assertIs(metro_res["install_policy"]["reset_issued"], False)

        # Added native module -> native_rebuild
        native_res = edit_plan.evaluate(
            _base_request(
                [
                    {
                        "path": "android/app/src/main/java/com/example/NewModule.kt",
                        "change_type": "added",
                    }
                ]
            )
        )
        self.assertEqual(native_res["mode"], "native_rebuild")
        self.assertIn("native_source", native_res["invalidation_reasons"])
        self.assertEqual(native_res["reused"], ["app_data"])
        self.assertIs(native_res["install_policy"]["data_preserving_install"], True)
        self.assertIs(native_res["install_policy"]["reset_issued"], False)

        # Changed ABI -> native_rebuild + reset recommended, never issued
        abi_res = edit_plan.evaluate(
            _base_request(
                ["src/copy/welcome.ts"],
                current_abi="arm64-v8a",
                target_abi="x86_64",
            )
        )
        self.assertEqual(abi_res["mode"], "native_rebuild")
        self.assertIn("abi_changed", abi_res["invalidation_reasons"])
        self.assertEqual(abi_res["reused"], [])
        self.assertIs(abi_res["install_policy"]["data_preserving_install"], False)
        self.assertIs(abi_res["install_policy"]["reset_recommended"], True)
        self.assertIs(abi_res["install_policy"]["reset_issued"], False)
        self.assertIn("abi_changed", abi_res["install_policy"]["reset_reasons"])

        # Fixture data -> restart + reset recommended, never issued
        fixture_res = edit_plan.evaluate(_base_request(["fixtures/users.json"]))
        self.assertEqual(fixture_res["mode"], "restart")
        self.assertIn("fixture_data", fixture_res["invalidation_reasons"])
        self.assertEqual(
            fixture_res["reused"],
            ["gradle_cache", "installed_apk", "native_binary"],
        )
        self.assertIs(fixture_res["install_policy"]["reset_recommended"], True)
        self.assertIs(fixture_res["install_policy"]["reset_issued"], False)
        self.assertIn(
            "fixture_data_changed", fixture_res["install_policy"]["reset_reasons"]
        )

    def test_reinstall_path_for_assets_and_app_state(self) -> None:
        asset_res = edit_plan.evaluate(_base_request(["assets/logo.png"]))
        self.assertEqual(asset_res["mode"], "reinstall")
        self.assertIs(asset_res["refresh_only"], False)
        self.assertIs(asset_res["avoids_gradle"], True)
        self.assertEqual(
            asset_res["reused"], ["app_data", "gradle_cache", "native_binary"]
        )
        self.assertIs(asset_res["install_policy"]["data_preserving_install"], True)
        self.assertIs(asset_res["install_policy"]["reset_issued"], False)

        not_installed_res = edit_plan.evaluate(
            _base_request(["src/copy/welcome.ts"], installed=False)
        )
        self.assertEqual(not_installed_res["mode"], "reinstall")
        self.assertIn("app_not_installed", not_installed_res["invalidation_reasons"])
        self.assertIs(
            not_installed_res["install_policy"]["data_preserving_install"], False
        )
        self.assertIs(not_installed_res["install_policy"]["reset_issued"], False)

        mismatch_res = edit_plan.evaluate(
            _base_request(
                ["src/copy/welcome.ts"],
                base_fp="fp-1",
                candidate_fp="fp-1",
                runtime_fingerprint="fp-old",
            )
        )
        self.assertEqual(mismatch_res["mode"], "reinstall")
        self.assertIn(
            "runtime_fingerprint_mismatch", mismatch_res["invalidation_reasons"]
        )

    def test_deletions_and_both_sides_of_renames(self) -> None:
        rename_from_native = edit_plan.evaluate(
            _base_request(
                [
                    {
                        "path": "src/copy/readme.ts",
                        "old_path": "android/app/src/main/NativeBridge.kt",
                        "change_type": "renamed",
                    }
                ]
            )
        )
        self.assertEqual(rename_from_native["mode"], "native_rebuild")
        self.assertEqual(
            rename_from_native["evaluated_paths"],
            ["android/app/src/main/NativeBridge.kt", "src/copy/readme.ts"],
        )

        rename_to_native = edit_plan.evaluate(
            _base_request(
                [
                    {
                        "path": "ios/App/Bridge.swift",
                        "old_path": "src/copy/notes.ts",
                        "change_type": "renamed",
                    }
                ]
            )
        )
        self.assertEqual(rename_to_native["mode"], "native_rebuild")
        self.assertEqual(
            rename_to_native["evaluated_paths"],
            ["ios/App/Bridge.swift", "src/copy/notes.ts"],
        )

        delete_native = edit_plan.evaluate(
            _base_request(
                [
                    {
                        "path": "android/app/src/main/AndroidManifest.xml",
                        "change_type": "deleted",
                    }
                ]
            )
        )
        self.assertEqual(delete_native["mode"], "native_rebuild")
        self.assertIs(delete_native["avoids_gradle"], False)

    def test_unknown_native_impact_and_unknown_extension_rebuild(self) -> None:
        unknown_flag = edit_plan.evaluate(
            _base_request(["src/copy/welcome.ts"], unknown_impact=True)
        )
        self.assertEqual(unknown_flag["mode"], "native_rebuild")
        self.assertIn("unknown_native_impact", unknown_flag["invalidation_reasons"])

        unknown_file = edit_plan.evaluate(_base_request(["scripts/custom.bin"]))
        self.assertEqual(unknown_file["mode"], "native_rebuild")
        self.assertEqual(
            unknown_file["path_decisions"][0]["category"], "unknown_native_impact"
        )

    def test_reset_never_issued_even_with_data_schema_changed(self) -> None:
        res = edit_plan.evaluate(
            _base_request(
                ["src/copy/welcome.ts"],
                base_fp="fp-1",
                candidate_fp="fp-2",
                data_schema_changed=True,
            )
        )
        self.assertEqual(res["mode"], "native_rebuild")
        self.assertIn("native_fingerprint_changed", res["invalidation_reasons"])
        self.assertIs(res["install_policy"]["reset_recommended"], True)
        self.assertIs(res["install_policy"]["reset_issued"], False)
        self.assertIs(res["install_policy"]["data_preserving_install"], False)
        self.assertIn("data_schema_changed", res["install_policy"]["reset_reasons"])
        self.assertEqual(res["reused"], [])

    def test_project_independence_custom_layout(self) -> None:
        custom_layout = {
            "component_roots": ["packages/ui/labels/"],
            "entry_points": ["packages/boot/entry.js"],
            "native_roots": ["platform-droid/"],
            "native_manifests": ["platform.manifest"],
        }
        # Custom component root permits refresh
        ok = edit_plan.evaluate(
            _base_request(
                ["packages/ui/labels/greeting.txt"], layout=custom_layout
            )
        )
        self.assertEqual(ok["mode"], "refresh")
        self.assertIs(ok["refresh_only"], True)

        # Custom entry point -> restart
        entry = edit_plan.evaluate(
            _base_request(["packages/boot/entry.js"], layout=custom_layout)
        )
        self.assertEqual(entry["mode"], "restart")

        # Custom native root -> native_rebuild
        native = edit_plan.evaluate(
            _base_request(["platform-droid/mod/helper.txt"], layout=custom_layout)
        )
        self.assertEqual(native["mode"], "native_rebuild")

        # Default src/ path is NOT silently treated as component_edit under custom layout
        unrecognized = edit_plan.evaluate(
            _base_request(["src/copy/welcome.ts"], layout=custom_layout)
        )
        self.assertEqual(unrecognized["mode"], "native_rebuild")
        self.assertEqual(
            unrecognized["path_decisions"][0]["category"], "unknown_native_impact"
        )

    def test_offline_determinism_and_no_side_effects(self) -> None:
        req = _base_request(
            [
                "src/copy/welcome.ts",
                {"path": "metro.config.js", "change_type": "modified"},
                {
                    "path": "android/app/build.gradle",
                    "change_type": "modified",
                },
            ]
        )
        outputs = []
        with (
            mock.patch(
                "socket.socket", side_effect=AssertionError("network disallowed")
            ),
            mock.patch(
                "subprocess.run", side_effect=AssertionError("subprocess disallowed")
            ),
            mock.patch(
                "subprocess.Popen", side_effect=AssertionError("subprocess disallowed")
            ),
        ):
            for _ in range(2):
                with tempfile.TemporaryDirectory() as tmp:
                    tmp_path = Path(tmp)
                    req_path = tmp_path / "request.json"
                    out_path = tmp_path / "plan.json"
                    raw = (json.dumps(req, indent=2) + "\n").encode("utf-8")
                    req_path.write_bytes(raw)
                    loaded = edit_plan.load_plan_request(req_path)
                    decision = edit_plan.evaluate(loaded)
                    edit_plan.write_plan(out_path, decision)
                    self.assertEqual(req_path.read_bytes(), raw)
                    outputs.append(out_path.read_bytes())

        self.assertEqual(outputs[0], outputs[1])

    def test_input_dict_not_mutated(self) -> None:
        req = _base_request(
            [
                {
                    "path": "src/copy/a.ts",
                    "old_path": "src/copy/b.ts",
                    "change_type": "renamed",
                },
                "android/app/build.gradle",
            ]
        )
        snapshot = copy.deepcopy(req)
        edit_plan.evaluate(req)
        self.assertEqual(req, snapshot)

    def test_strict_validation_rejects_bad_inputs(self) -> None:
        # Unknown top-level key
        bad_key = _base_request(["copy.ts"])
        bad_key["extra"] = True
        with self.assertRaises(ValueError):
            edit_plan.evaluate(bad_key)

        # Non-int schema (bool)
        bad_schema = _base_request(["copy.ts"])
        bad_schema["schema"] = True
        with self.assertRaises(ValueError):
            edit_plan.evaluate(bad_schema)

        # Empty changes
        with self.assertRaises(ValueError):
            edit_plan.evaluate(_base_request([]))

        # Unsafe paths
        for bad_path in ("../secret.ts", "/etc/passwd", "a\\b.ts"):
            with self.assertRaises(ValueError):
                edit_plan.evaluate(_base_request([bad_path]))

        # Credential-like literal
        with self.assertRaisesRegex(ValueError, "credential-like"):
            edit_plan.evaluate(_base_request(["src/copy/token:abc123456.ts"]))

        # Rename missing old_path
        with self.assertRaises(ValueError):
            edit_plan.evaluate(
                _base_request([{"path": "copy.ts", "change_type": "renamed"}])
            )

        # Non-rename with old_path
        with self.assertRaises(ValueError):
            edit_plan.evaluate(
                _base_request(
                    [
                        {
                            "path": "copy.ts",
                            "old_path": "old.ts",
                            "change_type": "modified",
                        }
                    ]
                )
            )

        # Non-finite float inside request (via unknown/custom check or layout)
        bad_float = _base_request(["copy.ts"])
        bad_float["native_fingerprint"]["unknown_impact"] = float("nan")
        with self.assertRaises(ValueError):
            edit_plan.evaluate(bad_float)

        # Symlink rejection and size bound in load_plan_request
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target = tmp_path / "target.json"
            target.write_text(json.dumps(_base_request(["copy.ts"])), encoding="utf-8")
            link = tmp_path / "link.json"
            link.symlink_to(target)
            with self.assertRaises(ValueError):
                edit_plan.load_plan_request(link)

            oversized = tmp_path / "big.json"
            oversized.write_bytes(b" " * (MIB + 1))
            with self.assertRaises(ValueError):
                edit_plan.load_plan_request(oversized)

    def test_example_fixture_evaluates_cleanly(self) -> None:
        loaded = edit_plan.load_plan_request(EXAMPLE_FIXTURE)
        result = edit_plan.evaluate(loaded)
        self.assertEqual(result["mode"], "native_rebuild")
        self.assertIs(result["refresh_only"], False)
        self.assertIs(result["avoids_gradle"], False)
        self.assertIs(result["install_policy"]["reset_issued"], False)
        self.assertIn("native_fingerprint_changed", result["invalidation_reasons"])
        self.assertIn("native_manifest_or_build", result["invalidation_reasons"])

    def test_case_insensitive_matching_preserves_original_casing(self) -> None:
        cases = [
            ("METRO.CONFIG.JS", "restart", "metro_config"),
            ("INDEX.JS", "restart", "entry_point"),
            ("app.JS", "restart", "entry_point"),
            ("Fixtures/users.ts", "restart", "fixture_data"),
            ("Assets/icon.ts", "reinstall", "asset_update"),
        ]
        for path, expected_action, expected_category in cases:
            with self.subTest(path=path):
                result = edit_plan.evaluate(_base_request([path]))
                self.assertEqual(result["mode"], expected_action)
                self.assertNotEqual(result["mode"], "refresh")
                self.assertEqual(result["path_decisions"][0]["path"], path)
                self.assertEqual(result["path_decisions"][0]["action"], expected_action)
                self.assertEqual(result["path_decisions"][0]["category"], expected_category)

    def test_cli_edit_plan_exit_codes(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli_main.main(["edit-plan", str(EXAMPLE_FIXTURE)])
        self.assertEqual(code, 0)
        self.assertEqual(stderr.getvalue(), "")
        parsed = json.loads(stdout.getvalue())
        self.assertEqual(parsed["mode"], "native_rebuild")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            invalid_json = tmp_path / "invalid.json"
            invalid_json.write_text("{not valid json", encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli_main.main(["edit-plan", str(invalid_json)])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(stderr.getvalue())["status"], "failed")

            invalid_schema = tmp_path / "bad_schema.json"
            bad_req = _base_request(["copy.ts"])
            bad_req["schema"] = 99
            invalid_schema.write_text(json.dumps(bad_req), encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli_main.main(["edit-plan", str(invalid_schema)])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(stderr.getvalue())["status"], "failed")

            link = tmp_path / "link.json"
            link.symlink_to(EXAMPLE_FIXTURE)
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli_main.main(["edit-plan", str(link)])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(stderr.getvalue())["status"], "failed")


if __name__ == "__main__":
    unittest.main()
