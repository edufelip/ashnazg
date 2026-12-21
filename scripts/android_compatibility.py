"""Append-only Android compatibility history validation and rendering."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path


class CompatibilityError(ValueError):
    """A row cannot support the claim it makes."""


REQUIRED_FIELDS = {
    "schema_version",
    "run_id",
    "recorded_at",
    "host",
    "build_source_sha",
    "backend_id",
    "backend_version",
    "mode",
    "app_package",
    "apk_sha256",
    "capabilities",
    "fixture_results",
    "evidence_receipts",
    "status",
    "qualification_scope",
}
VALID_STATUSES = {"estimated", "passed", "failed", "blocked", "qualified"}
SCHEMA_VERSION = 1
SHA256 = re.compile(r"[0-9a-fA-F]{64}")
SOURCE_SHA = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})")


def _non_empty(value, field):
    if not isinstance(value, str) or not value.strip():
        raise CompatibilityError(f"{field} must be non-empty")


def _receipt_is_immutable(receipt):
    """Validate the public receipt reference without opening user artifacts."""

    if not isinstance(receipt, dict):
        return False
    path = receipt.get("path")
    digest = receipt.get("sha256")
    if not isinstance(path, str) or not path or Path(path).is_absolute():
        return False
    if any(part in ("", ".", "..") for part in Path(path).parts):
        return False
    return isinstance(digest, str) and SHA256.fullmatch(digest) is not None


def _validate_receipts(row, status):
    receipts = row.get("evidence_receipts")
    if not isinstance(receipts, list):
        raise CompatibilityError("evidence_receipts must be a list")
    if status in {"passed", "qualified"}:
        if not receipts:
            raise CompatibilityError("qualified compatibility row requires receipt")
        if not all(_receipt_is_immutable(receipt) for receipt in receipts):
            raise CompatibilityError("qualified compatibility row requires immutable receipts")
    elif any(not isinstance(receipt, (str, dict)) for receipt in receipts):
        raise CompatibilityError("invalid evidence receipt")


def validate_row(row: dict) -> dict:
    if not isinstance(row, dict):
        raise CompatibilityError("compatibility row must be an object")
    status = row.get("status")
    if status in {"passed", "qualified"} and not row.get("evidence_receipts"):
        raise CompatibilityError("qualified compatibility row requires receipt")
    missing = sorted(REQUIRED_FIELDS - row.keys())
    if missing:
        raise CompatibilityError("missing compatibility fields: " + ", ".join(missing))
    if type(row["schema_version"]) is not int or row["schema_version"] != SCHEMA_VERSION:
        raise CompatibilityError("unsupported compatibility schema version")
    if not isinstance(row["run_id"], str) or not row["run_id"]:
        raise CompatibilityError("run_id must be non-empty")
    if status not in VALID_STATUSES:
        raise CompatibilityError("invalid compatibility status")
    _non_empty(row["recorded_at"], "recorded_at")
    _non_empty(row["backend_id"], "backend_id")
    _non_empty(row["backend_version"], "backend_version")
    _non_empty(row["mode"], "mode")
    _non_empty(row["app_package"], "app_package")
    _non_empty(row["qualification_scope"], "qualification_scope")
    if not isinstance(row["host"], (str, dict)) or not row["host"]:
        raise CompatibilityError("host must identify the observation host")
    if not isinstance(row["capabilities"], dict):
        raise CompatibilityError("capabilities must be an object")
    if not isinstance(row["fixture_results"], dict):
        raise CompatibilityError("fixture_results must be an object")
    if status in {"passed", "qualified"}:
        if not isinstance(row["apk_sha256"], str) or SHA256.fullmatch(row["apk_sha256"]) is None:
            raise CompatibilityError("qualified compatibility row requires APK hash")
        if (
            not isinstance(row["build_source_sha"], str)
            or SOURCE_SHA.fullmatch(row["build_source_sha"]) is None
        ):
            raise CompatibilityError("qualified compatibility row requires build identity")
    _validate_receipts(row, status)
    return row


def validate_history(rows: list[dict]) -> list[dict]:
    if not isinstance(rows, list):
        raise CompatibilityError("history must be a list")
    seen: set[str] = set()
    checked = []
    for row in rows:
        validate_row(row)
        if row["run_id"] in seen:
            raise CompatibilityError("run IDs must be unique")
        seen.add(row["run_id"])
        checked.append(row)
    return checked


def append_row(rows: list[dict], row: dict) -> list[dict]:
    """Append one immutable row while preserving historical ordering."""

    checked = validate_history(rows)
    validate_row(row)
    if any(existing["run_id"] == row["run_id"] for existing in checked):
        raise CompatibilityError("run IDs must be unique")
    return [*checked, row]


def meer_size_row() -> dict:
    """Return the supplied size observation as a non-proof estimate row."""

    return {
        "schema_version": 1,
        "run_id": "meer-dev-size-estimate-2026-12-21",
        "recorded_at": str(date.today()),
        "host": "unverified-local-host",
        "build_source_sha": "unverified-local-observation",
        "backend_id": "offline-abi-estimator",
        "backend_version": "1",
        "mode": "offline",
        "app_package": "unknown",
        "apk_sha256": "124bea55f2e4",
        "capabilities": {"apk_doctor": "unobserved", "abi_estimate": "estimated"},
        "fixture_results": {
            "universal_bytes": 301.97 * 1024 * 1024,
            "abi_count": 4,
            "libs_per_abi": 30,
            "arm64_estimate_bytes": 112.93 * 1024 * 1024,
            "x86_64_estimate_bytes": 115.48 * 1024 * 1024,
        },
        "evidence_receipts": [],
        "status": "estimated",
        "qualification_scope": "local APK byte estimate",
        "native_cap_is_proof": False,
        "comparison": "separate from old benchmark",
        "notes": "Estimate arithmetic does not establish install, native load, or runtime compatibility.",
    }


def load_history(path: Path) -> list[dict]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CompatibilityError("cannot read compatibility history") from exc
    if isinstance(value, dict):
        if value.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
            raise CompatibilityError("unsupported compatibility history schema version")
        value = value.get("rows")
    return validate_history(value)


def render_history(rows: list[dict]) -> str:
    rows = validate_history(rows)
    lines = [
        "# Android compatibility history",
        "",
        "Rows are append-only. Estimated and blocked observations are not qualified runtime evidence.",
        "",
        "| Run | Status | Backend | Mode | Package | Scope |",
        "|---|---|---|---|---|---|",
    ]
    for row in rows:
        lines.append(
            "| {run_id} | {status} | {backend_id} {backend_version} | {mode} | {app_package} | {qualification_scope} |".format(
                **row
            )
        )
        lines.extend(
            [
                "",
                f"- `{row['run_id']}` recorded {row['recorded_at']} on {row['host']}; APK SHA prefix `{row['apk_sha256']}`.",
                f"- native cap is proof: {str(row.get('native_cap_is_proof', False)).lower()}; comparison: {row.get('comparison', 'not provided')}.",
                f"- Evidence receipts: {len(row['evidence_receipts'])}; capabilities: `{json.dumps(row['capabilities'], sort_keys=True)}`.",
            ]
        )
    return "\n".join(lines) + "\n"


def write_history_markdown(rows: list[dict], path: Path) -> None:
    path.write_text(render_history(rows), encoding="utf-8")
