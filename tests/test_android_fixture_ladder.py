import hashlib
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.android_ladder import (
    LADDER,
    FakeBackend,
    LadderResult,
    ProjectRunnerOptions,
    apk_identity,
    pair_evidence,
    bridge_runner_receipt,
    project_runner_command,
    row_for,
    run_ladder,
)


def make_apk(path: Path, package: str) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("AndroidManifest.xml", f'<manifest package="{package}"/>')
        archive.writestr("classes.dex", b"dex")
    return path


class LadderTests(unittest.TestCase):
    def test_ladder_preserves_framework_order_and_journey(self):
        receipt = run_ladder(LADDER, backend=FakeBackend())
        self.assertEqual(receipt["frameworks"], [name for name, _ in LADDER])
        self.assertEqual(receipt["journey"], ["mock_login", "search", "home"])
        self.assertTrue(all(row["status"] in {"passed", "blocked", "failed"} for row in receipt["rows"]))

    def test_real_fixture_package_and_digest_are_recorded(self):
        with tempfile.TemporaryDirectory() as directory:
            apk = make_apk(Path(directory) / "native.apk", "dev.ashnazg.fixture")
            identity = apk_identity(apk, expected_package="dev.ashnazg.fixture")
            row = row_for(
                "native",
                apk,
                LadderResult("passed", ("mock_login",), evidence={"package": identity["package"]}),
            )
        self.assertEqual(row["package"], "dev.ashnazg.fixture")
        self.assertEqual(len(row["apk_sha256"]), 64)
        self.assertIn("snapshot_ids", row)
        self.assertIn("cleanup", row)

    def test_package_mismatch_blocks_before_backend(self):
        class CountingBackend(FakeBackend):
            calls = 0

            def run(self, *args, **kwargs):
                self.calls += 1
                return super().run(*args, **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_apk(root / "native.apk", "com.wrong.app")
            backend = CountingBackend()
            receipt = run_ladder((("native", "native.apk"),), root=root, backend=backend)
        self.assertEqual(receipt["rows"][0]["status"], "blocked")
        self.assertEqual(backend.calls, 0)
        self.assertEqual(receipt["rows"][0]["first_failure"], "input")

    def test_first_failed_stage_blocks_later_stages(self):
        row = row_for("native", Path("missing.apk"), LadderResult("failed", (), "input"))
        self.assertEqual(row["stages"]["input"], "failed")
        self.assertTrue(all(row["stages"][stage] == "blocked" for stage in ("screenshot", "journey")))

    def test_explicit_meer_path_is_required_to_exist(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(FileNotFoundError):
                run_ladder(LADDER, root=directory, meer_apk=Path(directory) / "missing-meer.apk")

    def test_paired_bridge_rejects_changed_apk(self):
        common = {"status": "passed", "workload_id": "w", "host": {"host_id": "h"},
                  "apk_sha256": "a" * 64, "package": "dev.ashnazg.fixture"}
        candidate = {**common, "apk_sha256": "b" * 64}
        result = pair_evidence(common, candidate)
        self.assertFalse(result["eligible"])
        self.assertIn("digest", " ".join(result["reasons"]))

    def test_project_runner_options_match_existing_entry_points(self):
        options = ProjectRunnerOptions(root=Path("."), test_runner="integration")
        command = project_runner_command(options, framework="compose", apk=Path("compose.apk"))
        self.assertIn("integration.py", command[1])
        self.assertIn("--framework-fixtures", command)
        benchmark = ProjectRunnerOptions(
            root=Path("."), test_runner="benchmark", binary=Path("ashnazg"),
            agent=Path("agent.apk"), fixture=Path("fixture.apk"),
            emulator=Path("emulator"), avd_template=Path("template"),
            binder_bootstrap=Path("binder"),
        )
        argv = project_runner_command(benchmark, framework="native", apk=Path("fixture.apk"))
        self.assertIn("--avd-template", argv)
        self.assertIn("--binder-bootstrap", argv)

    def test_runner_receipt_bridge_requires_selected_fixture_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            apk = make_apk(Path(directory) / "native.apk", "dev.ashnazg.fixture")
            good = bridge_runner_receipt(
                "native",
                apk,
                {"status": "passed", "manifest": {"artifacts": {"fixture": {"sha256": hashlib.sha256(
                    apk.read_bytes()
                ).hexdigest()}}}},
                host_id="host-1",
                workload_id="w",
                backend_id="reference",
            )
            bad = bridge_runner_receipt(
                "native",
                apk,
                {"status": "passed"},
                host_id="host-1",
                workload_id="w",
                backend_id="reference",
            )
        self.assertEqual(good["status"], "passed")
        self.assertEqual(bad["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
