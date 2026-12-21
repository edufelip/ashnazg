import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.aglose_apksim_experiment import (
    SOURCE_COMMIT,
    AgloseExperimentError,
    build_command,
    experiment_descriptor,
    fixture_identity,
    pair_receipts,
    run_experiment,
)


def make_apk(path: Path, package: str = "dev.ashnazg.fixture") -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("AndroidManifest.xml", f'<manifest package="{package}"/>')
        archive.writestr("classes.dex", b"dex")
    return path


class AgloseExperimentTests(unittest.TestCase):
    def test_receipt_marks_aglose_as_experiment_only(self):
        with tempfile.TemporaryDirectory() as directory:
            receipt = run_experiment(Path(directory), runner=lambda command: (0, "aglose-apksim 0.1\n"))
        self.assertEqual(receipt["status"], "passed")
        self.assertEqual(receipt["backend"], "aglose-apksim")
        self.assertFalse(receipt["production_route"])
        self.assertEqual(receipt["source_commit"], SOURCE_COMMIT)
        self.assertEqual(receipt["execution"], "synthetic")

    def test_fixture_identity_binds_package_and_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            apk = make_apk(Path(directory) / "fixture.apk")
            identity = fixture_identity(apk, expected_package="dev.ashnazg.fixture")
            self.assertEqual(identity["package"], "dev.ashnazg.fixture")
            self.assertEqual(len(identity["sha256"]), 64)
            with self.assertRaisesRegex(AgloseExperimentError, "package"):
                fixture_identity(apk, expected_package="com.other.app")

    def test_real_execution_is_blocked_without_explicit_authorization(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            source.mkdir()
            (source / "gradlew").write_text("#!/bin/sh\n")
            apk = make_apk(Path(directory) / "fixture.apk")
            receipt = run_experiment(Path(directory) / "out", source=source, fixture=apk)
        self.assertEqual(receipt["status"], "blocked")
        self.assertRegex(receipt["errors"][0], "source|authorized")

    def test_paired_bridge_rejects_mismatched_digest(self):
        common = {
            "status": "passed",
            "workload_id": "counter",
            "host": {"host_id": "host-1"},
            "fixture": {"sha256": "a" * 64, "package": "dev.ashnazg.fixture"},
        }
        other = {
            **common,
            "backend": "aglose-apksim",
            "fixture": {"sha256": "b" * 64, "package": "dev.ashnazg.fixture"},
        }
        bridge = pair_receipts(common, other)
        self.assertFalse(bridge["eligible"])
        self.assertIn("digest", " ".join(bridge["reasons"]))

    def test_receipt_is_written_as_private_json(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out"
            run_experiment(output, runner=lambda command: (0, '{"view_tree":{"package":"dev.ashnazg.fixture"}}'))
            parsed = json.loads((output / "experiment.json").read_text())
        self.assertEqual(parsed["returned_view_tree"]["package"], "dev.ashnazg.fixture")


if __name__ == "__main__":
    unittest.main()
