#!/usr/bin/env python3
"""Verify that a Meer.app bundle is an arm64 iOS Simulator build.

Usage:
    python3 research/x86sim/verify_app.py <path-to-Meer.app>

Stdlib only. Prints one JSON report to stdout.
Exit status: 0 = valid, 1 = invalid, 2 = usage error.

A Mach-O binary (thin or universal) is accepted only when it contains an arm64
slice whose LC_BUILD_VERSION platform is 7 (IOSSIMULATOR). Rejected:
  - device-only builds (platform 2, iOS) and other non-simulator platforms;
  - binaries with no arm64 slice (x86_64-only, i386, armv7, ...);
  - arm64 slices without LC_BUILD_VERSION (legacy LC_VERSION_MIN_* load commands
    cannot identify the simulator);
  - malformed, truncated or non-Mach-O files, and missing executables.

Checked binaries: the main executable (Info.plist CFBundleExecutable), each
Frameworks/<Name>.framework binary, and each Frameworks/*.dylib.
"""

from __future__ import annotations

import argparse
import json
import mmap
import os
import plistlib
import struct
import sys
from pathlib import Path
from typing import Any

MH_MAGIC = 0xFEEDFACE  # 32-bit thin Mach-O, little-endian
MH_MAGIC_64 = 0xFEEDFACF  # 64-bit thin Mach-O, little-endian
FAT_MAGIC = 0xCAFEBABE  # universal binary, big-endian header
FAT_MAGIC_64 = 0xCAFEBABF  # universal binary with 64-bit slice offsets
LC_BUILD_VERSION = 0x32

CPU_TYPE_X86 = 0x00000007
CPU_TYPE_ARM = 0x0000000C
CPU_TYPE_X86_64 = 0x01000007
CPU_TYPE_ARM64 = 0x0100000C
CPU_TYPE_ARM64_32 = 0x0200000C
ARCH_NAMES = {
    CPU_TYPE_X86: "i386",
    CPU_TYPE_ARM: "arm",
    CPU_TYPE_X86_64: "x86_64",
    CPU_TYPE_ARM64: "arm64",
    CPU_TYPE_ARM64_32: "arm64_32",
}

PLATFORM_IOS = 2
PLATFORM_IOS_SIMULATOR = 7
PLATFORM_NAMES = {
    1: "macOS",
    2: "iOS",
    3: "tvOS",
    4: "watchOS",
    5: "bridgeOS",
    6: "Mac Catalyst",
    7: "iOS Simulator",
    8: "tvOS Simulator",
    9: "watchOS Simulator",
    10: "DriverKit",
    11: "visionOS",
    12: "visionOS Simulator",
}

MAX_FAT_ARCHS = 32


class MachOError(ValueError):
    """The file is not a well-formed Mach-O or universal binary."""


def _platform_name(platform: int) -> str:
    return PLATFORM_NAMES.get(platform, f"unknown({platform})")


def _version(encoded: int) -> str:
    """Decode a Mach-O version word (xxxx.yy.zz packed as nibbles-by-byte)."""
    return f"{encoded >> 16}.{(encoded >> 8) & 0xFF}.{encoded & 0xFF}"


def _parse_thin(data: Any, offset: int, size: int) -> dict[str, Any]:
    """Parse one thin Mach-O located at [offset, offset+size) in data."""
    end = offset + size
    if offset < 0 or size < 4 or end > len(data):
        raise MachOError(f"slice at offset {offset} (size {size}) lies outside the file")
    (magic,) = struct.unpack_from("<I", data, offset)
    if magic == MH_MAGIC_64:
        header_size = 32
    elif magic == MH_MAGIC:
        header_size = 28
    else:
        raise MachOError(f"unrecognised Mach-O magic 0x{magic:08x} at offset {offset}")
    if offset + header_size > end:
        raise MachOError(f"truncated Mach-O header at offset {offset}")

    cputype, cpusubtype, _filetype, ncmds, sizeofcmds = struct.unpack_from(
        "<IIIII", data, offset + 4
    )
    cmd_start = offset + header_size
    cmd_end = cmd_start + sizeofcmds
    if cmd_end > end:
        raise MachOError("load commands extend past the end of the file")

    build_versions: list[tuple[int, int, int]] = []
    cursor = cmd_start
    for _ in range(ncmds):
        if cursor + 8 > cmd_end:
            raise MachOError("load command header extends past the load command area")
        cmd, cmdsize = struct.unpack_from("<II", data, cursor)
        if cmdsize < 8 or cursor + cmdsize > cmd_end:
            raise MachOError(f"malformed load command (cmd 0x{cmd:x}, size {cmdsize})")
        if cmd == LC_BUILD_VERSION:
            if cmdsize < 24:
                raise MachOError("LC_BUILD_VERSION command is too small")
            platform, minos, sdk = struct.unpack_from("<III", data, cursor + 8)
            build_versions.append((platform, minos, sdk))
        cursor += cmdsize

    platforms = sorted({platform for platform, _, _ in build_versions})
    first = build_versions[0] if build_versions else None
    single = platforms[0] if len(platforms) == 1 else None
    return {
        "architecture": ARCH_NAMES.get(cputype, f"unknown_0x{cputype:08x}"),
        "cputype": f"0x{cputype:08x}",
        "cpusubtype": cpusubtype,
        "bits": 64 if header_size == 32 else 32,
        "file_offset": offset,
        "size": size,
        "platform": single,
        "platform_name": _platform_name(single) if single is not None else None,
        "platforms_seen": platforms,
        "minos": _version(first[1]) if first else None,
        "sdk": _version(first[2]) if first else None,
    }


def _parse_fat(data: Any, magic: int) -> list[dict[str, Any]]:
    """Parse the slice table of a universal binary."""
    if len(data) < 8:
        raise MachOError("universal header truncated")
    (nfat,) = struct.unpack_from(">I", data, 4)
    if not 1 <= nfat <= MAX_FAT_ARCHS:
        raise MachOError(f"implausible universal arch count {nfat}")
    wide = magic == FAT_MAGIC_64
    entry_size = 32 if wide else 20
    if 8 + nfat * entry_size > len(data):
        raise MachOError("universal header extends past the end of the file")

    slices = []
    for index in range(nfat):
        base = 8 + index * entry_size
        if wide:
            _cpu, _sub, offset, size, _align, _reserved = struct.unpack_from(
                ">iiQQII", data, base
            )
        else:
            _cpu, _sub, offset, size, _align = struct.unpack_from(">iiIII", data, base)
        slices.append(_parse_thin(data, offset, size))
    return slices


def inspect_binary(path: Path) -> dict[str, Any]:
    """Return format, per-slice evidence and errors for one Mach-O file."""
    report: dict[str, Any] = {
        "format": None,
        "architectures": [],
        "slices": [],
        "errors": [],
    }
    errors: list[str] = report["errors"]

    if not path.is_file():
        errors.append("file not found or not a regular file")
        return report
    size = path.stat().st_size
    if size < 8:
        errors.append(f"file too small to be a Mach-O binary ({size} bytes)")
        return report

    try:
        with path.open("rb") as handle, mmap.mmap(
            handle.fileno(), 0, access=mmap.ACCESS_READ
        ) as data:
            (magic_le,) = struct.unpack_from("<I", data, 0)
            (magic_be,) = struct.unpack_from(">I", data, 0)
            if magic_be in (FAT_MAGIC, FAT_MAGIC_64):
                report["format"] = "universal"
                slices = _parse_fat(data, magic_be)
            elif magic_le in (MH_MAGIC, MH_MAGIC_64):
                report["format"] = "thin"
                slices = [_parse_thin(data, 0, size)]
            else:
                raise MachOError(
                    f"not a Mach-O or universal binary (magic 0x{magic_le:08x})"
                )
    except (OSError, ValueError) as exc:  # MachOError and mmap failures both land here
        errors.append(str(exc))
        return report

    report["slices"] = slices
    report["architectures"] = sorted({s["architecture"] for s in slices})

    arm64 = [s for s in slices if s["architecture"] == "arm64"]
    if not arm64:
        errors.append(
            "no arm64 slice (found: "
            + ", ".join(report["architectures"])
            + "); x86-only and other non-arm64 binaries are rejected"
        )
    for slice_info in arm64:
        label = f"arm64 slice at offset {slice_info['file_offset']}"
        seen = slice_info["platforms_seen"]
        if not seen:
            errors.append(f"{label} has no LC_BUILD_VERSION; simulator platform unverifiable")
        elif len(seen) > 1:
            errors.append(f"{label} has conflicting LC_BUILD_VERSION platforms {seen}")
        elif slice_info["platform"] == PLATFORM_IOS:
            errors.append(
                f"{label} is device-only (platform 2, iOS); expected iOS Simulator (platform 7)"
            )
        elif slice_info["platform"] != PLATFORM_IOS_SIMULATOR:
            errors.append(
                f"{label} is platform {slice_info['platform']} ({slice_info['platform_name']}); "
                "expected iOS Simulator (platform 7)"
            )
    return report


def _load_plist(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Return (dict, None) on success, (None, 'missing') or (None, reason)."""
    try:
        with path.open("rb") as handle:
            value = plistlib.load(handle)
    except FileNotFoundError:
        return None, "missing"
    except Exception as exc:  # plistlib raises several parser-specific exception types
        return None, f"malformed property list ({type(exc).__name__}: {exc})"
    if not isinstance(value, dict):
        return None, "property list root is not a dictionary"
    return value, None


def _plain_name(value: Any) -> bool:
    """A bundle-relative file name: no separators, no traversal."""
    return (
        isinstance(value, str)
        and value not in ("", ".", "..")
        and "/" not in value
        and "\\" not in value
        and "\x00" not in value
    )


def _binary_entry(app: Path, rel_path: str, kind: str) -> dict[str, Any]:
    report = inspect_binary(app / rel_path)
    return {
        "kind": kind,
        "path": rel_path,
        "format": report["format"],
        "architectures": report["architectures"],
        "slices": report["slices"],
        "valid": not report["errors"],
        "errors": report["errors"],
    }


def verify_app(app: Path) -> dict[str, Any]:
    """Verify an app bundle. Collects every error rather than stopping early."""
    report: dict[str, Any] = {
        "valid": False,
        "app": str(app),
        "bundle_id": None,
        "executable": None,
        "embedded": [],
        "errors": [],
    }
    errors: list[str] = report["errors"]

    if not app.is_dir():
        errors.append(f"not an app bundle directory: {app}")
        return report

    info, info_error = _load_plist(app / "Info.plist")
    if info_error:
        errors.append(f"Info.plist: {info_error}")
    if info is not None:
        bundle_id = info.get("CFBundleIdentifier")
        if isinstance(bundle_id, str) and bundle_id.strip():
            report["bundle_id"] = bundle_id
        else:
            errors.append("Info.plist: CFBundleIdentifier missing or empty")

    exe_name = info.get("CFBundleExecutable") if info is not None else None
    if info is not None and not _plain_name(exe_name):
        errors.append("Info.plist: CFBundleExecutable missing or not a plain file name")
    if _plain_name(exe_name):
        executable = _binary_entry(app, exe_name, "executable")
        errors.extend(f"{exe_name}: {msg}" for msg in executable["errors"])
        report["executable"] = executable

    frameworks_dir = app / "Frameworks"
    if frameworks_dir.is_dir():
        for child in sorted(frameworks_dir.iterdir()):
            rel = child.relative_to(app).as_posix()
            if child.is_dir() and child.suffix == ".framework":
                fw_info, fw_error = _load_plist(child / "Info.plist")
                binary_name = child.stem
                fw_bundle_id = None
                if fw_error == "missing":
                    pass  # Info.plist is optional for a framework binary lookup
                elif fw_error:
                    errors.append(f"{rel}/Info.plist: {fw_error}")
                else:
                    if _plain_name(fw_info.get("CFBundleExecutable")):
                        binary_name = fw_info["CFBundleExecutable"]
                    fw_bundle_id = fw_info.get("CFBundleIdentifier")
                entry = _binary_entry(app, f"{rel}/{binary_name}", "framework")
                entry["bundle_id"] = fw_bundle_id
                report["embedded"].append(entry)
                errors.extend(f"{entry['path']}: {msg}" for msg in entry["errors"])
            elif child.is_file() and child.suffix == ".dylib":
                entry = _binary_entry(app, rel, "dylib")
                report["embedded"].append(entry)
                errors.extend(f"{entry['path']}: {msg}" for msg in entry["errors"])

    report["valid"] = not errors
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify a Meer.app bundle is an arm64 iOS Simulator build. Prints JSON."
    )
    parser.add_argument("app", help="path to the Meer.app bundle")
    args = parser.parse_args(argv)
    report = verify_app(Path(os.path.abspath(args.app)))
    json.dump(report, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
