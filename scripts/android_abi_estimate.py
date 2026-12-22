"""Offline, estimate-only APK size accounting by native ABI.

This module reads ZIP central-directory metadata and never extracts or runs an
APK.  It deliberately does not turn byte arithmetic into an install or runtime
qualification claim.
"""

from __future__ import annotations

import hashlib
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Iterable


INSPECTION_LIMIT_BYTES = 512 * 1024 * 1024
DEFAULT_NATIVE_CAP_BYTES = 128 * 1024 * 1024
MAX_ENTRIES = 16_384


class AbiEstimateError(ValueError):
    """The APK cannot be safely inspected for a size estimate."""


def _validate_apk_path(apk: Path) -> int:
    try:
        if apk.is_symlink():
            raise AbiEstimateError("APK path must not be a symlink")
        size = apk.stat().st_size
    except OSError as exc:
        raise AbiEstimateError("cannot read APK") from exc
    if not apk.is_file() or size <= 0 or size > INSPECTION_LIMIT_BYTES:
        raise AbiEstimateError("APK exceeds offline inspection bound")
    return size


def read_native_entries(apk: Path) -> list[zipfile.ZipInfo]:
    """Return bounded native-library metadata from one APK ZIP."""

    _validate_apk_path(apk)
    try:
        with zipfile.ZipFile(apk) as archive:
            infos = archive.infolist()
            if not infos or len(infos) > MAX_ENTRIES:
                raise AbiEstimateError("invalid APK entry count")
            selected: list[zipfile.ZipInfo] = []
            names: set[str] = set()
            for info in infos:
                if info.filename in names:
                    raise AbiEstimateError("duplicate APK member")
                names.add(info.filename)
                if info.is_dir() or info.filename.startswith("/"):
                    raise AbiEstimateError("directory APK member")
                if any(part in {"", ".", ".."} for part in info.filename.split("/")):
                    raise AbiEstimateError("unsafe APK member path")
                parts = info.filename.split("/")
                if len(parts) == 3 and parts[0] == "lib" and parts[2].endswith(".so"):
                    if info.file_size <= 0:
                        raise AbiEstimateError("empty native library")
                    selected.append(info)
            return selected
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        if isinstance(exc, AbiEstimateError):
            raise
        raise AbiEstimateError("cannot read APK ZIP") from exc


def _sha256(apk: Path) -> str:
    digest = hashlib.sha256()
    with apk.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _group_by_abi(entries: Iterable[zipfile.ZipInfo]) -> dict[str, list[zipfile.ZipInfo]]:
    grouped: dict[str, list[zipfile.ZipInfo]] = defaultdict(list)
    for entry in entries:
        grouped[entry.filename.split("/")[1]].append(entry)
    return dict(grouped)


def group_by_abi(entries: Iterable[zipfile.ZipInfo]) -> dict[str, list[zipfile.ZipInfo]]:
    """Group native ZIP metadata by ABI for callers that need the raw groups."""

    return _group_by_abi(entries)


def estimate(apk: Path, native_cap_bytes: int = DEFAULT_NATIVE_CAP_BYTES) -> dict:
    """Estimate single-ABI APK bytes from central-directory compressed sizes.

    Shared resources and signing/alignment overhead remain in the retained
    portion.  The result is always marked ``estimate_only`` and is not evidence
    that an install, native load, or app journey succeeded.
    """

    universal_bytes = _validate_apk_path(apk)
    entries = read_native_entries(apk)
    by_abi = _group_by_abi(entries)
    compressed_by_abi = {
        abi: sum(item.compress_size for item in items)
        for abi, items in by_abi.items()
    }
    uncompressed_by_abi = {
        abi: sum(item.file_size for item in items)
        for abi, items in by_abi.items()
    }
    compressed_native_bytes = sum(compressed_by_abi.values())
    shared_bytes = universal_bytes - compressed_native_bytes
    if shared_bytes < 0:
        raise AbiEstimateError("native ZIP payload exceeds APK size")
    estimates = {
        abi: shared_bytes + compressed
        for abi, compressed in compressed_by_abi.items()
    }
    return {
        "schema_version": 1,
        "status": "estimated",
        "apk_sha256": _sha256(apk),
        "universal_bytes": universal_bytes,
        "compressed_apk_bytes": sum(item.compress_size for item in _all_entries(apk)),
        "uncompressed_universal_bytes": sum(item.file_size for item in _all_entries(apk)),
        "shared_bytes": shared_bytes,
        "compressed_native_bytes_by_abi": compressed_by_abi,
        "uncompressed_native_bytes_by_abi": uncompressed_by_abi,
        "abi_count": len(by_abi),
        "abis": sorted(by_abi),
        "libs_per_abi": {abi: len(by_abi[abi]) for abi in sorted(by_abi)},
        "estimated_bytes_by_abi": {abi: estimates[abi] for abi in sorted(estimates)},
        "arm64_estimate_bytes": estimates.get("arm64-v8a"),
        "native_cap_bytes": native_cap_bytes,
        "comparison_status": "estimate_only",
        "native_cap_is_proof": False,
        "approximation": "ZIP compressed payload arithmetic excludes signing and alignment changes",
    }


def _all_entries(apk: Path) -> list[zipfile.ZipInfo]:
    try:
        with zipfile.ZipFile(apk) as archive:
            return archive.infolist()
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        raise AbiEstimateError("cannot read APK ZIP") from exc


def verify_single_abi_output(apk: Path, expected_abi: str, original: dict) -> dict:
    """Verify the output shape of a separately built single-ABI artifact."""

    report = estimate(apk, int(original["native_cap_bytes"]))
    predicted = original["estimated_bytes_by_abi"].get(expected_abi)
    if predicted is None:
        raise AbiEstimateError(f"no estimate for ABI {expected_abi}")
    if report["abis"] != [expected_abi]:
        raise AbiEstimateError("single ABI output contains another ABI")
    return {
        "status": "verified_output",
        "apk_sha256": report["apk_sha256"],
        "abi": expected_abi,
        "bytes": report["universal_bytes"],
        "difference_bytes": report["universal_bytes"] - predicted,
        "within_native_limit": report["universal_bytes"] <= int(original["native_cap_bytes"]),
        "comparison_status": "estimate_only",
        "native_cap_is_proof": False,
    }
