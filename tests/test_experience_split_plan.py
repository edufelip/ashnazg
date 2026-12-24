"""Tests for per-device split install planning (A03)."""

from __future__ import annotations

import copy
import json
import os
import socket
import stat
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from scripts.experience import split_plan


FIXTURE_PATH = Path(__file__).resolve().parent.parent / "examples" / "adoption" / "split-plan.json"


class SplitPlanTests(unittest.TestCase):
    def test_worked_example_compact_given_form(self) -> None:
        request = {
            "schema": 1,
            "given": {
                "mib": {"base": 40, "x86_64": 12, "arm64": 14, "pt": 2},
                "abi": "x86_64",
                "locale": "pt",
                "required_modules": ["base"],
            },
        }
        snapshot = copy.deepcopy(request)
        report = split_plan.evaluate(request)

        self.assertEqual(request, snapshot, "evaluate must not mutate input request")
        self.assertEqual(report["schema"], 1)
        self.assertEqual(report["outcome"], "passed")
        self.assertTrue(report["executable_plan"])
        self.assertEqual(report["selected"], ["base", "x86_64", "pt"])
        self.assertEqual(report["total_mib"], 54)
        self.assertEqual(report["totals"]["total_mib"], 54)
        self.assertEqual(report["totals"]["artifact_count"], 3)
        self.assertEqual(report["missing_modules"], [])
        self.assertEqual(report["missing_components"], [])
        self.assertEqual(report["live_execution"], "not_performed")

    def test_worked_example_top_level_compact_form(self) -> None:
        request = {
            "schema": 1,
            "mib": {"base": 40, "x86_64": 12, "arm64": 14, "pt": 2},
            "abi": "x86_64",
            "locale": "pt",
            "required_modules": ["base"],
        }
        report = split_plan.evaluate(request)
        self.assertEqual(report["outcome"], "passed")
        self.assertTrue(report["executable_plan"])
        self.assertEqual(report["selected"], ["base", "x86_64", "pt"])
        self.assertEqual(report["total_mib"], 54)

    def test_fixture_split_archive_matches_bundletool_and_separates_byte_sizes(self) -> None:
        request = split_plan.load_request(FIXTURE_PATH)
        snapshot = copy.deepcopy(request)
        report = split_plan.evaluate(request)

        self.assertEqual(request, snapshot)
        self.assertEqual(report["outcome"], "passed")
        self.assertTrue(report["executable_plan"])
        self.assertEqual(report["mode"], "split")
        self.assertEqual(report["live_execution"], "not_performed")
        self.assertEqual(
            report["selected"],
            ["base-master", "base-x86_64", "base-pt", "base-xxhdpi"],
        )
        # Distinct compressed vs installed sizes:
        # compressed: 41943040 + 12582912 + 2097152 + 4194304 = 60817408 (58 MiB)
        # installed:  62914560 + 25165824 + 3145728 + 7340032 = 98566144 (94 MiB)
        self.assertEqual(report["totals"]["compressed_bytes"], 60_817_408)
        self.assertEqual(report["totals"]["installed_bytes"], 98_566_144)
        self.assertNotEqual(
            report["totals"]["compressed_bytes"],
            report["totals"]["installed_bytes"],
        )
        self.assertEqual(report["totals"]["total_mib"], 58)
        self.assertEqual(report["totals"]["artifact_count"], 4)

        parity = report["bundletool_parity"]
        self.assertTrue(parity["checked"])
        self.assertTrue(parity["matches"])
        self.assertEqual(parity["missing_from_plan"], [])
        self.assertEqual(parity["extra_in_plan"], [])

    def test_acceptance_missing_locale_split_reports_before_install(self) -> None:
        request = split_plan.load_request(FIXTURE_PATH)
        request["archive"]["splits"] = [
            item for item in request["archive"]["splits"] if item["id"] != "base-pt"
        ]
        report = split_plan.evaluate(request)

        self.assertEqual(report["outcome"], "failed")
        self.assertFalse(report["executable_plan"])
        self.assertEqual(report["selected"], [])
        self.assertEqual(report["reason"], "missing_language_split")
        self.assertIn("pt-BR", report["missing_locales"])
        self.assertTrue(any("pt-BR" in comp for comp in report["missing_components"]))

    def test_acceptance_missing_required_module_reports_missing_module(self) -> None:
        request = split_plan.load_request(FIXTURE_PATH)
        request["device"]["required_modules"] = ["base", "feature_maps"]
        report = split_plan.evaluate(request)

        self.assertEqual(report["outcome"], "failed")
        self.assertFalse(report["executable_plan"])
        self.assertEqual(report["selected"], [])
        self.assertIn("feature_maps", report["missing_modules"])
        self.assertTrue(any("feature_maps" in comp for comp in report["missing_components"]))

    def test_failure_case_missing_required_abi_with_incompatible_abi_present(self) -> None:
        request = split_plan.load_request(FIXTURE_PATH)
        request["device"]["abis"] = ["x86_64"]
        request["archive"]["splits"] = [
            item for item in request["archive"]["splits"] if item["id"] != "base-x86_64"
        ]
        report = split_plan.evaluate(request)

        self.assertEqual(report["outcome"], "failed")
        self.assertFalse(report["executable_plan"])
        self.assertEqual(report["selected"], [])
        self.assertEqual(report["reason"], "missing_abi_split")
        self.assertIn("x86_64", report["missing_abis"])
        self.assertEqual(report["totals"]["artifact_count"], 0)
        self.assertEqual(report["totals"]["compressed_bytes"], 0)
        self.assertEqual(report["totals"]["installed_bytes"], 0)

    def test_universal_mode_selects_single_artifact_and_checks_parity(self) -> None:
        request = {
            "schema": 1,
            "device": {
                "sdk": 33,
                "abis": ["arm64-v8a"],
                "locales": ["en"],
                "density": "xhdpi",
                "required_modules": ["base"],
            },
            "archive": {
                "mode": "universal",
                "package_name": "org.example.universal",
                "version_code": 7,
                "splits": [
                    {
                        "id": "universal-apk",
                        "path": "universal.apk",
                        "module": "base",
                        "role": "universal",
                        "delivery_mode": "install_time",
                        "min_sdk": 24,
                        "package_name": "org.example.universal",
                        "version_code": 7,
                        "compressed_bytes": 52_428_800,
                        "installed_bytes": 94_371_840,
                    }
                ],
            },
            "expected_bundletool_files": ["universal.apk"],
        }
        report = split_plan.evaluate(request)

        self.assertEqual(report["outcome"], "passed")
        self.assertTrue(report["executable_plan"])
        self.assertEqual(report["mode"], "universal")
        self.assertEqual(report["selected"], ["universal-apk"])
        self.assertEqual(report["totals"]["artifact_count"], 1)
        self.assertEqual(report["totals"]["compressed_bytes"], 52_428_800)
        self.assertEqual(report["totals"]["installed_bytes"], 94_371_840)
        self.assertTrue(report["bundletool_parity"]["matches"])

    def test_package_or_version_mismatch_fails_closed(self) -> None:
        pkg_req = split_plan.load_request(FIXTURE_PATH)
        pkg_req["archive"]["splits"][1]["package_name"] = "com.other.app"
        pkg_report = split_plan.evaluate(pkg_req)
        self.assertEqual(pkg_report["outcome"], "failed")
        self.assertFalse(pkg_report["executable_plan"])
        self.assertEqual(pkg_report["selected"], [])
        self.assertEqual(pkg_report["reason"], "package_or_version_mismatch")

        ver_req = split_plan.load_request(FIXTURE_PATH)
        ver_req["archive"]["splits"][2]["version_code"] = 99
        ver_report = split_plan.evaluate(ver_req)
        self.assertEqual(ver_report["outcome"], "failed")
        self.assertFalse(ver_report["executable_plan"])
        self.assertEqual(ver_report["selected"], [])
        self.assertEqual(ver_report["reason"], "package_or_version_mismatch")

    def test_transitive_feature_dependency_resolution_and_cycle_safety(self) -> None:
        request = {
            "schema": 1,
            "device": {
                "sdk": 31,
                "abis": ["arm64-v8a"],
                "locales": ["en"],
                "density": "hdpi",
                "required_modules": ["checkout"],
            },
            "archive": {
                "mode": "split",
                "package_name": "com.example.shop",
                "version_code": 10,
                "splits": [
                    {
                        "id": "base-master",
                        "path": "splits/base-master.apk",
                        "module": "base",
                        "role": "master",
                        "delivery_mode": "install_time",
                        "depends_on": [],
                        "compressed_bytes": 1024,
                        "installed_bytes": 2048,
                    },
                    {
                        "id": "payments-master",
                        "path": "splits/payments-master.apk",
                        "module": "payments",
                        "role": "master",
                        "delivery_mode": "install_time",
                        "depends_on": ["base", "checkout"],
                        "compressed_bytes": 512,
                        "installed_bytes": 1024,
                    },
                    {
                        "id": "checkout-master",
                        "path": "splits/checkout-master.apk",
                        "module": "checkout",
                        "role": "master",
                        "delivery_mode": "install_time",
                        "depends_on": ["payments"],
                        "compressed_bytes": 256,
                        "installed_bytes": 512,
                    },
                ],
            },
        }
        report = split_plan.evaluate(request)
        self.assertEqual(report["outcome"], "passed")
        self.assertTrue(report["executable_plan"])
        self.assertEqual(
            set(report["selected"]),
            {"base-master", "payments-master", "checkout-master"},
        )
        self.assertEqual(report["totals"]["artifact_count"], 3)
        self.assertEqual(report["totals"]["compressed_bytes"], 1792)
        self.assertEqual(report["totals"]["installed_bytes"], 3584)

    def test_duplicate_split_entries_counted_once(self) -> None:
        request = split_plan.load_request(FIXTURE_PATH)
        # Duplicate base-master entry identically
        request["archive"]["splits"].append(copy.deepcopy(request["archive"]["splits"][0]))
        report = split_plan.evaluate(request)

        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["totals"]["artifact_count"], 4)
        self.assertEqual(report["totals"]["compressed_bytes"], 60_817_408)
        self.assertEqual(report["totals"]["installed_bytes"], 98_566_144)

    def test_unsupported_delivery_mode_refused(self) -> None:
        request = split_plan.load_request(FIXTURE_PATH)
        request["archive"]["splits"][0]["delivery_mode"] = "on_demand"
        report = split_plan.evaluate(request)

        self.assertEqual(report["outcome"], "failed")
        self.assertFalse(report["executable_plan"])
        self.assertEqual(report["selected"], [])
        self.assertEqual(report["reason"], "unsupported_delivery_mode")

        # Unknown delivery mode also fails closed even when allow_delivery_modes is set.
        unknown = split_plan.load_request(FIXTURE_PATH)
        unknown["allow_delivery_modes"] = ["install_time", "on_demand"]
        unknown["archive"]["splits"][0]["delivery_mode"] = "telepathic_sync"
        unknown_report = split_plan.evaluate(unknown)
        self.assertEqual(unknown_report["outcome"], "failed")
        self.assertFalse(unknown_report["executable_plan"])
        self.assertEqual(unknown_report["reason"], "unsupported_delivery_mode")

    def test_project_independence_different_package_splits_and_device(self) -> None:
        request = {
            "schema": 1,
            "device": {
                "sdk": 35,
                "abis": ["arm64-v8a", "armeabi-v7a"],
                "locales": ["ja"],
                "density": "xxxhdpi",
                "required_modules": ["core_app"],
            },
            "archive": {
                "mode": "split",
                "package_name": "jp.ne.custom.reader",
                "version_code": 201,
                "splits": [
                    {
                        "id": "core_app-main",
                        "path": "pkg/core_app-main.apk",
                        "module": "core_app",
                        "role": "master",
                        "compressed_bytes": 10_000,
                        "installed_bytes": 20_000,
                    },
                    {
                        "id": "core_app-arm64",
                        "path": "pkg/core_app-arm64.apk",
                        "module": "core_app",
                        "role": "abi",
                        "abi": "arm64-v8a",
                        "compressed_bytes": 5_000,
                        "installed_bytes": 11_000,
                    },
                    {
                        "id": "core_app-ja",
                        "path": "pkg/core_app-ja.apk",
                        "module": "core_app",
                        "role": "language",
                        "language": "ja",
                        "compressed_bytes": 1_200,
                        "installed_bytes": 2_400,
                    },
                    {
                        "id": "core_app-xxxhdpi",
                        "path": "pkg/core_app-xxxhdpi.apk",
                        "module": "core_app",
                        "role": "density",
                        "density": "xxxhdpi",
                        "compressed_bytes": 3_000,
                        "installed_bytes": 6_000,
                    },
                ],
            },
        }
        report = split_plan.evaluate(request)
        self.assertEqual(report["outcome"], "passed")
        self.assertTrue(report["executable_plan"])
        self.assertEqual(
            report["selected"],
            ["core_app-main", "core_app-arm64", "core_app-ja", "core_app-xxxhdpi"],
        )
        self.assertEqual(report["totals"]["compressed_bytes"], 19_200)
        self.assertEqual(report["totals"]["installed_bytes"], 39_400)

    def test_determinism_and_no_network_or_subprocess(self) -> None:
        raw_bytes = FIXTURE_PATH.read_bytes()
        with tempfile.TemporaryDirectory() as dir_a, tempfile.TemporaryDirectory() as dir_b:
            path_a = Path(dir_a) / "split-plan.json"
            path_b = Path(dir_b) / "split-plan.json"
            path_a.write_bytes(raw_bytes)
            path_b.write_bytes(raw_bytes)

            out_a = Path(dir_a) / "report.json"
            out_b = Path(dir_b) / "report.json"

            with (
                mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")),
                mock.patch.object(subprocess, "run", side_effect=AssertionError("subprocess forbidden")),
            ):
                report_a = split_plan.evaluate(split_plan.load_request(path_a))
                report_b = split_plan.evaluate(split_plan.load_request(path_b))

            split_plan.write_report_atomic(out_a, report_a)
            split_plan.write_report_atomic(out_b, report_b)

            self.assertEqual(report_a, report_b)
            self.assertEqual(out_a.read_bytes(), out_b.read_bytes())
            self.assertEqual(path_a.read_bytes(), raw_bytes)
            self.assertEqual(path_b.read_bytes(), raw_bytes)
            self.assertEqual(out_a.stat().st_mode & 0o777, 0o600)

    def test_load_apks_inventory_from_local_zip_and_rejects_zip_slip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            apks = Path(tmp) / "bundle.apks"
            with zipfile.ZipFile(apks, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(
                    "manifest.json",
                    json.dumps(
                        {
                            "mode": "split",
                            "package_name": "com.example.zipinv",
                            "version_code": 3,
                        }
                    ),
                )
                zf.writestr("splits/base-master.apk", b"A" * 4096)
                zf.writestr("splits/base-x86_64.apk", b"B" * 2048)
                zf.writestr("splits/base-pt.apk", b"C" * 1024)

            inventory = split_plan.load_apks_inventory(apks)
            self.assertEqual(inventory["mode"], "split")
            self.assertEqual(inventory["package_name"], "com.example.zipinv")
            self.assertEqual(inventory["version_code"], 3)
            report = split_plan.evaluate(
                {
                    "schema": 1,
                    "device": {
                        "sdk": 34,
                        "abis": ["x86_64"],
                        "locales": ["pt"],
                        "required_modules": ["base"],
                    },
                    "archive": inventory,
                }
            )
            self.assertEqual(report["outcome"], "passed")
            self.assertTrue(report["executable_plan"])
            self.assertEqual(report["selected"], ["base-master", "base-x86_64", "base-pt"])

            bad = Path(tmp) / "evil.apks"
            with zipfile.ZipFile(bad, "w") as zf:
                zf.writestr("../escape.apk", b"nope")
            with self.assertRaises(ValueError):
                split_plan.load_apks_inventory(bad)

    def test_validation_rejects_unknown_keys_and_secrets_allows_hyphenated_words(self) -> None:
        # Allowed ordinary hyphenated words
        allowed = {
            "schema": 1,
            "given": {
                "mib": {"base": 10, "x86_64": 5, "pt": 1},
                "abi": "x86_64",
                "locale": "pt",
                "required_modules": ["base"],
            },
        }
        self.assertEqual(split_plan.evaluate(allowed)["outcome"], "passed")

        hyphenated = split_plan.load_request(FIXTURE_PATH)
        hyphenated["archive"]["splits"][0]["id"] = "task-1-disk-full"
        hyphenated["archive"]["splits"][0]["path"] = "splits/task-1-disk-full.apk"
        hyphenated["expected_bundletool_files"][0] = "splits/task-1-disk-full.apk"
        self.assertEqual(split_plan.evaluate(hyphenated)["outcome"], "passed")

        # Unknown key rejected
        unknown_key = copy.deepcopy(allowed)
        unknown_key["extra"] = True
        with self.assertRaises(ValueError):
            split_plan.evaluate(unknown_key)

        # Secret-named key rejected
        secret_key = copy.deepcopy(allowed)
        secret_key["api_key"] = "value"
        with self.assertRaises(ValueError):
            split_plan.evaluate(secret_key)

        # Real token prefix rejected without echoing value
        token_val = "ghp_" + "A1b2C3d4E5f6"
        token_req = split_plan.load_request(FIXTURE_PATH)
        token_req["archive"]["splits"][0]["id"] = token_val
        with self.assertRaises(ValueError) as ctx:
            split_plan.evaluate(token_req)
        self.assertNotIn(token_val, str(ctx.exception))

        # Credential literal rejected
        cred_req = split_plan.load_request(FIXTURE_PATH)
        cred_req["archive"]["splits"][0]["id"] = "password=supersecret"
        with self.assertRaises(ValueError):
            split_plan.evaluate(cred_req)

    def test_load_and_write_reject_symlinks_ancestors_and_oversized_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real = root / "real.json"
            real.write_text('{"schema": 1}', encoding="utf-8")

            link = root / "link.json"
            os.symlink(real, link)
            with self.assertRaises(ValueError):
                split_plan.load_request(link)

            dangling = root / "dangling.json"
            os.symlink(root / "missing.json", dangling)
            with self.assertRaises(ValueError):
                split_plan.load_request(dangling)

            real_dir = root / "real_dir"
            real_dir.mkdir()
            dir_link = root / "dir_link"
            os.symlink(real_dir, dir_link)
            nested = real_dir / "nested.json"
            nested.write_text('{"schema": 1}', encoding="utf-8")
            with self.assertRaises(ValueError):
                split_plan.load_request(dir_link / "nested.json")
            with self.assertRaises(ValueError):
                split_plan.write_report_atomic(dir_link / "out.json", {"schema": 1})

            oversized = root / "big.json"
            oversized.write_bytes(b" " * (1024 * 1024 + 1))
            with self.assertRaises(ValueError):
                split_plan.load_request(oversized)

    def test_load_apks_inventory_rejects_symlink_and_non_regular_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            symlink_apks = root / "symlink.apks"
            with zipfile.ZipFile(symlink_apks, "w") as zf:
                info = zipfile.ZipInfo("splits/base-master.apk")
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(info, "target.apk")
            with self.assertRaises(ValueError):
                split_plan.load_apks_inventory(symlink_apks)

            fifo_apks = root / "fifo.apks"
            with zipfile.ZipFile(fifo_apks, "w") as zf:
                info = zipfile.ZipInfo("splits/base-master.apk")
                info.external_attr = (stat.S_IFIFO | 0o644) << 16
                zf.writestr(info, b"")
            with self.assertRaises(ValueError):
                split_plan.load_apks_inventory(fifo_apks)

    def test_bfs_dependency_resolution_ignores_sdk_incompatible_master_depends_on(self) -> None:
        request = {
            "schema": 1,
            "device": {
                "sdk": 24,
                "abis": ["arm64-v8a"],
                "locales": ["en"],
                "density": "xxhdpi",
                "required_modules": ["base"],
            },
            "archive": {
                "mode": "split",
                "package_name": "com.example.app",
                "version_code": 10,
                "splits": [
                    {
                        "id": "base-old",
                        "path": "splits/base-old.apk",
                        "module": "base",
                        "role": "master",
                        "min_sdk": 21,
                        "max_sdk": 29,
                        "compressed_bytes": 1000,
                        "installed_bytes": 2000,
                    },
                    {
                        "id": "base-new",
                        "path": "splits/base-new.apk",
                        "module": "base",
                        "role": "master",
                        "min_sdk": 30,
                        "depends_on": ["future_only"],
                        "compressed_bytes": 1000,
                        "installed_bytes": 2000,
                    },
                ],
            },
        }
        report = split_plan.evaluate(request)
        self.assertEqual(report["outcome"], "passed")
        self.assertTrue(report["executable_plan"])
        self.assertEqual(report["selected"], ["base-old"])
        self.assertEqual(report["missing_modules"], [])

    def test_load_apks_inventory_bounds_metadata_stream_read(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            apks = Path(tmp) / "oversized-meta.apks"
            with zipfile.ZipFile(apks, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("manifest.json", '{"pad": "' + ("a" * (1024 * 1024 + 64)) + '"}')
                zf.writestr("splits/base-master.apk", b"apk-bytes")
            with mock.patch.object(
                zipfile.ZipFile,
                "read",
                side_effect=AssertionError("unbounded ZipFile.read must not be called"),
            ):
                with self.assertRaisesRegex(ValueError, "metadata entry exceeds 1 MiB limit"):
                    split_plan.load_apks_inventory(apks)

    def test_universal_mode_parity_mismatch_clears_selected_and_totals(self) -> None:
        request = {
            "schema": 1,
            "device": {"sdk": 34, "abis": ["x86_64"], "locales": ["en"], "density": "xxhdpi"},
            "archive": {
                "mode": "universal",
                "package_name": "com.example.demo",
                "version_code": 10,
                "splits": [
                    {
                        "id": "universal",
                        "path": "universal.apk",
                        "module": "base",
                        "role": "universal",
                        "compressed_bytes": 1024,
                        "installed_bytes": 2048,
                    }
                ],
            },
            "expected_bundletool_files": ["splits/other.apk"],
        }
        report = split_plan.evaluate(request)
        self.assertEqual(report["outcome"], "failed")
        self.assertFalse(report["executable_plan"])
        self.assertEqual(report["reason"], "bundletool_parity_mismatch")
        self.assertEqual(report["selected"], [])
        self.assertEqual(report["selected_artifacts"], [])
        self.assertEqual(report["total_mib"], 0)
        self.assertEqual(report["totals"]["artifact_count"], 0)
        self.assertEqual(report["totals"]["compressed_bytes"], 0)
        self.assertEqual(report["totals"]["installed_bytes"], 0)

    def test_universal_mode_selects_compatible_abi_when_incompatible_appears_first(self) -> None:
        request = {
            "schema": 1,
            "device": {"sdk": 34, "abis": ["x86_64"], "locales": ["en"], "density": "xxhdpi"},
            "archive": {
                "mode": "universal",
                "package_name": "com.example.demo",
                "version_code": 10,
                "splits": [
                    {
                        "id": "univ-arm64",
                        "path": "universal-arm64.apk",
                        "module": "base",
                        "role": "universal",
                        "abi": "arm64-v8a",
                        "compressed_bytes": 1024,
                        "installed_bytes": 2048,
                    },
                    {
                        "id": "univ-x86_64",
                        "path": "universal-x86_64.apk",
                        "module": "base",
                        "role": "universal",
                        "abi": "x86_64",
                        "compressed_bytes": 1024,
                        "installed_bytes": 2048,
                    },
                ],
            },
        }
        report = split_plan.evaluate(request)
        self.assertEqual(report["outcome"], "passed")
        self.assertTrue(report["executable_plan"])
        self.assertEqual(report["selected"], ["univ-x86_64"])


if __name__ == "__main__":
    unittest.main()
