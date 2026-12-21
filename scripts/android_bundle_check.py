"""Bounded, offline checks for JavaScript and native bundle members in an APK."""

from __future__ import annotations

import hashlib
import os
import zipfile
from pathlib import Path


MAX_ENTRIES = 16_384
MAX_MEMBER_BYTES = 64 * 1024 * 1024


class BundleCheckError(ValueError):
    """The selected bundle cannot be used as evidence."""


def read_zip_members(apk: Path) -> list[zipfile.ZipInfo]:
    if apk.is_symlink():
        raise BundleCheckError("APK path must not be a symlink")
    try:
        with zipfile.ZipFile(apk) as archive:
            entries = archive.infolist()
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        raise BundleCheckError("cannot read APK ZIP") from exc
    if not entries or len(entries) > MAX_ENTRIES:
        raise BundleCheckError("invalid APK entry count")
    names: set[str] = set()
    for entry in entries:
        if entry.filename in names:
            raise BundleCheckError("duplicate APK member")
        names.add(entry.filename)
        if entry.is_dir() or entry.filename.startswith("/"):
            raise BundleCheckError("unsafe APK member")
        if any(part in {"", ".", ".."} for part in entry.filename.split("/")):
            raise BundleCheckError("unsafe APK member")
    return entries


def _selected_members(entries: list[zipfile.ZipInfo], expected: str) -> list[zipfile.ZipInfo]:
    kind = expected.lower()
    if kind in {"none", "native", "compose"}:
        return []
    js = [
        item
        for item in entries
        if item.filename.endswith(("index.android.bundle", ".bundle", ".hbc"))
        and not item.filename.startswith("lib/")
    ]
    native = [item for item in entries if item.filename.startswith("lib/") and item.filename.endswith(".so")]
    if kind == "hermes":
        return [
            *js,
            *[item for item in native if item.filename.rsplit("/", 1)[-1] in {"libhermes.so", "libhermes-executor.so"}],
        ]
    if kind in {"js", "react-native", "expo", "metro"}:
        return js
    raise BundleCheckError(f"unsupported bundle kind: {expected}")


def select_expected_members(entries: list[zipfile.ZipInfo], expected: str) -> list[zipfile.ZipInfo]:
    """Public selector used by offline tests and receipt tooling."""

    return _selected_members(entries, expected)


def _placeholder(payload: bytes) -> bool:
    normalized = payload.strip().lower()
    return normalized in {b"placeholder", b"bundle placeholder", b"todo"} or normalized.startswith(b"// placeholder")


def check_bundle(
    apk: Path,
    expected: str,
    *,
    doctor_abis: list[str] | tuple[str, ...] | None = None,
    expected_package: str | None = None,
    doctor_report: dict | None = None,
    metro_receipt: dict | None = None,
) -> dict:
    """Hash selected members and return an evidence-scoped bundle receipt."""

    original = apk.stat(follow_symlinks=False)
    entries = read_zip_members(apk)
    selected = _selected_members(entries, expected)
    kind = expected.lower()
    if kind == "metro" and not metro_receipt:
        raise BundleCheckError("Metro readiness is missing")
    if kind not in {"none", "native", "compose"} and not selected:
        raise BundleCheckError("missing bundle")
    if any(item.file_size <= 0 for item in selected):
        raise BundleCheckError("empty bundle")
    if kind == "hermes":
        has_javascript = any(
            item.filename.endswith(("index.android.bundle", ".bundle", ".hbc"))
            and not item.filename.startswith("lib/")
            for item in selected
        )
        has_hermes_native = any(
            item.filename.rsplit("/", 1)[-1] in {"libhermes.so", "libhermes-executor.so"}
            for item in selected
        )
        if not has_javascript or not has_hermes_native:
            raise BundleCheckError("missing bundle")
    reports = []
    found_abis: set[str] = set()
    with apk.open("rb") as source, zipfile.ZipFile(source) as archive:
        def unchanged():
            current = os.fstat(source.fileno())
            return (os.path.samestat(current, original)
                    and current.st_ctime_ns == original.st_ctime_ns
                    and current.st_size == original.st_size)

        if not unchanged():
            raise BundleCheckError("APK changed during inspection")
        if expected_package is not None:
            # A manifest string pool can contain unrelated package names.
            # Require the decoded application ID for these exact APK bytes.
            source.seek(0)
            if (not isinstance(doctor_report, dict) or doctor_report.get("schema_version") != 1
                    or doctor_report.get("package") != expected_package or not expected_package
                    or doctor_report.get("bytes") != original.st_size
                    or doctor_report.get("sha256") != hashlib.file_digest(source, "sha256").hexdigest()):
                raise BundleCheckError("unexpected package or missing matching APK doctor report")
            doctor_abis = doctor_report.get("abis")
            if not isinstance(doctor_abis, list):
                raise BundleCheckError("missing APK doctor ABI identity")
        for entry in sorted(selected, key=lambda item: item.filename):
            if entry.file_size <= 0:
                raise BundleCheckError("empty bundle")
            if entry.file_size > MAX_MEMBER_BYTES:
                raise BundleCheckError("bundle exceeds inspection bound")
            try:
                payload = archive.read(entry)
            except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
                raise BundleCheckError("cannot read bundle") from exc
            if not payload or _placeholder(payload):
                raise BundleCheckError("empty bundle" if not payload else "placeholder bundle")
            digest = hashlib.sha256(payload).hexdigest()
            role = "native_library" if entry.filename.startswith("lib/") else "javascript_bundle"
            if role == "native_library":
                parts = entry.filename.split("/")
                if len(parts) != 3:
                    raise BundleCheckError("invalid native library path")
                found_abis.add(parts[1])
            reports.append(
                {
                    "path": entry.filename,
                    "size": entry.file_size,
                    "compressed_size": entry.compress_size,
                    "sha256": digest,
                    "role": role,
                }
            )
        if not unchanged():
            raise BundleCheckError("APK changed during inspection")
    if doctor_abis is not None and not found_abis.issubset(set(doctor_abis)):
        raise BundleCheckError("bundle ABI does not match doctor report")
    if kind == "metro":
        served = metro_receipt.get("bundle_sha256")
        if metro_receipt.get("status") not in {"ready", "passed"}:
            raise BundleCheckError("Metro readiness is missing")
        bundle_hashes = {item["sha256"] for item in reports if item["role"] == "javascript_bundle"}
        if not isinstance(served, str) or served not in bundle_hashes:
            raise BundleCheckError("Metro bundle identity mismatch")
    return {
        "schema_version": 1,
        "status": "passed",
        "bundle_kind": kind,
        "entries": reports,
        "abis": sorted(found_abis),
        "evidence_scope": "offline APK members",
    }
