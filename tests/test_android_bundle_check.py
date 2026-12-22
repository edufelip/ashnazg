import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.android_bundle_check import BundleCheckError, check_bundle


def make_apk(path: Path, members: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, value in members.items():
            archive.writestr(name, value)
    return path


class BundleCheckTests(unittest.TestCase):
    def test_bundle_check_rejects_missing_or_empty_real_bundle(self):
        with tempfile.TemporaryDirectory() as directory:
            apk = make_apk(Path(directory) / "app.apk", {"assets/index.android.bundle": b""})
            with self.assertRaisesRegex(BundleCheckError, "empty bundle"):
                check_bundle(apk, expected="hermes")

    def test_bundle_check_reports_hashed_hermes_and_native_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            apk = make_apk(
                Path(directory) / "app.apk",
                {
                    "assets/index.android.bundle": b"function main(){}",
                    "lib/arm64-v8a/libhermes.so": b"hermes",
                },
            )
            report = check_bundle(apk, expected="hermes")
        self.assertEqual(report["bundle_kind"], "hermes")
        self.assertEqual(report["status"], "passed")
        self.assertTrue(report["entries"][0]["sha256"])
        self.assertEqual(report["abis"], ["arm64-v8a"])

    def test_metro_requires_bundle_hash_and_package_from_the_same_apk(self):
        import hashlib
        with tempfile.TemporaryDirectory() as directory:
            apk = make_apk(Path(directory) / "app.apk", {
                "AndroidManifest.xml": b"unrelated=com.example.test",
                "assets/index.android.bundle": b"app"})
            with self.assertRaisesRegex(BundleCheckError, "Metro bundle identity"):
                check_bundle(apk, "metro", metro_receipt={"status": "ready"})
            report = dict(schema_version=1, package="com.example.test", abis=[],
                          bytes=apk.stat().st_size, sha256=hashlib.sha256(apk.read_bytes()).hexdigest())
            receipt = dict(status="ready", bundle_sha256=hashlib.sha256(b"app").hexdigest())
            for bad in (None, dict(report, sha256="0"*64), dict(report, package="other")):
                with self.assertRaisesRegex(BundleCheckError, "unexpected package"):
                    check_bundle(apk, "metro", expected_package="com.example.test",
                                 doctor_report=bad, metro_receipt=receipt)
            ok = check_bundle(apk, "metro", expected_package="com.example.test",
                              doctor_report=report, metro_receipt=receipt)
            self.assertEqual(ok["status"], "passed")

    def test_bundle_check_marks_missing_metro_identity_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            apk = make_apk(Path(directory) / "app.apk", {"assets/index.android.bundle": b"bundle"})
            with self.assertRaisesRegex(BundleCheckError, "Metro readiness"):
                check_bundle(apk, expected="metro", metro_receipt=None)

    def test_bundle_check_rejects_unexpected_package_when_manifest_is_available(self):
        with tempfile.TemporaryDirectory() as directory:
            apk = make_apk(
                Path(directory) / "app.apk",
                {
                    "AndroidManifest.xml": b"package=com.example.real",
                    "assets/index.android.bundle": b"bundle",
                },
            )
            with self.assertRaisesRegex(BundleCheckError, "unexpected package"):
                check_bundle(apk, expected="js", expected_package="com.example.other")


if __name__ == "__main__":
    unittest.main()
