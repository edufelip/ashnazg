"""Normalize Detox, Maestro and XCTest reports into one versioned sidecar."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from ..suite_io import MIB, decode, encode, read, sha
from .contracts import identifier, is_relative_path, write_json_atomic
from .replay import contains_credential_literal

MAX_REPORT_BYTES = MIB
PARSER_VERSION = "1"
SUPPORTED_RUNNERS = {"detox", "maestro", "xctest"}
RUNNER_FORMATS = {
    "detox": "junit-xml",
    "maestro": "junit-xml",
    "xctest": "xctest-summary",
}
RECORD_STATUSES = {"passed", "failed", "skipped", "error"}
_XML_FORBIDDEN = re.compile(r"<!\s*(?:DOCTYPE|ENTITY|ELEMENT|ATTLIST)\b", re.IGNORECASE)
_RUNNER_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+/ -]{0,255}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_REQUEST_KEYS = {
    "schema",
    "runner",
    "run_id",
    "expected_cases",
    "exit_code",
    "report",
    "report_records",
    "replicas",
    "case_map",
    "cleanup",
    "source_ref",
    "source_sha256",
}


def _safe_runner_id(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or _RUNNER_ID_RE.fullmatch(value) is None:
        raise ValueError("invalid runner test identifier")
    if contains_credential_literal(value):
        raise ValueError("credential-like runner test identifier")
    return value


def _safe_failure_type(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("failure_type must be a string")
    trimmed = value.strip()
    if not trimmed:
        return None
    if contains_credential_literal(trimmed):
        return "<redacted>"
    if re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", trimmed):
        return trimmed
    return "<redacted>"


def _parse_junit(raw_bytes: bytes, *, runner: str) -> list[dict[str, Any]]:
    if len(raw_bytes) > MAX_REPORT_BYTES:
        raise ValueError("external report exceeds size limit")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("external JUnit report must be valid UTF-8") from exc
    if _XML_FORBIDDEN.search(text):
        raise ValueError("XML DTD and entity declarations are not allowed")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError("malformed JUnit XML report") from exc

    if root.tag == "testsuite":
        suites = [root]
    elif root.tag == "testsuites":
        suites = list(root.findall("testsuite"))
    else:
        raise ValueError("expected <testsuite> or <testsuites> root element")

    records: list[dict[str, Any]] = []
    for suite in suites:
        for case in suite.findall("testcase"):
            name = (case.get("name") or "").strip()
            classname = (case.get("classname") or "").strip()
            raw_id = (case.get("id") or "").strip()
            if runner == "maestro":
                primary = raw_id or name or classname
            else:
                primary = f"{classname}::{name}" if classname and name else (name or classname)
            if not primary:
                raise ValueError("JUnit testcase requires name or id")
            runner_case_id = _safe_runner_id(primary)
            aliases = [candidate for candidate in (runner_case_id, raw_id, name) if candidate]
            failure = case.find("failure")
            error = case.find("error")
            skipped = case.find("skipped")
            if failure is not None:
                status = "failed"
                failure_type = _safe_failure_type(failure.get("type"))
            elif error is not None:
                status = "error"
                failure_type = _safe_failure_type(error.get("type"))
            elif skipped is not None:
                status = "skipped"
                failure_type = None
            else:
                status = "passed"
                failure_type = None
            records.append(
                {
                    "runner_case_id": runner_case_id,
                    "aliases": aliases,
                    "status": status,
                    "attempt": None,
                    "replica": 0,
                    "failure_type": failure_type,
                }
            )
    return records


def _parse_xctest(raw_bytes: bytes) -> list[dict[str, Any]]:
    if len(raw_bytes) > MAX_REPORT_BYTES:
        raise ValueError("external report exceeds size limit")
    payload = decode(raw_bytes)
    if not isinstance(payload, dict):
        raise ValueError("XCTest summary must be a JSON object")
    if type(payload.get("schema")) is not int or payload["schema"] != 1:
        raise ValueError("XCTest summary requires schema 1")
    if payload.get("format") != "xctest-summary":
        raise ValueError("XCTest summary requires format xctest-summary")
    tests = payload.get("tests")
    if not isinstance(tests, list):
        raise ValueError("XCTest summary requires a tests array")
    records: list[dict[str, Any]] = []
    for entry in tests:
        if not isinstance(entry, dict):
            raise ValueError("XCTest test entry must be an object")
        runner_case_id = _safe_runner_id(entry.get("identifier"))
        status = entry.get("status")
        if status not in RECORD_STATUSES:
            raise ValueError("unsupported XCTest test status")
        attempt = entry.get("attempt")
        if attempt is not None and (type(attempt) is not int or attempt < 1):
            raise ValueError("XCTest attempt must be a positive integer")
        replica = entry.get("replica", 0)
        if type(replica) is not int or replica < 0:
            raise ValueError("XCTest replica must be a non-negative integer")
        records.append(
            {
                "runner_case_id": runner_case_id,
                "aliases": [runner_case_id, runner_case_id.rsplit("/", 1)[-1]],
                "status": status,
                "attempt": attempt,
                "replica": replica,
                "failure_type": _safe_failure_type(entry.get("failure_type")),
            }
        )
    return records


def parse_report(runner: str, raw: bytes | str | dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    """Parse an external runner report using the explicitly requested parser."""

    if runner not in SUPPORTED_RUNNERS:
        raise ValueError("unsupported external runner")
    if runner in {"detox", "maestro"}:
        if isinstance(raw, str):
            raw_bytes = raw.encode("utf-8")
        elif isinstance(raw, (bytes, bytearray)):
            raw_bytes = bytes(raw)
        else:
            raise ValueError(f"{runner} report must be UTF-8 XML text or bytes")
        return _parse_junit(raw_bytes, runner=runner), sha(raw_bytes)
    # xctest
    if isinstance(raw, dict):
        raw_bytes = encode(raw)
    elif isinstance(raw, str):
        raw_bytes = raw.encode("utf-8")
    elif isinstance(raw, (bytes, bytearray)):
        raw_bytes = bytes(raw)
    else:
        raise ValueError("xctest report must be a JSON object, string, or bytes")
    return _parse_xctest(raw_bytes), sha(raw_bytes)


def _normalize_records(records: Any) -> tuple[list[dict[str, Any]], str]:
    if not isinstance(records, list):
        raise ValueError("report_records must be a list")
    encoded = encode(records)
    if len(encoded) > MAX_REPORT_BYTES:
        raise ValueError("report_records exceeds size limit")
    parsed: list[dict[str, Any]] = []
    allowed = {"id", "status", "attempt", "replica", "failure_type"}
    for entry in records:
        if not isinstance(entry, dict) or not {"id", "status"} <= entry.keys() or entry.keys() - allowed:
            raise ValueError("invalid report record")
        runner_case_id = _safe_runner_id(entry["id"])
        status = entry["status"]
        if status not in RECORD_STATUSES:
            raise ValueError("invalid report record status")
        attempt = entry.get("attempt")
        if attempt is not None and (type(attempt) is not int or attempt < 1):
            raise ValueError("record attempt must be a positive integer")
        replica = entry.get("replica", 0)
        if type(replica) is not int or replica < 0:
            raise ValueError("record replica must be a non-negative integer")
        parsed.append(
            {
                "runner_case_id": runner_case_id,
                "aliases": [runner_case_id],
                "status": status,
                "attempt": attempt,
                "replica": replica,
                "failure_type": _safe_failure_type(entry.get("failure_type")),
            }
        )
    return parsed, sha(encoded)


def _normalize_cleanup(value: Any) -> str:
    if value is None:
        return "unknown"
    if isinstance(value, str):
        if value in {"verified", "failed", "unknown"}:
            return value
        raise ValueError("cleanup must be verified, failed, unknown, or null")
    if isinstance(value, dict) and set(value) == {"verified"} and type(value["verified"]) is bool:
        return "verified" if value["verified"] else "failed"
    raise ValueError("invalid cleanup observation")


def _entry_label(case: str, replica: int, replicas: int) -> str:
    return case if replicas == 1 else f"{case}#{replica}"


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Normalize an external test runner report against a planned case list."""

    if not isinstance(request, dict) or request.keys() - _REQUEST_KEYS:
        raise ValueError("invalid external results request")
    if type(request.get("schema")) is not int or request["schema"] != 1:
        raise ValueError("external results request requires schema 1")

    runner = request.get("runner")
    if runner not in SUPPORTED_RUNNERS:
        raise ValueError("unsupported external runner")

    run_id = identifier(request.get("run_id"))
    if contains_credential_literal(run_id):
        raise ValueError("credential-like run_id")

    exit_code = request.get("exit_code")
    if type(exit_code) is not int:
        raise ValueError("exit_code must be an integer")

    replicas = request.get("replicas", 1)
    if type(replicas) is not int or replicas < 1 or replicas > 64:
        raise ValueError("replicas must be a positive integer up to 64")

    raw_expected = request.get("expected_cases")
    if not isinstance(raw_expected, list):
        raise ValueError("expected_cases must be a list")
    expected_cases: list[str] = []
    seen_expected: set[str] = set()
    for item in raw_expected:
        case_id = identifier(item)
        if contains_credential_literal(case_id) or case_id in seen_expected:
            raise ValueError("expected_cases must contain unique safe identifiers")
        seen_expected.add(case_id)
        expected_cases.append(case_id)

    case_map: dict[str, str] = {}
    raw_map = request.get("case_map")
    if raw_map is not None:
        if not isinstance(raw_map, dict):
            raise ValueError("case_map must be an object")
        for key, target in raw_map.items():
            safe_key = _safe_runner_id(key)
            safe_target = identifier(target)
            if contains_credential_literal(safe_target):
                raise ValueError("credential-like case_map target")
            case_map[safe_key] = safe_target

    source_ref = request.get("source_ref")
    if source_ref is not None:
        source_ref = identifier(source_ref)
        if contains_credential_literal(source_ref):
            raise ValueError("credential-like source_ref")

    cleanup = _normalize_cleanup(request.get("cleanup"))

    has_report = "report" in request and request["report"] is not None
    has_records = "report_records" in request and request["report_records"] is not None
    if has_report == has_records:
        raise ValueError("provide exactly one of report or report_records")

    if has_report:
        parsed_records, source_sha256 = parse_report(runner, request["report"])
        report_format = RUNNER_FORMATS[runner]
    else:
        parsed_records, source_sha256 = _normalize_records(request["report_records"])
        report_format = "structured-records"

    expected_sha = request.get("source_sha256")
    if expected_sha is not None:
        if not isinstance(expected_sha, str) or _SHA256_RE.fullmatch(expected_sha) is None:
            raise ValueError("source_sha256 must be 64 lowercase hex characters")
        if expected_sha != source_sha256:
            raise ValueError("source_sha256 mismatch")

    planned_keys = [(case, replica) for case in expected_cases for replica in range(replicas)]
    planned_set = set(planned_keys)
    grouped: dict[tuple[str, int], list[dict[str, Any]]] = {key: [] for key in planned_keys}
    unexpected: list[str] = []

    for rec in parsed_records:
        mapped: str | None = None
        for alias in rec["aliases"]:
            if alias in case_map:
                mapped = case_map[alias]
                break
        if mapped is None:
            for alias in rec["aliases"]:
                if alias in seen_expected:
                    mapped = alias
                    break
        key = (mapped, rec["replica"]) if mapped is not None else None
        if key is None or key not in planned_set:
            unexpected.append(rec["runner_case_id"])
            continue
        grouped[key].append(rec)

    attempts: list[dict[str, Any]] = []
    cases: list[dict[str, Any]] = []
    missing: list[str] = []
    skipped: list[str] = []
    collisions: list[dict[str, Any]] = []
    omissions: list[str] = []
    missing_attempt_found = False

    if not expected_cases:
        omissions.append("empty_selection")
    if expected_cases and not parsed_records:
        omissions.append("empty_report")

    for case, replica in planned_keys:
        entries = grouped[(case, replica)]
        label = _entry_label(case, replica, replicas)
        if not entries:
            missing.append(label)
            cases.append(
                {
                    "case": case,
                    "replica": replica,
                    "runner_case_id": None,
                    "attempts": 0,
                    "first_outcome": None,
                    "final_outcome": None,
                    "outcome": "missing",
                }
            )
            continue

        distinct_ids = sorted({entry["runner_case_id"] for entry in entries})
        seen_attempts: set[int] = set()
        duplicate_attempt = False
        assigned_entries: list[tuple[int, dict[str, Any]]] = []
        next_attempt = 1
        for entry in entries:
            attempt_no = entry["attempt"] if entry["attempt"] is not None else next_attempt
            if attempt_no in seen_attempts:
                duplicate_attempt = True
            seen_attempts.add(attempt_no)
            next_attempt = max(next_attempt, attempt_no) + 1
            assigned_entries.append((attempt_no, entry))

        assigned_entries.sort(key=lambda pair: pair[0])
        if seen_attempts != set(range(1, max(seen_attempts) + 1)):
            missing_attempt_found = True

        if len(distinct_ids) > 1 or duplicate_attempt:
            collisions.append(
                {
                    "case": case,
                    "replica": replica,
                    "runner_case_ids": distinct_ids,
                    "reason": "duplicate_attempt" if duplicate_attempt else "multiple_runner_ids",
                }
            )

        for attempt_no, entry in assigned_entries:
            attempts.append(
                {
                    "run_id": run_id,
                    "case": case,
                    "replica": replica,
                    "attempt": attempt_no,
                    "runner_case_id": entry["runner_case_id"],
                    "status": entry["status"],
                    "failure_type": entry["failure_type"],
                }
            )

        all_outcomes = [entry["status"] for _, entry in assigned_entries]
        first_outcome = all_outcomes[0]
        final_outcome = all_outcomes[-1]
        if len(distinct_ids) > 1 or duplicate_attempt:
            case_outcome = "inconclusive"
        elif final_outcome in {"failed", "error"}:
            case_outcome = "failed"
        elif any(st in {"failed", "error"} for st in all_outcomes) and final_outcome == "passed":
            case_outcome = "recovered"
        elif all(st == "skipped" for st in all_outcomes):
            skipped.append(label)
            case_outcome = "skipped"
        elif all(st == "passed" for st in all_outcomes):
            case_outcome = "passed"
        else:
            case_outcome = "inconclusive"

        cases.append(
            {
                "case": case,
                "replica": replica,
                "runner_case_id": assigned_entries[0][1]["runner_case_id"],
                "attempts": len(assigned_entries),
                "first_outcome": first_outcome,
                "final_outcome": final_outcome,
                "outcome": case_outcome,
            }
        )

    if missing:
        omissions.append("missing_cases")
    if skipped:
        omissions.append("skipped_cases")
    if collisions:
        omissions.append("collisions")
    if missing_attempt_found:
        omissions.append("missing_attempts")

    coverage = "complete" if (expected_cases and not omissions) else "incomplete"
    case_outcomes = {row["outcome"] for row in cases}

    if coverage != "complete":
        outcome = "incomplete"
    elif "failed" in case_outcomes or exit_code != 0 or cleanup == "failed":
        outcome = "failed"
    elif "recovered" in case_outcomes:
        outcome = "recovered"
    elif "inconclusive" in case_outcomes or cleanup == "unknown":
        outcome = "inconclusive"
    else:
        outcome = "passed"

    return {
        "schema_version": 1,
        "provenance": "imported",
        "native_verified": False,
        "origin": {
            "runner": runner,
            "format": report_format,
            "parser_version": PARSER_VERSION,
            "run_id": run_id,
            "source_ref": source_ref,
        },
        "source_sha256": source_sha256,
        "runner_exit_code": exit_code,
        "expected_cases": expected_cases,
        "replicas": replicas,
        "attempts": attempts,
        "cases": cases,
        "missing": missing,
        "skipped": skipped,
        "collisions": collisions,
        "unexpected": sorted(set(unexpected)),
        "omissions": omissions,
        "cleanup": cleanup,
        "coverage": coverage,
        "outcome": outcome,
        "live_execution": "not_performed",
    }


def _is_native_bundle_dir(directory: Path) -> bool:
    if any(directory.glob("*.assigned")):
        return True
    manifest_path = directory / "manifest.json"
    if manifest_path.is_file() and not manifest_path.is_symlink():
        try:
            manifest = decode(read(manifest_path, MAX_REPORT_BYTES))
            if isinstance(manifest, dict) and "run_id" in manifest and "entries" in manifest:
                return True
        except (OSError, ValueError):
            return True
    return False


def load_request(path: str | Path) -> dict[str, Any]:
    """Read a bounded external-results request JSON and optional relative report file."""

    source = Path(path)
    payload = decode(read(source, MAX_REPORT_BYTES))
    if not isinstance(payload, dict):
        raise ValueError("external results request must be a JSON object")
    if "report_path" in payload:
        if "report" in payload or "report_records" in payload:
            raise ValueError("provide only one of report_path, report, or report_records")
        rel = payload["report_path"]
        if not is_relative_path(rel):
            raise ValueError("report_path must be a safe relative path")
        base_dir = source.parent
        current = base_dir
        for part in Path(rel).parts:
            current = current / part
            if current.is_symlink():
                raise ValueError("report_path must not traverse a symlink")
        report_file = base_dir / rel
        if not report_file.resolve().is_relative_to(base_dir.resolve()):
            raise ValueError("report_path escapes request directory")
        raw_bytes = read(report_file, MAX_REPORT_BYTES)
        loaded = {key: value for key, value in payload.items() if key != "report_path"}
        loaded["report"] = raw_bytes.decode("utf-8")
        return loaded
    return payload


def write_sidecar(path: str | Path, report: dict[str, Any]) -> Path:
    """Persist an imported-results sidecar strictly outside any sealed native suite bundle."""

    if not isinstance(report, dict) or report.get("schema_version") != 1 or report.get("provenance") != "imported":
        raise ValueError("expected a normalized imported-results sidecar")
    target = Path(path)
    if target.is_symlink():
        raise ValueError("sidecar target must not be a symlink")
    abs_target = target if target.is_absolute() else Path.cwd() / target
    parent = abs_target.parent
    probe = parent
    while True:
        if probe.is_symlink():
            raise ValueError("sidecar parent must not be a symlink")
        if probe.exists() and probe.is_dir() and _is_native_bundle_dir(probe):
            raise ValueError("imported sidecar must be written outside a sealed native suite bundle")
        if probe == probe.parent:
            break
        probe = probe.parent
    return write_json_atomic(target, report)
