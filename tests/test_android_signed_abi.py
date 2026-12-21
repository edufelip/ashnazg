import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from scripts.android_signed_abi import compare, AbiEstimateError


class SignedAbiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "base.apk"
        self.single = self.root / "one.apk"
        self.apk(self.source, ("x86_64", "arm64-v8a"))
        self.apk(self.single, ("x86_64",))
        self.digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.identity = {"version_name": "1.0", "version_code": 1, "package": "dev.fixture"}
        self.signer = "c" * 64
        self.signatures = []

    def apk(self, path, abis, library="libthing.so"):
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("AndroidManifest.xml", b"test fixture")
            for abi in abis:
                archive.writestr(f"lib/{abi}/{library}", b"data")

    def output(self, command):
        path = Path(command[-1])
        if command[1] == "verify":
            self.assertEqual(command[2], "--print-certs")
            self.signatures.append(path)
            signer = self.signer if path == self.single else "c" * 64
            return f"Signer #1 certificate SHA-256 digest: {signer}\n"
        self.assertEqual(command[1:3], ["apk-doctor", "--json"])
        identity = dict(version_name="1.0", version_code=1, package="dev.fixture")
        if path == self.single:
            identity.update(self.identity)
        return json.dumps(dict(identity, sha256=hashlib.sha256(path.read_bytes()).hexdigest(), execution="offline"))

    def check(self, fn=None):
        with patch("scripts.android_signed_abi._output", side_effect=fn or self.output):
            return compare(self.source, self.single, original_sha256=self.digest, abi="x86_64",
                           ashnazg=Path("/ashnazg"), apksigner=Path("/apksigner"))

    def test_signed_size_is_an_artifact_observation(self):
        proof = self.check()
        self.assertEqual(self.signatures, [self.source, self.single])
        self.assertEqual(proof["signed_bytes"], self.single.stat().st_size)
        self.assertEqual(proof["difference_bytes"], proof["signed_bytes"] - proof["estimate_bytes"])
        self.assertFalse(proof["runtime_qualified"])

    def test_pinning_and_exact_native_inventory(self):
        self.apk(self.single, ("x86_64",), "libother.so")
        with self.assertRaisesRegex(AbiEstimateError, "inventory"):
            self.check()
        self.digest = "a" * 64
        with self.assertRaisesRegex(AbiEstimateError, "supplied digest"):
            self.check()

    def test_extra_abi_fails(self):
        self.apk(self.single, ("x86_64", "x86"))
        with self.assertRaisesRegex(AbiEstimateError, "another ABI"):
            self.check()

    def test_missing_and_mismatched_certificates(self):
        for signer in ("", "d" * 64, "z" * 64):
            self.signer = signer
            with self.subTest(signer=signer), self.assertRaises(AbiEstimateError):
                self.check()

    def test_package_version_are_mandatory(self):
        for key, value in (("package", "different"), ("version_code", 2),
                           ("version_name", None), ("version_code", True)):
            with self.subTest(key=key), patch.dict(self.identity, {key: value}), self.assertRaises(AbiEstimateError):
                self.check()

    def test_changed_artifact_between_tools_invalidates_receipt(self):
        def replace_file(command):
            out = self.output(command)
            if command[1] == "verify" and Path(command[-1]) == self.single:
                with zipfile.ZipFile(self.source, "a") as archive:
                    archive.writestr("res/late", b"new")
            return out
        with self.assertRaisesRegex(AbiEstimateError, "changed during verification"):
            self.check(replace_file)
