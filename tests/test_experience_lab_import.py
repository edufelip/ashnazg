"""Tests for N05 offline cloud device matrix importer (scripts.experience.lab_import)."""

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

from scripts.experience import lab_import


REPO_ROOT = Path(__file__).resolve().parent.parent
WORKED_FIXTURE = REPO_ROOT / "examples" / "ci" / "lab-import.json"


def _rich_green_request() -> dict:
    return {
        "schema": 1,
        "export_format_date": "2026-12-24",
        "max_combinations": 32,
        "local_capabilities": {
            "supported_sdks": [34, 35],
            "supported_locales": ["en-US", "pt-BR"],
            "supported_orientations": ["portrait", "landscape"],
            "supported_test_types": ["instrumentation"],
            "supported_device_classes": ["virtual_phone"],
            "supported_hardware_features": [],
            "supported_options": ["timeout_sec"],
        },
        "entries": [
            {
                "id": "guest-smoke",
                "devices": ["virtual_phone"],
                "locales": ["en-US", "pt-BR"],
                "orientations": ["portrait"],
                "sdks": [34],
                "test_type": "instrumentation",
                "requires_physical_device": False,
                "required_hardware": [],
                "required_options": {"timeout_sec": 60},
            }
        ],
    }


class TestLabImportWorkedExample(unittest.TestCase):
    def test_compact_top_level_worked_example(self) -> None:
        req = {
            "schema": 1,
            "locales": ["en", "pt"],
            "devices": ["phone", "tablet"],
            "local_supported": 1,
        }
        snapshot = copy.deepcopy(req)
        result = lab_import.evaluate(req)
        self.assertEqual(req, snapshot)
        self.assertEqual(result["planned"], 4)
        self.assertEqual(result["local_executable"], 1)
        self.assertEqual(result["unsupported_locally"], 3)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["cloud_jobs_created"], 0)
        self.assertIs(result["source_modified"], False)
        self.assertEqual(result["live_execution"], "not_performed")

    def test_compact_given_wrapper_worked_example(self) -> None:
        req = {
            "schema": 1,
            "given": {
                "locales": ["en", "pt"],
                "devices": ["phone", "tablet"],
                "local_supported": 1,
            },
        }
        result = lab_import.evaluate(req)
        self.assertEqual(result["planned"], 4)
        self.assertEqual(result["unsupported_locally"], 3)
        self.assertEqual(result["local_executable"], 1)
        self.assertEqual(result["cloud_jobs_created"], 0)


class TestLabImportAcceptanceAndFailures(unittest.TestCase):
    def test_fixture_preserves_order_and_accounts_all_three_scenarios(self) -> None:
        req = lab_import.load_request(WORKED_FIXTURE)
        snapshot = copy.deepcopy(req)
        result = lab_import.evaluate(req)
        self.assertEqual(req, snapshot)

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["cloud_jobs_created"], 0)
        self.assertIs(result["source_modified"], False)
        self.assertEqual(result["live_execution"], "not_performed")
        self.assertEqual(result["planned"], 3)
        self.assertEqual(result["local_executable"], 1)
        self.assertEqual(result["needs_hardware"], 1)
        self.assertEqual(result["untranslatable"], 0)
        self.assertEqual(result["unsupported_locally"], 2)

        entry_ids = [item["id"] for item in result["entry_summaries"]]
        self.assertEqual(
            entry_ids,
            ["guest-home-virtual", "camera-scan-physical", "guest-home-ar-sa"],
        )

        rows = result["rows"]
        self.assertEqual(
            [r["entry_id"] for r in rows],
            ["guest-home-virtual", "camera-scan-physical", "guest-home-ar-sa"],
        )

        guest_row, camera_row, locale_row = rows
        self.assertTrue(guest_row["executable_locally"])
        self.assertEqual(guest_row["classification"], "local_executable")
        self.assertEqual(guest_row["unmet_requirements"], [])
        self.assertEqual(
            result["entry_summaries"][0]["preserved_unknown_fields"],
            {"origin_label": "ashnazg-synthetic-guest"},
        )

        # Physical camera case MUST NEVER be downgraded to virtual screen-only
        self.assertFalse(camera_row["executable_locally"])
        self.assertIs(camera_row["downgraded"], False)
        self.assertEqual(camera_row["classification"], "needs_hardware")
        self.assertIn("physical_device_required", camera_row["unmet_requirements"])
        self.assertIn("hardware:physical_camera", camera_row["unmet_requirements"])

        # Unavailable locale case preserves unmet locale without defaulting
        self.assertFalse(locale_row["executable_locally"])
        self.assertIs(locale_row["downgraded"], False)
        self.assertEqual(locale_row["locale"], "ar-SA")
        self.assertEqual(locale_row["classification"], "unsupported_locally")
        self.assertIn("locale:ar-SA", locale_row["unmet_requirements"])

    def test_green_consumer_fixture_passes(self) -> None:
        result = lab_import.evaluate(_rich_green_request())
        self.assertEqual(result["outcome"], "passed")
        self.assertEqual(result["planned"], 2)
        self.assertEqual(result["local_executable"], 2)
        self.assertEqual(result["unsupported_locally"], 0)
        self.assertEqual(result["needs_hardware"], 0)
        self.assertEqual(result["untranslatable"], 0)
        self.assertEqual(result["cloud_jobs_created"], 0)

    def test_unknown_required_option_blocks_translation(self) -> None:
        req = _rich_green_request()
        req["entries"][0]["required_options"] = {"mystery_vendor_flag": True}
        result = lab_import.evaluate(req)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["untranslatable"], 2)
        self.assertEqual(result["local_executable"], 0)
        for row in result["rows"]:
            self.assertEqual(row["classification"], "untranslatable")
            self.assertEqual(row["status"], "blocked")
            self.assertEqual(row["reason"], "unknown_required_option")
            self.assertTrue(row["blocked_by_unknown_option"])
            self.assertFalse(row["executable_locally"])
            self.assertIs(row["downgraded"], False)
            self.assertIn("unknown_option:mystery_vendor_flag", row["unmet_requirements"])

    def test_exceeding_max_combinations_raises_value_error(self) -> None:
        req = _rich_green_request()
        req["max_combinations"] = 2
        req["entries"][0]["orientations"] = ["portrait", "landscape"]
        # 1 device * 2 locales * 2 orientations * 1 sdk = 4 > 2
        with self.assertRaises(ValueError):
            lab_import.evaluate(req)

    def test_unknown_non_required_fields_preserved_without_mutation(self) -> None:
        req = _rich_green_request()
        req["entries"][0]["vendor_note"] = "task-1 disk-full"
        req["entries"][0]["custom_meta"] = {"priority": 2}
        before = copy.deepcopy(req)
        result = lab_import.evaluate(req)
        self.assertEqual(req, before)
        self.assertTrue(result["preserved_unknown_fields_present"])
        self.assertEqual(
            result["entry_summaries"][0]["preserved_unknown_fields"],
            {"vendor_note": "task-1 disk-full", "custom_meta": {"priority": 2}},
        )

    def test_project_independence_swapped_catalog(self) -> None:
        req = {
            "schema": 1,
            "export_format_date": "2026-12-24",
            "local_capabilities": {
                "supported_sdks": [33],
                "supported_locales": ["fr-CA"],
                "supported_orientations": ["landscape"],
                "supported_test_types": ["robo"],
                "supported_device_classes": ["foldable"],
                "supported_hardware_features": [],
                "supported_options": ["shard_count"],
            },
            "entries": [
                {
                    "id": "alt-foldable-case",
                    "devices": ["foldable"],
                    "locales": ["fr-CA", "de-DE"],
                    "orientations": ["landscape"],
                    "sdks": [33],
                    "test_type": "robo",
                    "required_options": {"shard_count": 1},
                }
            ],
        }
        result = lab_import.evaluate(req)
        self.assertEqual(result["planned"], 2)
        self.assertEqual(result["local_executable"], 1)
        self.assertEqual(result["unsupported_locally"], 1)
        self.assertEqual(result["rows"][0]["locale"], "fr-CA")
        self.assertTrue(result["rows"][0]["executable_locally"])
        self.assertEqual(result["rows"][1]["locale"], "de-DE")
        self.assertFalse(result["rows"][1]["executable_locally"])
        self.assertIn("locale:de-DE", result["rows"][1]["unmet_requirements"])


class TestLabImportSourceFidelity(unittest.TestCase):
    def test_export_date_must_be_a_real_calendar_date(self) -> None:
        for value in ("2026-99-99", "2026-02-30", "2026-12-24\n"):
            with self.subTest(value=value):
                req = _rich_green_request()
                req["export_format_date"] = value
                with self.assertRaises(ValueError):
                    lab_import.evaluate(req)

    def test_rich_export_must_be_dated(self) -> None:
        for value in (None, "absent"):
            req = _rich_green_request()
            if value is None:
                req["export_format_date"] = None
            else:
                del req["export_format_date"]
            with self.assertRaises(ValueError):
                lab_import.evaluate(req)

    def test_requirements_cannot_hide_in_extra_fields(self) -> None:
        for extra in (
            {"requires_physical_device": True},
            {"required_hardware": ["physical_camera"]},
            {"required_options": {"mystery": 1}},
            {"sdks": [21]},
        ):
            with self.subTest(extra=extra):
                req = _rich_green_request()
                req["entries"][0]["extra_fields"] = extra
                with self.assertRaises(ValueError):
                    lab_import.evaluate(req)

    def test_unknown_requirement_fields_block_translation(self) -> None:
        for field in ("requires_physical_camera", "requiredRunnerOptions"):
            for nested in (False, True):
                with self.subTest(field=field, nested=nested):
                    req = _rich_green_request()
                    target = req["entries"][0]
                    if nested:
                        target = target.setdefault("extra_fields", {})
                    target[field] = True
                    result = lab_import.evaluate(req)
                    self.assertEqual(result["outcome"], "failed")
                    self.assertEqual(result["untranslatable"], 2)
                    self.assertIn(
                        f"unknown_option:{field}", result["rows"][0]["unmet_requirements"]
                    )

    def test_nested_or_misspelled_requirements_block_translation(self) -> None:
        for extra, name in (
            ({"constraints": {"required_hardware": ["physical_camera"]}}, "required_hardware"),
            ({"extra_fields": {"device_spec": [{"requires_nfc": True}]}}, "requires_nfc"),
            ({"sdk": 26}, "sdk"),
            ({"orientation": "landscape"}, "orientation"),
            ({"device": "tablet"}, "device"),
            ({"locale": "ar-SA"}, "locale"),
            ({"test_types": ["robo"]}, "test_types"),
            ({"overrides": {"sdks": [21]}}, "sdks"),
            ({"physical_device": True}, "physical_device"),
            ({"realDevice": True}, "realDevice"),
            ({"physical_device_required": True}, "physical_device_required"),
            ({"needsPhysicalDevice": True}, "needsPhysicalDevice"),
            ({"needs_real_device": True}, "needs_real_device"),
            ({"hardware": ["nfc"]}, "hardware"),
            ({"SDK": 26}, "SDK"),
            ({"Locale": "ar-SA"}, "Locale"),
            ({"testType": "robo"}, "testType"),
            ({"test-type": "robo"}, "test-type"),
            ({"requires-nfc": True}, "requires-nfc"),
            (
                {"required_options": {"timeout_sec": {"required_hardware": ["physical_camera"]}}},
                "required_hardware",
            ),
        ):
            with self.subTest(extra=extra):
                req = _rich_green_request()
                req["entries"][0].update(extra)
                result = lab_import.evaluate(req)
                self.assertEqual(result["untranslatable"], 2)
                self.assertEqual(
                    result["rows"][0]["unmet_requirements"], [f"unknown_option:{name}"]
                )

    def test_metadata_that_requires_nothing_does_not_block(self) -> None:
        for extra in (
            {"requires_nfc": False},
            {"constraints": {"required_hardware": []}},
            {"sdk": None, "required_by": "", "requirements": {}},
        ):
            with self.subTest(extra=extra):
                req = _rich_green_request()
                req["entries"][0].update(extra)
                result = lab_import.evaluate(req)
                self.assertEqual(result["outcome"], "passed")
                self.assertEqual(
                    result["entry_summaries"][0]["preserved_unknown_fields"], extra
                )
        # Zero is a value, not an absent requirement.
        req = _rich_green_request()
        req["entries"][0]["required_battery_level"] = 0
        self.assertEqual(lab_import.evaluate(req)["untranslatable"], 2)

    def test_declared_labels_do_not_block(self) -> None:
        req = _rich_green_request()
        req["entries"][0].update(
            requirement_id="REQ-12", last_run={"device": "Pixel 7", "locale": "en-US"}
        )
        blocked = lab_import.evaluate(req)
        self.assertEqual(
            blocked["rows"][0]["unmet_requirements"],
            ["unknown_option:device", "unknown_option:locale", "unknown_option:requirement_id"],
        )
        req["informational_fields"] = ["last_run", "requirement_id", "owner"]
        passed = lab_import.evaluate(req)
        self.assertEqual(passed["outcome"], "passed")
        # The report says which declarations it relied on.
        self.assertEqual(
            passed["entry_summaries"][0]["informational_fields"], ["last_run", "requirement_id"]
        )

    def test_a_declared_label_cannot_clear_a_requirement(self) -> None:
        # last_run is history, but the same names under overrides are real requirements.
        req = _rich_green_request()
        req["entries"][0]["last_run"] = {"locale": "ar-SA", "physical_device": True}
        second = copy.deepcopy(req["entries"][0])
        second["id"] = "checkout-ar"
        second["overrides"] = {"locale": "ar-SA", "requires_physical_device": True}
        req["entries"].append(second)
        req["informational_fields"] = ["last_run"]
        # Supporting an option by that name says nothing about metadata.
        req["local_capabilities"]["supported_options"] += ["locale", "requires_physical_device"]
        result = lab_import.evaluate(req)
        self.assertEqual(
            [item["untranslatable"] for item in result["entry_summaries"]], [0, 2]
        )
        self.assertEqual(
            result["rows"][2]["unmet_requirements"],
            ["unknown_option:locale", "unknown_option:requires_physical_device"],
        )
        for name in ("locale", "SDK", "physical_device", "realDevice", "requiredHardware"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                lab_import.evaluate({**req, "informational_fields": [name]})

    def test_supported_option_value_can_be_declared_informational(self) -> None:
        req = _rich_green_request()
        req["local_capabilities"]["supported_options"].append("runner_args")
        req["entries"][0]["required_options"]["runner_args"] = {"device": "any"}
        self.assertEqual(lab_import.evaluate(req)["untranslatable"], 2)
        req["informational_fields"] = ["runner_args"]
        passed = lab_import.evaluate(req)
        self.assertEqual(passed["outcome"], "passed")
        self.assertEqual(
            passed["entry_summaries"][0]["informational_fields"], ["runner_args"]
        )
        # The declaration covers the value, not whether the lab supports the option.
        req["local_capabilities"]["supported_options"].remove("runner_args")
        self.assertEqual(
            lab_import.evaluate(req)["rows"][0]["unmet_requirements"],
            ["unknown_option:runner_args"],
        )

    def test_requirement_text_is_bounded_because_every_row_repeats_it(self) -> None:
        for update in (
            {"required_hardware": [f"sensor_{index}" for index in range(1000)]},
            {"required_options": {f"option_{index}": 1 for index in range(1000)}},
            {"extra_fields": {"require_" + "x" * 5000: 1}},
            {"devices": ["x" * 300]},
        ):
            with self.subTest(update=list(update)):
                req = _rich_green_request()
                req["entries"][0].update(update)
                with self.assertRaises(ValueError):
                    lab_import.evaluate(req)

    def test_each_dimension_is_matched_on_its_own(self) -> None:
        for field, value, unmet in (
            ("devices", ["virtual_tablet"], "device_class:virtual_tablet"),
            ("locales", ["ar-SA"], "locale:ar-SA"),
            ("orientations", ["square"], "orientation:square"),
            ("sdks", [21], "sdk:21"),
            ("test_type", "robo", "test_type:robo"),
        ):
            with self.subTest(field=field):
                req = _rich_green_request()
                req["entries"][0][field] = value
                result = lab_import.evaluate(req)
                self.assertEqual(result["outcome"], "failed")
                for row in result["rows"]:
                    self.assertEqual(row["classification"], "unsupported_locally")
                    self.assertEqual(row["unmet_requirements"], [unmet])

    def test_unspecified_dimension_fails_when_the_lab_supports_no_value(self) -> None:
        for field, capability, unmet in (
            ("sdks", "supported_sdks", "sdk:unspecified"),
            ("orientations", "supported_orientations", "orientation:unspecified"),
            ("test_type", "supported_test_types", "test_type:unspecified"),
        ):
            with self.subTest(field=field):
                req = _rich_green_request()
                del req["entries"][0][field]
                req["local_capabilities"][capability] = []
                result = lab_import.evaluate(req)
                self.assertEqual(result["local_executable"], 0)
                self.assertEqual(result["rows"][0]["unmet_requirements"], [unmet])

    def test_absent_physical_flag_is_reported_instead_of_assumed(self) -> None:
        req = _rich_green_request()
        del req["entries"][0]["requires_physical_device"]
        result = lab_import.evaluate(req)
        self.assertEqual(
            result["rows"][0]["unspecified_dimensions"], ["requires_physical_device"]
        )
        self.assertIsNone(result["rows"][0]["requires_physical_device"])
        req["entries"][0]["requires_physical_device"] = None
        self.assertEqual(lab_import.evaluate(req), result)

    def test_physical_requirement_is_met_by_a_declared_physical_device(self) -> None:
        req = _rich_green_request()
        entry, caps = req["entries"][0], req["local_capabilities"]
        entry.update(
            devices=["physical_phone"],
            requires_physical_device=True,
            required_hardware=["physical_camera"],
        )
        caps["supported_device_classes"] = ["physical_phone"]
        caps["supported_hardware_features"] = ["physical_camera"]
        self.assertEqual(lab_import.evaluate(req)["needs_hardware"], 2)
        caps["supported_hardware_features"].append("physical_device")
        self.assertEqual(lab_import.evaluate(req)["outcome"], "passed")

    def test_compact_count_does_not_invent_which_rows_run(self) -> None:
        base = {"schema": 1, "locales": ["en", "pt"], "devices": ["phone", "tablet"]}
        partial = lab_import.evaluate({**base, "local_supported": 1})
        self.assertEqual(len(partial["rows"]), 4)
        for row in partial["rows"]:
            self.assertEqual(row["classification"], "not_attributed")
            self.assertIsNone(row["executable_locally"])
            self.assertIsNone(row["requires_physical_device"])
            self.assertIn("requires_physical_device", row["unspecified_dimensions"])
        for supported, expected in ((0, False), (4, True)):
            rows = lab_import.evaluate({**base, "local_supported": supported})["rows"]
            self.assertEqual({row["executable_locally"] for row in rows}, {expected})
        for impossible in ({"local_supported": 5}, {"local_supported": 1, "max_combinations": 3}):
            with self.subTest(impossible=impossible), self.assertRaises(ValueError):
                lab_import.evaluate({**base, **impossible})

    def test_matrix_forms_cannot_be_mixed(self) -> None:
        req = _rich_green_request()
        req["locales"] = ["en"]
        with self.assertRaises(ValueError):
            lab_import.evaluate(req)
        with self.assertRaises(ValueError):
            lab_import.evaluate({
                "schema": 1, "locales": ["en"], "devices": ["phone"], "local_supported": 1,
                "informational_fields": ["last_run"],
            })
        unknown_capability = _rich_green_request()
        unknown_capability["local_capabilities"]["supported_phones"] = ["pixel"]
        with self.assertRaises(ValueError):
            lab_import.evaluate(unknown_capability)

    def test_summaries_and_rows_carry_every_field_of_the_export(self) -> None:
        req = lab_import.load_request(WORKED_FIXTURE)
        result = lab_import.evaluate(req)
        self.assertEqual(result["export_format_date"], "2026-12-24")
        counts = ("expanded_count", "local_executable", "needs_hardware", "untranslatable",
                  "unsupported_locally")
        self.assertEqual(
            [[item[key] for key in counts] for item in result["entry_summaries"]],
            [[1, 1, 0, 0, 0], [1, 0, 1, 0, 1], [1, 0, 0, 0, 1]],
        )
        camera = result["rows"][1]
        self.assertEqual(
            {key: camera[key] for key in ("row_id", "device", "orientation", "sdk", "test_type")},
            {
                "row_id": "camera-scan-physical:1",
                "device": "physical_phone",
                "orientation": "portrait",
                "sdk": 34,
                "test_type": "instrumentation",
            },
        )
        self.assertIs(camera["requires_physical_device"], True)
        self.assertEqual(camera["required_hardware"], ["physical_camera"])

    def test_matrix_limits_and_entry_identity(self) -> None:
        req = _rich_green_request()
        second = copy.deepcopy(req["entries"][0])
        second["id"] = "guest-smoke-2"
        req["entries"].append(second)
        req["max_combinations"] = 3  # Two entries of two rows: each fits, the total does not.
        with self.assertRaises(ValueError):
            lab_import.evaluate(req)
        req["max_combinations"] = 1025
        with self.assertRaises(ValueError):
            lab_import.evaluate(req)
        req["max_combinations"] = 4
        rows = lab_import.evaluate(req)["rows"]
        self.assertEqual(
            [(row["entry_id"], row["locale"]) for row in rows],
            [
                ("guest-smoke", "en-US"),
                ("guest-smoke", "pt-BR"),
                ("guest-smoke-2", "en-US"),
                ("guest-smoke-2", "pt-BR"),
            ],
        )
        second["id"] = "guest-smoke"
        with self.assertRaises(ValueError):
            lab_import.evaluate(req)

    def test_entry_metadata_is_not_copied_into_every_row(self) -> None:
        req = _rich_green_request()
        req["entries"][0]["vendor_note"] = "x" * 1000
        result = lab_import.evaluate(req)
        self.assertNotIn("x" * 1000, json.dumps(result["rows"]))
        summary = result["entry_summaries"][0]
        self.assertEqual(summary["preserved_unknown_fields"], {"vendor_note": "x" * 1000})
        self.assertEqual(summary["required_options"], {"timeout_sec": 60})

    def test_conflicting_extra_field_is_rejected_instead_of_overwritten(self) -> None:
        req = _rich_green_request()
        req["entries"][0]["extra_fields"] = {"note": "original"}
        req["entries"][0]["note"] = "other"
        with self.assertRaises(ValueError):
            lab_import.evaluate(req)

    def test_duplicate_axis_values_cannot_inflate_the_matrix(self) -> None:
        for axis, values in (
            ("locales", ["en-US", "en-US"]),
            ("devices", ["virtual_phone", "virtual_phone"]),
            ("orientations", ["portrait", "portrait"]),
            ("sdks", [34, 34]),
        ):
            with self.subTest(axis=axis):
                req = _rich_green_request()
                req["entries"][0][axis] = values
                with self.assertRaises(ValueError):
                    lab_import.evaluate(req)
        with self.assertRaises(ValueError):
            lab_import.evaluate(
                {"schema": 1, "locales": ["en", "en"], "devices": ["phone"], "local_supported": 1}
            )

    def test_unspecified_dimensions_are_reported_instead_of_defaulted(self) -> None:
        req = _rich_green_request()
        for key in ("orientations", "sdks", "test_type"):
            del req["entries"][0][key]
        result = lab_import.evaluate(req)
        for row in result["rows"]:
            self.assertEqual(row["unspecified_dimensions"], ["orientation", "sdk", "test_type"])
        self.assertTrue(result["unspecified_dimensions_present"])
        # The lab supports values for all three, so leaving them open is reported, not blocked.
        self.assertEqual(result["outcome"], "passed")
        complete = lab_import.evaluate(_rich_green_request())
        self.assertFalse(complete["unspecified_dimensions_present"])
        self.assertEqual(complete["rows"][0]["unspecified_dimensions"], [])


class TestLabImportDeterminismAndIsolation(unittest.TestCase):
    def test_identical_decisions_and_unchanged_bytes_across_tempdirs(self) -> None:
        source_bytes = WORKED_FIXTURE.read_bytes()
        outputs: list[dict] = []
        with (
            mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")),
            mock.patch.object(subprocess, "run", side_effect=AssertionError("subprocess forbidden")),
        ):
            for _ in range(2):
                with tempfile.TemporaryDirectory() as tmp:
                    in_path = Path(tmp) / "input.json"
                    out_path = Path(tmp) / "out" / "report.json"
                    in_path.write_bytes(source_bytes)
                    loaded = lab_import.load_request(in_path)
                    report = lab_import.evaluate(loaded)
                    lab_import.write_report_atomic(out_path, report)
                    self.assertEqual(in_path.read_bytes(), source_bytes)
                    mode = stat.S_IMODE(out_path.stat().st_mode)
                    self.assertEqual(mode, 0o600)
                    outputs.append(json.loads(out_path.read_text(encoding="utf-8")))
        self.assertEqual(outputs[0], outputs[1])


class TestLabImportValidationAndSecurity(unittest.TestCase):
    def test_rejects_bad_schema_and_unknown_top_level_key(self) -> None:
        bad_schema = _rich_green_request()
        bad_schema["schema"] = True
        with self.assertRaises(ValueError):
            lab_import.evaluate(bad_schema)

        unknown_top = _rich_green_request()
        unknown_top["unexpected"] = 1
        with self.assertRaises(ValueError):
            lab_import.evaluate(unknown_top)

    def test_rejects_secret_keys_and_token_prefixes_but_allows_hyphenated_words(self) -> None:
        ok = _rich_green_request()
        ok["entries"][0]["note"] = "task-1 failed due to disk-full"
        self.assertEqual(lab_import.evaluate(ok)["outcome"], "passed")

        bad_key = _rich_green_request()
        bad_key["entries"][0]["api_key"] = "placeholder"
        with self.assertRaises(ValueError):
            lab_import.evaluate(bad_key)

        bad_token = _rich_green_request()
        bad_token["entries"][0]["note"] = "ghp_1234567890abcdef"
        with self.assertRaises(ValueError):
            lab_import.evaluate(bad_token)

    def test_rejects_symlink_parent_dotdot_dangling_dir_and_oversized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_dir = root / "real"
            real_dir.mkdir()
            valid_file = real_dir / "req.json"
            valid_file.write_text(json.dumps(_rich_green_request()), encoding="utf-8")

            link_file = root / "link.json"
            os.symlink(valid_file, link_file)
            with self.assertRaises(ValueError):
                lab_import.load_request(link_file)

            link_dir = root / "linkdir"
            os.symlink(real_dir, link_dir)
            with self.assertRaises(ValueError):
                lab_import.load_request(link_dir / "req.json")

            # linkdir/.. traversal must be caught before read/write
            with self.assertRaises(ValueError):
                lab_import.load_request(link_dir / ".." / "real" / "req.json")
            with self.assertRaises(ValueError):
                lab_import.write_report_atomic(
                    link_dir / ".." / "out.json", _rich_green_request()
                )

            dangling = root / "dangling.json"
            os.symlink(root / "missing.json", dangling)
            with self.assertRaises(ValueError):
                lab_import.write_report_atomic(dangling, _rich_green_request())

            with self.assertRaises(ValueError):
                lab_import.write_report_atomic(real_dir, _rich_green_request())

            oversized = root / "big.json"
            oversized.write_bytes(b" " * (1024 * 1024 + 1))
            with self.assertRaises(ValueError):
                lab_import.load_request(oversized)


if __name__ == "__main__":
    unittest.main()
