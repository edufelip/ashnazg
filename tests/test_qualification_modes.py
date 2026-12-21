import json
import tempfile
import unittest
from pathlib import Path

from scripts.qualification_modes import (
    QualificationError,
    QualificationLedger,
    ledger_attempt_path,
    validate_attempt,
)


def receipt(mode="fresh", **changes):
    lifecycle = (
        [
            {"event": "device_absent_before"},
            {"event": "install", "bundle_id": "com.example.app"},
            {"event": "ready", "selector": "home-ready"},
            {"event": "exit"},
            {"event": "cleanup"},
        ]
        if mode == "fresh"
        else [
            {"event": "process_exit"},
            {"event": "launch", "bundle_id": "com.example.app"},
            {"event": "ready", "selector": "home-ready"},
            {"event": "cleanup"},
        ]
    )
    value = {
        "mode": mode,
        "cohort": "cohort-a",
        "device": "device-a",
        "device_reused": mode != "fresh",
        "device_existed_before": mode != "fresh",
        "app_present_before": mode != "fresh",
        "app_sha256": "a" * 64,
        "cleanup": "verified",
        "cleanup_device_list_checked": True,
        "device_empty_after": True,
        "app_absent_after": mode == "fresh",
        "same_device": mode != "fresh",
        "process_exited": mode in {"relaunch", "reuse"},
        "app_data_retained": mode in {"relaunch", "reuse"},
        "lifecycle": lifecycle,
    }
    value.update(changes)
    return value


class QualificationModesTests(unittest.TestCase):
    def test_fresh_requires_new_device_install_and_verified_cleanup(self):
        cohort = {"id": "cohort-a", "app_sha256": "a" * 64, "ready_selector": "home-ready"}
        self.assertEqual(validate_attempt(receipt(), "fresh", cohort)["mode"], "fresh")
        for field, value in (
            ("device_reused", True),
            ("device_existed_before", True),
            ("app_present_before", True),
            ("cleanup_device_list_checked", False),
            ("device_empty_after", False),
        ):
            with self.subTest(field=field):
                with self.assertRaises(QualificationError):
                    validate_attempt(receipt(**{field: value}), "fresh", cohort)

    def test_relaunch_and_reuse_require_same_device_and_retained_digest(self):
        cohort = {"id": "cohort-a", "app_sha256": "a" * 64, "ready_selector": "home-ready"}
        for mode in ("relaunch", "reuse"):
            self.assertEqual(validate_attempt(receipt(mode), mode, cohort)["mode"], mode)
            with self.assertRaises(QualificationError):
                validate_attempt(receipt(mode, same_device=False), mode, cohort)
            with self.assertRaises(QualificationError):
                validate_attempt(receipt(mode, app_sha256="b" * 64), mode, cohort)
        with self.assertRaises(QualificationError):
            validate_attempt(receipt("relaunch", process_exited=False), "relaunch", cohort)

    def test_lifecycle_receipts_are_ordered_and_ready_selector_is_explicit(self):
        cohort = {"id": "cohort-a", "app_sha256": "a" * 64, "ready_selector": "home-ready"}
        self.assertEqual(validate_attempt(receipt(), "fresh", cohort)["mode"], "fresh")
        with self.assertRaises(QualificationError):
            validate_attempt(
                receipt(lifecycle=[{"event": "ready", "selector": "home-ready"}, {"event": "install"}]),
                "fresh",
                cohort,
            )
        with self.assertRaises(QualificationError):
            validate_attempt(
                receipt(
                    "relaunch",
                    lifecycle=[
                        {"event": "process_exit"},
                        {"event": "launch"},
                        {"event": "ready", "selector": "other"},
                    ],
                ),
                "relaunch",
                cohort,
            )
        with self.assertRaises(QualificationError):
            validate_attempt(
                receipt(lifecycle=[{"event": "device_absent_before", "raw_log": "private"}]),
                "fresh",
                cohort,
            )
        with self.assertRaises(QualificationError):
            validate_attempt(
                receipt(lifecycle=[{"event": "ready", "selector": "a", "target": "b"}]),
                "fresh",
                cohort,
            )

    def test_modes_never_mix_cohorts_and_unknown_modes_are_rejected(self):
        cohort = {"id": "cohort-a", "app_sha256": "a" * 64, "ready_selector": "home-ready"}
        for kwargs in (
            {"mode": "fresh", "cohort": "cohort-b"},
            {"mode": "pool"},
            {"mode": "fresh", "app_sha256": "a" * 64, "cleanup": "unknown"},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(QualificationError):
                    validate_attempt(receipt(**kwargs), kwargs.get("mode", "fresh"), cohort)

    def test_ledger_keeps_failed_attempts_and_rejects_cross_mode_paths(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            ledger = QualificationLedger(root, "cohort-a", "fresh")
            first = ledger.record(1, receipt(result="failed"))
            self.assertEqual(first, ledger_attempt_path(root, "cohort-a", "fresh", 1))
            self.assertTrue(first.is_dir())
            self.assertEqual(json.loads((first / "receipt.json").read_text())["result"], "failed")
            with self.assertRaises(QualificationError):
                ledger.record(1, receipt())
            with self.assertRaises(QualificationError):
                QualificationLedger(root, "cohort-a", "reuse").record(1, receipt("fresh"))
            self.assertEqual((root / "cohorts" / "cohort-a" / "fresh" / "1").stat().st_mode & 0o777, 0o700)

    def test_ledger_rejects_symlinked_private_components(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw) / "ledger"
            root.mkdir(mode=0o700)
            outside = Path(raw) / "outside"
            outside.mkdir(mode=0o700)
            (root / "cohorts").symlink_to(outside, target_is_directory=True)
            with self.assertRaises(QualificationError):
                QualificationLedger(root, "cohort-a", "fresh")

