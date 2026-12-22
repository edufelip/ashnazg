import json
import runpy
import tempfile
import unittest
from pathlib import Path

from scripts.experience import contracts
from scripts.experience.contracts import read_json, validate_record, write_json_atomic


def identity(**overrides):
    value = {
        "run_id": "run-1", "manifest_sha256": "a" * 64, "case_id": "guest.home",
        "replica": 0, "attempt": 1, "worker_id": "worker-1", "session_id": "opaque",
        "generation": 1, "backend": "mock", "mode": "replay", "status": "passed",
        "assertions": [{"id": "ready", "status": "passed"}], "diagnostics": [],
    }
    value.update(overrides)
    return value


class ExperienceContractsTests(unittest.TestCase):
    def test_fixture_keys_work_without_the_exploration_package(self):
        # The isolated suite runner embeds contracts without the explorer.
        key = runpy.run_path(contracts.__file__)["resource_key"]
        self.assertEqual(key(17), 17)
        self.assertEqual(key("17"), "17")
        for invalid in (True, "*", "a" * 129):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                key(invalid)

    def test_validates_production_identity_and_relative_diagnostics(self):
        expected = identity(diagnostics=["logs/failure.log"])
        self.assertEqual(validate_record(expected), expected)

    def test_rejects_invalid_identity_and_evidence_statuses(self):
        for variant, pattern in (
            (identity(schema=True), "schema"),
            (identity(schema=1.0), "schema"),
            (identity(replica=True), "replica"),
            (identity(attempt=0), "attempt"),
            (identity(generation=0), "generation"),
            (identity(manifest_sha256="A" * 64), "manifest"),
            (identity(diagnostics=["/tmp/secret"]), "relative"),
            (identity(diagnostics=["logs/../secret"]), "relative"),
            (identity(assertions=[{"id": "x", "status": "unknown"}]), "assertion"),
        ):
            with self.subTest(variant=variant):
                with self.assertRaisesRegex(ValueError, pattern):
                    validate_record(variant)

    def test_passed_record_requires_complete_passing_assertions(self):
        with self.assertRaisesRegex(ValueError, "assertions"):
            validate_record(identity(assertions=[]))
        with self.assertRaisesRegex(ValueError, "passed"):
            validate_record(identity(assertions=[{"id": "ready", "status": "failed"}]))

    def test_atomic_write_keeps_previous_snapshot_when_serialization_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            write_json_atomic(path, {"version": 1})
            class Unserializable:
                pass
            with self.assertRaises(TypeError):
                write_json_atomic(path, {"bad": Unserializable()})
            self.assertEqual(read_json(path), {"version": 1})

    def test_read_json_rejects_malformed_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.json"
            path.write_text("{", encoding="utf-8")
            with self.assertRaises(ValueError):
                read_json(path)
