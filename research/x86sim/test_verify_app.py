#!/usr/bin/env python3
"""Fixture tests for verify_app.py. Synthetic Mach-O and bundle fixtures only.

Run from the repository root:
    python3 -m unittest discover -s research/x86sim -p test_verify_app.py
"""

import json
import plistlib
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import verify_app as va

SCRIPT = Path(__file__).resolve().parent / "verify_app.py"

ARM64 = 0x0100000C
X86_64 = 0x01000007
ARM = 0x0000000C
PLATFORM_MACOS = 1
PLATFORM_IOS = 2
PLATFORM_IOS_SIM = 7


def _enc(version):
    major, minor, patch = version
    return (major << 16) | (minor << 8) | patch


def lc_build_version(platform, minos=(17, 0, 0), sdk=(18, 0, 0)):
    return struct.pack("<IIIIII", 0x32, 24, platform, _enc(minos), _enc(sdk), 0)


def lc_version_min_iphoneos(minos=(16, 0, 0), sdk=(17, 0, 0)):
    return struct.pack("<IIII", 0x25, 16, _enc(minos), _enc(sdk))


def macho(cputype=ARM64, cmds=None, *, magic=0xFEEDFACF, ncmds=None,
          sizeofcmds=None, body=b"\x00" * 64):
    """Build a thin Mach-O. Defaults to a 64-bit arm64 iOS Simulator binary."""
    if cmds is None:
        cmds = [lc_build_version(PLATFORM_IOS_SIM)]
    blob = b"".join(cmds)
    count = len(cmds) if ncmds is None else ncmds
    size = len(blob) if sizeofcmds is None else sizeofcmds
    if magic == 0xFEEDFACE:
        header = struct.pack("<IIIIIII", magic, cputype, 0, 2, count, size, 0)
    else:
        header = struct.pack("<IIIIIIII", magic, cputype, 0, 2, count, size, 0, 0)
    return header + blob + body


def fat(slices, *, wide=False, magic=None):
    """Build a universal binary from (cputype, thin_bytes) pairs."""
    align = 0x4000
    if magic is None:
        magic = 0xCAFEBABF if wide else 0xCAFEBABE
    header = struct.pack(">II", magic, len(slices))
    table = b""
    body = b""
    offset = align
    for cputype, blob in slices:
        if wide:
            table += struct.pack(">iiQQII", cputype, 0, offset, len(blob), 14, 0)
        else:
            table += struct.pack(">iiIII", cputype, 0, offset, len(blob), 14)
        padded = blob + b"\x00" * (-len(blob) % align)
        body += padded
        offset += len(padded)
    prelude = header + table
    return prelude + b"\x00" * (align - len(prelude)) + body


DEFAULT_INFO = {"CFBundleIdentifier": "com.example.meer", "CFBundleExecutable": "Meer"}


def make_app(root, *, info=DEFAULT_INFO, raw_info=None, exe_name="Meer",
             exe=None, frameworks=(), dylibs=()):
    """Create Meer.app under root. frameworks: (name, binary or None) pairs."""
    app = root / "Meer.app"
    app.mkdir(parents=True)
    if raw_info is not None:
        (app / "Info.plist").write_bytes(raw_info)
    elif info is not None:
        (app / "Info.plist").write_bytes(plistlib.dumps(info))
    if exe is None:
        exe = macho()
    if exe is not False:
        (app / exe_name).write_bytes(exe)
    if frameworks or dylibs:
        (app / "Frameworks").mkdir()
    for name, binary in frameworks:
        fw = app / "Frameworks" / f"{name}.framework"
        fw.mkdir()
        (fw / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleIdentifier": f"com.example.{name}",
                            "CFBundleExecutable": name})
        )
        if binary is not None:
            (fw / name).write_bytes(binary)
    for name, binary in dylibs:
        (app / "Frameworks" / name).write_bytes(binary)
    return app


class _TempDirTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def inspect(self, data, name="binary"):
        path = self.root / name
        path.write_bytes(data)
        return va.inspect_binary(path)


class ThinBinaryTests(_TempDirTest):
    def test_arm64_simulator_thin_is_valid(self):
        report = self.inspect(macho())
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["format"], "thin")
        self.assertEqual(report["architectures"], ["arm64"])
        slice_info = report["slices"][0]
        self.assertEqual(slice_info["platform"], PLATFORM_IOS_SIM)
        self.assertEqual(slice_info["platform_name"], "iOS Simulator")
        self.assertEqual(slice_info["minos"], "17.0.0")
        self.assertEqual(slice_info["sdk"], "18.0.0")

    def test_device_only_arm64_is_rejected(self):
        report = self.inspect(macho(cmds=[lc_build_version(PLATFORM_IOS)]))
        self.assertEqual(report["slices"][0]["platform"], PLATFORM_IOS)
        self.assertTrue(any("device-only" in e for e in report["errors"]), report["errors"])

    def test_macos_platform_arm64_is_rejected(self):
        report = self.inspect(macho(cmds=[lc_build_version(PLATFORM_MACOS)]))
        self.assertTrue(any("platform 1" in e for e in report["errors"]), report["errors"])

    def test_x86_64_simulator_is_rejected_as_x86_only(self):
        report = self.inspect(macho(cputype=X86_64))
        self.assertEqual(report["architectures"], ["x86_64"])
        self.assertTrue(
            any("no arm64 slice (found: x86_64)" in e for e in report["errors"]),
            report["errors"],
        )

    def test_arm64_without_build_version_is_rejected(self):
        report = self.inspect(macho(cmds=[lc_version_min_iphoneos()]))
        self.assertTrue(
            any("no LC_BUILD_VERSION" in e for e in report["errors"]), report["errors"]
        )

    def test_conflicting_build_versions_are_rejected(self):
        cmds = [lc_build_version(PLATFORM_IOS_SIM), lc_build_version(PLATFORM_IOS)]
        report = self.inspect(macho(cmds=cmds))
        self.assertTrue(
            any("conflicting" in e for e in report["errors"]), report["errors"]
        )

    def test_32bit_arm_is_rejected_as_no_arm64(self):
        data = macho(cputype=ARM, cmds=[], magic=0xFEEDFACE)
        report = self.inspect(data)
        self.assertEqual(report["architectures"], ["arm"])
        self.assertTrue(any("no arm64 slice" in e for e in report["errors"]))

    def test_empty_file_is_malformed(self):
        report = self.inspect(b"")
        self.assertTrue(any("too small" in e for e in report["errors"]))

    def test_text_file_is_not_macho(self):
        report = self.inspect(b"#!/bin/sh\necho hi\n")
        self.assertTrue(any("not a Mach-O" in e for e in report["errors"]))

    def test_truncated_header_is_malformed(self):
        report = self.inspect(macho()[:20])
        self.assertTrue(any("truncated Mach-O header" in e for e in report["errors"]))

    def test_sizeofcmds_past_end_is_malformed(self):
        report = self.inspect(macho(sizeofcmds=10_000))
        self.assertTrue(
            any("extend past the end" in e for e in report["errors"]), report["errors"]
        )

    def test_zero_cmdsize_is_malformed(self):
        report = self.inspect(macho(cmds=[struct.pack("<II", 0x32, 0)]))
        self.assertTrue(any("malformed load command" in e for e in report["errors"]))

    def test_build_version_too_small_is_malformed(self):
        report = self.inspect(macho(cmds=[struct.pack("<IIII", 0x32, 16, PLATFORM_IOS_SIM, 0)]))
        self.assertTrue(any("too small" in e for e in report["errors"]), report["errors"])

    def test_ncmds_larger_than_commands_is_malformed(self):
        report = self.inspect(macho(ncmds=3))
        self.assertTrue(
            any("extends past the load command area" in e for e in report["errors"]),
            report["errors"],
        )

    def test_missing_path_reports_not_found(self):
        report = va.inspect_binary(self.root / "nope")
        self.assertEqual(report["errors"], ["file not found or not a regular file"])


class UniversalBinaryTests(_TempDirTest):
    def test_arm64_simulator_plus_x86_64_is_valid(self):
        data = fat([(X86_64, macho(X86_64, [lc_build_version(PLATFORM_IOS_SIM)])),
                    (ARM64, macho())])
        report = self.inspect(data)
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["format"], "universal")
        self.assertEqual(report["architectures"], ["arm64", "x86_64"])
        self.assertEqual(len(report["slices"]), 2)

    def test_arm64_simulator_with_x86_64_device_slice_is_valid(self):
        data = fat([(X86_64, macho(X86_64, [lc_build_version(PLATFORM_IOS)])),
                    (ARM64, macho())])
        report = self.inspect(data)
        self.assertEqual(report["errors"], [])

    def test_wide_universal_is_valid(self):
        data = fat([(ARM64, macho())], wide=True)
        report = self.inspect(data)
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["format"], "universal")

    def test_x86_64_simulator_only_universal_is_rejected(self):
        data = fat([(X86_64, macho(X86_64))])
        report = self.inspect(data)
        self.assertTrue(any("no arm64 slice" in e for e in report["errors"]))

    def test_arm64_device_plus_x86_64_simulator_is_rejected(self):
        data = fat([(X86_64, macho(X86_64)),
                    (ARM64, macho(cmds=[lc_build_version(PLATFORM_IOS)]))])
        report = self.inspect(data)
        self.assertTrue(any("device-only" in e for e in report["errors"]), report["errors"])

    def test_zero_slice_universal_is_malformed(self):
        report = self.inspect(struct.pack(">II", 0xCAFEBABE, 0))
        self.assertTrue(any("implausible" in e for e in report["errors"]))

    def test_slice_past_end_of_file_is_malformed(self):
        table = struct.pack(">iiIII", ARM64, 0, 0x100000, 64, 14)
        data = struct.pack(">II", 0xCAFEBABE, 1) + table
        report = self.inspect(data)
        self.assertTrue(any("outside the file" in e for e in report["errors"]))

    def test_truncated_universal_table_is_malformed(self):
        report = self.inspect(struct.pack(">II", 0xCAFEBABE, 3))
        self.assertTrue(any("extends past the end" in e for e in report["errors"]))


class AppBundleTests(_TempDirTest):
    def verify(self, app):
        return va.verify_app(app)

    def test_valid_app_with_framework_and_dylib(self):
        app = make_app(
            self.root,
            frameworks=[("Sentry", macho())],
            dylibs=[("libswiftCore.dylib", macho())],
        )
        report = self.verify(app)
        self.assertTrue(report["valid"], report["errors"])
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["bundle_id"], "com.example.meer")
        self.assertEqual(report["executable"]["path"], "Meer")
        self.assertEqual(report["executable"]["architectures"], ["arm64"])
        self.assertEqual(report["executable"]["slices"][0]["platform_name"], "iOS Simulator")
        kinds = {(e["kind"], e["path"]) for e in report["embedded"]}
        self.assertEqual(kinds, {("framework", "Frameworks/Sentry.framework/Sentry"),
                                 ("dylib", "Frameworks/libswiftCore.dylib")})
        self.assertTrue(all(e["valid"] for e in report["embedded"]))

    def test_universal_executable_app_is_valid(self):
        exe = fat([(X86_64, macho(X86_64)), (ARM64, macho())])
        report = self.verify(make_app(self.root, exe=exe))
        self.assertTrue(report["valid"], report["errors"])
        self.assertEqual(report["executable"]["format"], "universal")
        self.assertEqual(report["executable"]["architectures"], ["arm64", "x86_64"])

    def test_device_framework_invalidates_app(self):
        device = macho(cmds=[lc_build_version(PLATFORM_IOS)])
        app = make_app(self.root, frameworks=[("Foo", device)])
        report = self.verify(app)
        self.assertFalse(report["valid"])
        self.assertTrue(
            any(e.startswith("Frameworks/Foo.framework/Foo:") and "device-only" in e
                for e in report["errors"]),
            report["errors"],
        )
        foo = report["embedded"][0]
        self.assertFalse(foo["valid"])
        self.assertEqual(foo["slices"][0]["platform"], PLATFORM_IOS)

    def test_x86_only_dylib_invalidates_app(self):
        app = make_app(self.root, dylibs=[("libx.dylib", macho(X86_64))])
        report = self.verify(app)
        self.assertFalse(report["valid"])
        self.assertTrue(any("libx.dylib: no arm64 slice" in e for e in report["errors"]))

    def test_framework_without_binary_is_rejected(self):
        app = make_app(self.root, frameworks=[("Bar", None)])
        report = self.verify(app)
        self.assertFalse(report["valid"])
        self.assertIn("Frameworks/Bar.framework/Bar: file not found or not a regular file",
                      report["errors"])

    def test_missing_executable_is_rejected(self):
        report = self.verify(make_app(self.root, exe=False))
        self.assertFalse(report["valid"])
        self.assertIn("Meer: file not found or not a regular file", report["errors"])

    def test_malformed_executable_is_rejected(self):
        report = self.verify(make_app(self.root, exe=b"\x00" * 16))
        self.assertFalse(report["valid"])
        self.assertTrue(any(e.startswith("Meer: not a Mach-O") for e in report["errors"]))

    def test_missing_info_plist_is_rejected(self):
        app = make_app(self.root, info=None)
        report = self.verify(app)
        self.assertFalse(report["valid"])
        self.assertIn("Info.plist: missing", report["errors"])

    def test_malformed_info_plist_is_rejected(self):
        report = self.verify(make_app(self.root, raw_info=b"<plist><dict"))
        self.assertFalse(report["valid"])
        self.assertTrue(any("malformed property list" in e for e in report["errors"]))

    def test_missing_bundle_id_is_rejected(self):
        info = {"CFBundleExecutable": "Meer"}
        report = self.verify(make_app(self.root, info=info))
        self.assertFalse(report["valid"])
        self.assertIsNone(report["bundle_id"])
        self.assertIn("Info.plist: CFBundleIdentifier missing or empty", report["errors"])

    def test_missing_executable_key_is_rejected(self):
        info = {"CFBundleIdentifier": "com.example.meer"}
        report = self.verify(make_app(self.root, info=info))
        self.assertFalse(report["valid"])
        self.assertIsNone(report["executable"])
        self.assertIn("Info.plist: CFBundleExecutable missing or not a plain file name",
                      report["errors"])

    def test_path_traversal_executable_name_is_rejected(self):
        info = {"CFBundleIdentifier": "com.example.meer", "CFBundleExecutable": "../evil"}
        report = self.verify(make_app(self.root, info=info))
        self.assertFalse(report["valid"])
        self.assertIsNone(report["executable"])

    def test_not_a_bundle_directory_is_rejected(self):
        plain = self.root / "Meer.app"
        plain.write_bytes(b"not a directory")
        report = self.verify(plain)
        self.assertFalse(report["valid"])
        self.assertTrue(any("not an app bundle directory" in e for e in report["errors"]))


class CommandLineTests(_TempDirTest):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_valid_app_exits_zero_with_json(self):
        app = make_app(self.root, frameworks=[("Sentry", macho())])
        result = self.run_cli(str(app))
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertIs(report["valid"], True)
        self.assertEqual(report["bundle_id"], "com.example.meer")
        self.assertEqual(report["errors"], [])
        self.assertIn("architectures", report["executable"])
        self.assertIn("slices", report["executable"])
        self.assertEqual(len(report["embedded"]), 1)

    def test_invalid_app_exits_one_with_errors(self):
        app = make_app(self.root, exe=macho(X86_64))
        result = self.run_cli(str(app))
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertIs(report["valid"], False)
        self.assertTrue(report["errors"])

    def test_missing_path_exits_one_with_json(self):
        result = self.run_cli(str(self.root / "Meer.app"))
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertIs(report["valid"], False)
        self.assertTrue(any("not an app bundle directory" in e for e in report["errors"]))

    def test_missing_argument_is_usage_error(self):
        result = self.run_cli()
        self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
