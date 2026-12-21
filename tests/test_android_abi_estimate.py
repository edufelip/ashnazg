import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.android_abi_estimate import estimate, verify_single_abi_output


def make_apk(path: Path, abis=("arm64-v8a", "x86", "x86_64", "armeabi-v7a"), libs_per_abi=2):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("AndroidManifest.xml", b"manifest")
        archive.writestr("resources.arsc", b"resources")
        for abi in abis:
            for index in range(libs_per_abi):
                archive.writestr(f"lib/{abi}/lib{index}.so", (abi.encode() + bytes([index])) * 4)
    return path


class AbiEstimateTests(unittest.TestCase):
    def test_four_abi_fixture_reports_arm64_estimate(self):
        with tempfile.TemporaryDirectory() as directory:
            apk = make_apk(Path(directory) / "universal.apk")
            report = estimate(apk)
        self.assertEqual(report["abi_count"], 4)
        self.assertEqual(set(report["libs_per_abi"].values()), {2})
        self.assertEqual(set(report["estimated_bytes_by_abi"]), set(report["abis"]))
        self.assertEqual(report["comparison_status"], "estimate_only")
        self.assertFalse(report["native_cap_is_proof"])
        self.assertIsNotNone(report["arm64_estimate_bytes"])

    def test_missing_arm64_is_explicitly_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            apk = make_apk(Path(directory) / "x86.apk", ("x86",))
            report = estimate(apk)
        self.assertIsNone(report["arm64_estimate_bytes"])

    def test_single_abi_verification_rejects_another_abi(self):
        with tempfile.TemporaryDirectory() as directory:
            original = make_apk(Path(directory) / "universal.apk")
            single = make_apk(Path(directory) / "single.apk", ("arm64-v8a",))
            report = estimate(original)
            result = verify_single_abi_output(single, "arm64-v8a", report)
        self.assertEqual(result["status"], "verified_output")
        self.assertEqual(result["abi"], "arm64-v8a")
        self.assertFalse(result["within_native_limit"] is None)


if __name__ == "__main__":
    unittest.main()
