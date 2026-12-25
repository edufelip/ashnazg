"""Collect native accessibility findings from Android and Apple audits (U01).

Each platform's own test runs its own audit engine and reports JSON lines: one
per finding, then one closing line per audited screen and state. This module
joins them without translating one platform's rules into the other's. Device
access stays behind ``NativeAuditAdapter``. Importing the module does no work.
"""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Callable, Protocol

from .experience.contracts import identifier
from .experience.external_results import read_beside
from .experience.replay import contains_credential_literal
from .suite_io import MIB, decode, read

SCHEMA_VERSION = 1
SOURCES = {"android": "android-atf", "ios": "apple-xctest"}
SEVERITIES = {"error", "warning", "info", "not_reported"}
UNIDENTIFIED = "unidentified"
MAX_OUTPUT_BYTES = MIB
MAX_LINES = 1000
MAX_AUDITS = 64
MAX_RULES = 64
INSTRUMENTATION_TIMEOUT_SECONDS = 300
_REQUEST_KEYS = {"schema", "run_id", "allow_live_execution", "platforms", "audits", "required_rules", "aliases"}
_LINE_KEYS = {"type", "source", "screen", "state", "scope"}
_FINDING_KEYS = _LINE_KEYS | {"rule", "target", "severity"}
_SCAN_KEYS = _LINE_KEYS | {"findings", "truncated", "evaluated_rules", "not_run_rules"}
_STATUS_PREFIX = "INSTRUMENTATION_STATUS: ashnazgAudit="
_COMPONENT = re.compile(r"([A-Za-z][A-Za-z0-9_.]{0,127})/[A-Za-z][A-Za-z0-9_.]{0,127}\Z")


class AuditUnavailable(Exception):
    """The audit could not start. This leaves the platform untested, which differs from clean."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = identifier(reason)


class _Malformed(ValueError):
    pass


class NativeAuditAdapter(Protocol):
    offline_only: bool

    def open_session(self, run_id: str, platform: str) -> dict[str, Any]: ...

    def collect(self, handle: dict[str, Any], audits: list[dict[str, str]]) -> dict[str, Any]:
        """Return ``{"completed": bool, "reason": str | None, "lines": [str]}``."""

    def close_session(self, handle: dict[str, Any]) -> bool | None:
        """Say whether nothing is left running. An offline adapter that started nothing returns None."""


def read_instrumentation(text: str) -> dict[str, Any]:
    """Extract audit lines from `am instrument -w -r` output and judge whether the run finished."""

    lines = text.splitlines()
    codes = [line.rpartition(" ")[2] for line in lines if line.startswith("INSTRUMENTATION_STATUS_CODE: ")]
    finished = [line for line in lines if line.strip()][-1:] == ["INSTRUMENTATION_CODE: -1"]
    passed = re.search(r"^OK \((\d+) tests?\)$", "\n".join(lines), re.MULTILINE)
    reason = None
    if not finished:
        reason = "audit_process_cut_off"
    elif {"-3", "-4"} & set(codes):  # ignored test or failed assumption
        reason = "audit_test_skipped"
    elif {"-1", "-2"} & set(codes) or passed is None:
        reason = "audit_process_failed"
    elif int(passed.group(1)) == 0:
        reason = "audit_test_not_run"
    return {"completed": reason is None, "reason": reason,
            "lines": [line[len(_STATUS_PREFIX):] for line in lines if line.startswith(_STATUS_PREFIX)]}


class RecordedAuditAdapter:
    """Reads saved audit output: `am instrument -r` text for Android, JSON lines for Apple."""

    offline_only = True

    def __init__(self, recordings: dict[str, str | None]) -> None:
        self._recordings = dict(recordings)

    def open_session(self, run_id: str, platform: str) -> dict[str, Any]:
        if self._recordings.get(platform) is None:
            raise AuditUnavailable("no_recorded_result")
        return {"platform": platform}

    def collect(self, handle: dict[str, Any], audits: list[dict[str, str]]) -> dict[str, Any]:
        text = self._recordings[handle["platform"]]
        if len(text.encode("utf-8")) > MAX_OUTPUT_BYTES:
            raise _Malformed("audit output exceeds the size limit")
        if handle["platform"] == "android":
            return read_instrumentation(text)
        return {"completed": True, "reason": None, "lines": [line for line in text.splitlines() if line.strip()]}

    def close_session(self, handle: dict[str, Any]) -> None:
        return None


class InstrumentationAuditAdapter:
    """Runs an already installed Android audit test on one explicitly named device."""

    offline_only = False

    def __init__(self, *, serial: str, component: str, test_class: str, adb: str = "adb",
                 execute: Callable[..., Any] = subprocess.run) -> None:
        match = _COMPONENT.fullmatch(component)
        if match is None:
            raise ValueError("component must be TEST_PACKAGE/RUNNER")
        self._package, self._component = match.group(1), component
        self._class = identifier(test_class)
        self._command = [adb, "-s", identifier(serial)]
        self._execute = execute

    def _adb(self, *args: str, timeout: int = 30) -> str:
        result = self._execute([*self._command, *args], stdin=subprocess.DEVNULL, capture_output=True,
                               timeout=timeout, check=True)
        if len(result.stdout) > MAX_OUTPUT_BYTES:
            raise _Malformed("audit output exceeds the size limit")
        return result.stdout.decode("utf-8")

    def open_session(self, run_id: str, platform: str) -> dict[str, Any]:
        if platform != "android":
            raise AuditUnavailable("platform_not_supported_by_adapter")
        try:
            state = self._adb("get-state").strip()
        except (OSError, subprocess.SubprocessError):
            state = "unknown"
        if state != "device":
            raise AuditUnavailable("device_unavailable")
        installed = re.findall(r"^instrumentation:(\S+) \(target=([A-Za-z][A-Za-z0-9_.]*)\)\s*$",
                               self._adb("shell", "pm", "list", "instrumentation"), re.MULTILINE)
        target = dict(installed).get(self._component)
        if target is None:
            raise AuditUnavailable("audit_test_not_installed")
        return {"platform": platform, "target": target}

    def collect(self, handle: dict[str, Any], audits: list[dict[str, str]]) -> dict[str, Any]:
        return read_instrumentation(self._adb(
            "shell", "am", "instrument", "-w", "-r", "-e", "class", self._class, self._component,
            timeout=INSTRUMENTATION_TIMEOUT_SECONDS))

    def close_session(self, handle: dict[str, Any]) -> bool:
        # The audit runs inside the audited app's process, so that one has to be gone as well.
        packages = [self._package, handle["target"]]
        for package in packages:
            self._adb("shell", "am", "force-stop", package)
        # pidof exits 1 when it finds nothing. Any other answer, such as a missing command, proves nothing.
        return self._adb("shell", f"pidof {' '.join(packages)}; echo exit=$?").split() == ["exit=1"]


def _object(value: Any, allowed: set[str], required: set[str], name: str) -> dict[str, Any]:
    if not isinstance(value, dict) or value.keys() - allowed or required - value.keys():
        raise ValueError(f"invalid {name}")
    return value


def _by_platform(value: Any, name: str) -> dict[str, Any]:
    return _object({} if value is None else value, set(SOURCES), set(), name)


def _parse_request(request: Any) -> dict[str, Any]:
    spec = _object(request, _REQUEST_KEYS, {"schema", "run_id", "platforms", "audits"}, "native-audit request")
    if type(spec["schema"]) is not int or spec["schema"] != SCHEMA_VERSION:
        raise ValueError("native-audit request requires schema 1")
    # An alias is keyed by the name of a control, and a control may well be named "password".
    if contains_credential_literal({key: value for key, value in spec.items() if key != "aliases"}):
        raise ValueError("credential-like value in native-audit request")
    platforms, audits = spec["platforms"], spec["audits"]
    if (not isinstance(platforms, list) or not platforms or any(item not in SOURCES for item in platforms)
            or len(set(platforms)) != len(platforms)):
        raise ValueError("platforms must be a unique, non-empty list of android and ios")
    if not isinstance(audits, list) or not 1 <= len(audits) <= MAX_AUDITS:
        raise ValueError(f"audits must list 1 to {MAX_AUDITS} screens and states")
    planned = []
    for item in audits:
        item = _object(item, {"screen", "state"}, {"screen", "state"}, "audit")
        planned.append((identifier(item["screen"]), identifier(item["state"])))
    if len(set(planned)) != len(planned):
        raise ValueError("audits must be unique")
    required = {}
    for platform, rules in _by_platform(spec.get("required_rules"), "required_rules").items():
        if not isinstance(rules, list) or len(rules) > MAX_RULES:
            raise ValueError("required_rules must list rule identifiers")
        required[platform] = {identifier(rule) for rule in rules}
    aliases = {}
    for platform, names in _by_platform(spec.get("aliases"), "aliases").items():
        if not isinstance(names, dict):
            raise ValueError("aliases must map a native target to an alias")
        aliases[platform] = {identifier(target): identifier(alias) for target, alias in names.items()}
        if contains_credential_literal([*names, *names.values()]):
            raise ValueError("credential-like value in native-audit aliases")
    return {"run_id": identifier(spec["run_id"]), "platforms": platforms, "planned": planned,
            "required": required, "aliases": aliases}


def _rules(value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > MAX_RULES:
        raise _Malformed("rule list")
    rules = sorted({identifier(rule) for rule in value})
    if len(rules) != len(value):
        raise _Malformed("duplicate rule")
    return rules


def _parse_lines(lines: Any, source: str) -> tuple[dict[tuple[str, str], dict[str, Any]], list[dict[str, Any]]]:
    """Return the closing scan line per (screen, state) and every finding, or raise on any surprise."""

    if not isinstance(lines, list) or len(lines) > MAX_LINES:
        raise _Malformed("line limit")
    scans: dict[tuple[str, str], dict[str, Any]] = {}
    findings: list[dict[str, Any]] = []
    for raw in lines:
        line = decode(raw.encode("utf-8"))
        if not isinstance(line, dict) or contains_credential_literal(line) or line.get("source") != source:
            raise _Malformed("line")
        if line.keys() != {"finding": _FINDING_KEYS, "scan": _SCAN_KEYS}.get(line.get("type")):
            raise _Malformed("line fields")
        key = identifier(line["screen"]), identifier(line["state"])
        identifier(line["scope"])
        if line["type"] == "finding":
            if line["severity"] not in SEVERITIES:
                raise _Malformed("severity")
            identifier(line["rule"]), identifier(line["target"])
            findings.append(line)
            continue
        if key in scans or type(line["findings"]) is not int or type(line["truncated"]) is not bool:
            raise _Malformed("scan")
        line["evaluated_rules"], line["not_run_rules"] = _rules(line["evaluated_rules"]), _rules(line["not_run_rules"])
        if set(line["evaluated_rules"]) & set(line["not_run_rules"]):
            raise _Malformed("rule both ran and did not run")
        scans[key] = line
    for line in findings:
        scan = scans.get((line["screen"], line["state"]))
        if scan is not None and (line["rule"] not in scan["evaluated_rules"] or line["scope"] != scan["scope"]):
            raise _Malformed("finding contradicts its scan")
    return scans, findings


def _judge(scan: dict[str, Any] | None, count: int, required: set[str], process: str | None) -> tuple[str, str | None]:
    if scan is None:
        if count:
            return "failed", "truncated"
        return ("failed", process) if process else ("untested", "not_reported")
    if scan["truncated"] or scan["findings"] != count:
        return "failed", "truncated"
    if process:
        return "failed", process
    if not scan["evaluated_rules"]:
        return "untested", "no_rule_evaluated"
    if not required <= set(scan["evaluated_rules"]):
        return "untested", "required_rule_not_run"
    return ("issues" if count else "clean"), None


def _audit_platform(adapter: NativeAuditAdapter, spec: dict[str, Any], platform: str) -> dict[str, Any]:
    scans: dict[tuple[str, str], dict[str, Any]] = {}
    findings: list[dict[str, Any]] = []
    stopped: tuple[str, str] | None = None
    process = handle = None
    cleanup = "not_needed"
    try:
        handle = adapter.open_session(spec["run_id"], platform)
        evidence = adapter.collect(copy.deepcopy(handle), [
            {"screen": screen, "state": state} for screen, state in spec["planned"]])
        scans, findings = _parse_lines(evidence["lines"], SOURCES[platform])
        if evidence["completed"] is not True:
            process = identifier(evidence["reason"])
    except AuditUnavailable as exc:
        stopped = "untested", exc.reason
    except ValueError:
        scans, findings, stopped = {}, [], ("failed", "unparseable_output")
    except Exception:  # The reason is fixed text: adapter messages can carry device output.
        scans, findings, stopped = {}, [], ("failed", "adapter_error")
    finally:
        if handle is not None:
            try:
                closed = adapter.close_session(handle)
                if closed is not None or not adapter.offline_only:
                    cleanup = "verified" if closed is True else "failed"
            except Exception:
                cleanup = "failed"

    audits = []
    for key in spec["planned"]:
        scan = scans.get(key)
        count = sum((line["screen"], line["state"]) == key for line in findings)
        status, reason = stopped or _judge(scan, count, spec["required"].get(platform, set()), process)
        audits.append({"screen": key[0], "state": key[1], "status": status, "reason": reason,
                       "scope": scan["scope"] if scan else None, "raw_findings": count,
                       "evaluated_rules": scan["evaluated_rules"] if scan else [],
                       "not_run_rules": scan["not_run_rules"] if scan else []})
    statuses = {row["status"] for row in audits}
    status = next(item for item in ("failed", "untested", "issues", "clean") if item in statuses)
    others = sorted((scans.keys() | {(line["screen"], line["state"]) for line in findings}) - set(spec["planned"]))
    return {
        "row": {"platform": platform, "source": SOURCES[platform], "status": status,
                "reason": next((row["reason"] for row in audits if row["status"] == status), None),
                "cleanup": cleanup, "audits": audits},
        "findings": [line for line in findings if (line["screen"], line["state"]) in spec["planned"]],
        "unplanned": [{"platform": platform, "screen": screen, "state": state, "findings": sum(
            (line["screen"], line["state"]) == (screen, state) for line in findings)} for screen, state in others],
        "opened": handle is not None,
    }


def _merge(platform: str, lines: list[dict[str, Any]], aliases: dict[str, str]) -> list[dict[str, Any]]:
    """Merge only records that agree on issue, target, platform and state."""

    merged: list[dict[str, Any]] = []
    seen: dict[tuple[str, ...], dict[str, Any]] = {}
    fields = ("source", "rule", "target", "severity", "screen", "state", "scope")
    for line in lines:
        key = tuple(line[field] for field in fields)
        if line["target"] != UNIDENTIFIED and key in seen:
            seen[key]["occurrences"] += 1
            continue
        seen[key] = {"platform": platform, **{field: line[field] for field in fields},
                     "alias": aliases.get(line["target"]), "occurrences": 1}
        merged.append(seen[key])
    return merged


def run(request: dict[str, Any], adapter: NativeAuditAdapter, *, live: bool = False) -> dict[str, Any]:
    """Collect every planned audit and return one envelope with platform rules left as they are."""

    if type(live) is not bool or getattr(adapter, "offline_only", None) is not (not live):
        raise ValueError("live must match the adapter")
    spec = _parse_request(request)
    allowed = request.get("allow_live_execution", False)
    if type(allowed) is not bool or (live and not allowed):
        raise ValueError("live execution requires allow_live_execution true")

    results = [_audit_platform(adapter, spec, platform) for platform in spec["platforms"]]
    rows = [result["row"] for result in results]
    findings = [item for row, result in zip(rows, results) for item in _merge(
        row["platform"], result["findings"], spec["aliases"].get(row["platform"], {}))]
    unplanned = [item for result in results for item in result["unplanned"]]
    uncovered = [row["platform"] for row in rows if row["status"] in {"failed", "untested"}]
    if findings:
        outcome = "issues_found"
    elif uncovered or unplanned:
        outcome = "incomplete"
    elif any(row["cleanup"] == "failed" for row in rows):
        outcome = "cleanup_failed"
    else:
        outcome = "no_automated_findings"
    return {
        "schema": SCHEMA_VERSION,
        "run_id": spec["run_id"],
        "live_execution": "performed" if live and any(result["opened"] for result in results) else "not_performed",
        "outcome": outcome,
        "coverage": "incomplete" if uncovered else "complete",
        "uncovered": uncovered,
        "issues": len(findings),
        "findings": findings,
        "platforms": rows,
        "unplanned": unplanned,
        "human_review": {"status": "not_performed",
                         "note": "Automated rules cannot replace a review with a screen reader."},
        "exit_code": 0 if outcome == "no_automated_findings" else 1,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="native_audit", description=__doc__.splitlines()[0])
    parser.add_argument("request", type=Path, help="request JSON, with optional recordings beside it")
    live = parser.add_argument_group("live Android run (the test APK must already be installed)")
    live.add_argument("--serial", help="exact adb serial; also needs allow_live_execution in the request")
    live.add_argument("--component", help="TEST_PACKAGE/RUNNER")
    live.add_argument("--test-class", help="fully qualified audit test class")
    args = parser.parse_args(argv)
    try:
        payload = decode(read(args.request))
        if not isinstance(payload, dict):
            raise ValueError("request must be an object")
        recordings = _by_platform(payload.pop("recordings", None), "recordings")
        options = (args.serial, args.component, args.test_class)
        if any(options):
            if not all(options) or recordings:
                raise ValueError("a live run needs --serial, --component and --test-class, and no recordings")
            report = run(payload, InstrumentationAuditAdapter(
                serial=args.serial, component=args.component, test_class=args.test_class), live=True)
        else:
            report = run(payload, RecordedAuditAdapter({
                platform: None if name is None else read_beside(args.request.parent, name).decode("utf-8")
                for platform, name in recordings.items()}))
    except (OSError, ValueError, TypeError, RecursionError):
        print(json.dumps({"schema": SCHEMA_VERSION, "error": "invalid native-audit request"}), file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True, indent=2))
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
