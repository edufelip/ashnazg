import plistlib
import tempfile
import unittest
from pathlib import Path

from scripts.experience.readiness import verify_app_and_ready


def make_fixture_app(tmp_path):
    app = tmp_path / "Fixture.app"
    app.mkdir(parents=True)
    (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.example.fixture"}))
    return app


class ReadinessTests(unittest.TestCase):
    def test_truthy_strings_and_boolean_generation_are_not_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            app = make_fixture_app(Path(directory))
            tree = {"schema": 1, "nodes": [{"testId": "home", "visible": True, "enabled": True}]}
            for fields in (dict(app_launch_ok="false"), dict(backend_ready=1),
                           dict(expected_generation=1, observed_generation=True)):
                with self.assertRaises(ValueError):
                    verify_app_and_ready(app, expected_bundle="com.example.fixture", tree=tree,
                                         ready_target={"testId": "home"}, **fields)

    def test_ready_requires_trusted_bundle_and_flow_target(self):
        with tempfile.TemporaryDirectory() as directory:
            app = make_fixture_app(Path(directory))
            tree = {"schema": 1, "nodes": [{"testId": "home-feed", "visible": True, "enabled": True}]}
            result = verify_app_and_ready(app, expected_bundle="com.example.fixture", tree=tree,
                                          ready_target={"testId": "home-feed"})
            self.assertEqual(result["bundle_id"], "com.example.fixture")
            self.assertTrue(result["ready"])
            self.assertRegex(result["plist_sha256"], r"^[0-9a-f]{64}$")

    def test_ready_refuses_missing_or_ambiguous_target(self):
        with tempfile.TemporaryDirectory() as directory:
            app = make_fixture_app(Path(directory))
            tree = {"schema": 1, "nodes": [{"testId": "home-feed", "visible": True},
                                             {"testId": "home-feed", "visible": True}]}
            with self.assertRaisesRegex(ValueError, "exactly one"):
                verify_app_and_ready(app, expected_bundle="com.example.fixture", tree=tree,
                                     ready_target={"testId": "home-feed"})

    def test_ready_refuses_symlink_bundle_and_bundle_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = make_fixture_app(root)
            alias = root / "Alias.app"
            alias.symlink_to(app, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "trusted"):
                verify_app_and_ready(alias, expected_bundle="com.example.fixture",
                                     tree={"schema": 1, "nodes": []}, ready_target={"testId": "x"})
            with self.assertRaisesRegex(ValueError, "identifier"):
                verify_app_and_ready(app, expected_bundle="com.other.fixture",
                                     tree={"schema": 1, "nodes": []}, ready_target={"testId": "x"})

