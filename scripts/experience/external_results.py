"""Normalize Detox, Maestro and XCTest reports into one versioned sidecar."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET
from xml.parsers import expat

from ..suite_io import MIB, decode, encode, read, sha
from .contracts import identifier, is_relative_path, write_json_atomic
from .replay import contains_credential_literal

MAX_REPORT_BYTES = MIB
PARSER_VERSION = "2"
SUPPORTED_RUNNERS = {"detox", "maestro", "xctest"}
# The first format is the default. Any other must be named in `report_format`; nothing is guessed.
RUNNER_FORMATS = {
    "detox": ("junit-xml",),
    "maestro": ("junit-xml",),
    # `xctest-summary` is Ashnazg's own small format. `xcresult-tests` is Apple's output of
    # `xcrun xcresulttool get test-results tests`.
    "xctest": ("xctest-summary", "xcresult-tests"),
}
MAX_EXECUTIONS = 16
RECORD_STATUSES = {"passed", "failed", "skipped", "error"}
_FAILED = {"failed", "error"}
# Every maestro.cli.model.FlowStatus value in Maestro 2.14.0. Only SUCCESS is a pass.
_MAESTRO_STATUSES = {"SUCCESS": "passed", "ERROR": "error"} | dict.fromkeys(
    ("PENDING", "PREPARING", "INSTALLING", "RUNNING", "CANCELED", "STOPPED", "WARNING"), "unknown")
# TestResult and TestNodeType from `xcrun xcresulttool help get test-results tests`.
_XCRESULT_STATUSES = {"Passed": "passed", "Failed": "failed", "Skipped": "skipped",
                      "Expected Failure": "expected_failure", "unknown": "unknown"}
_XCRESULT_CONTAINERS = {"Test Plan", "Unit test bundle", "UI test bundle", "Test Suite"}
_XCRESULT_ATTEMPTS = {"Repetition", "Test Case Run"}
_XCRESULT_DETAILS = {"Failure Message", "Source Code Reference", "Attachment", "Expression", "Test Value",
                     "Runtime Warning", "Skip Message", "Expected Failure"}
_XCRESULT_WORST_FIRST = ("failed", "unknown", "skipped", "expected_failure", "passed")
MAX_XCRESULT_DEPTH = 32
MAX_XCRESULT_NODES = 20_000
# Anything else in a report is rejected, because it can hold a result this parser would miss.
_JUNIT_PARTS = {"testsuites": {"testsuite"}, "testsuite": {"testcase"}, "testcase": {"failure", "error", "skipped"}}
_JUNIT_EXTRAS = {"properties", "system-out", "system-err"}
_RUNNER_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+/() -]{0,255}\Z")
_PERSONAL_RE = re.compile(r"@|[0-9]{7}")
_STAND_IN_RE = re.compile(r"name-[0-9a-f]{16}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_REQUEST_KEYS = {
    "schema",
    "runner",
    "run_id",
    "expected_cases",
    "exit_code",
    "executions",
    "report",
    "reports",
    "report_format",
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


def _runner_id(value: Any) -> str:
    """Return a runner's own test name, or a stable stand-in if a report must not repeat it.

    Ordinary names hold quotes and commas, or words such as "password". `test.each` puts values such as
    an address or a phone number into them. One name is no reason to reject every other result, so it is
    replaced by a digest that `case_map` can still match.
    """

    try:
        if isinstance(value, str) and _PERSONAL_RE.search(value) and _STAND_IN_RE.match(value) is None:
            raise ValueError("runner test identifier may hold personal data")
        return _safe_runner_id(value)
    except ValueError:
        if not isinstance(value, str) or not value.strip():
            raise
        return f"name-{sha(value.encode('utf-8'))[:16]}"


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


def _refuse_dtd(*_: Any) -> None:
    raise ValueError("XML DTD and entity declarations are not allowed")


def _declared(element: ET.Element, name: str) -> int | None:
    raw = element.get(name)
    if raw is None:
        return None
    if re.fullmatch(r"[0-9]{1,9}", raw) is None:
        raise ValueError("JUnit counts must be non-negative integers")
    return int(raw)


def _check_totals(element: ET.Element, records: list[dict[str, Any]]) -> None:
    """Reject a suite or report that announces more than it lists. It is cut off or misread."""

    failed = sum(record["status"] in _FAILED for record in records)
    errors = _declared(element, "errors") or 0
    failures = _declared(element, "failures")
    if (_declared(element, "tests") or 0) > len(records):
        raise ValueError("JUnit report declares cases it does not list")
    if (errors if failures is None else failures + errors) > failed:
        raise ValueError("JUnit report declares failures it does not list")
    if (_declared(element, "skipped") or 0) > sum(record["status"] == "skipped" for record in records):
        raise ValueError("JUnit report declares skipped cases it does not list")


def _parse_junit(raw_bytes: bytes, *, runner: str) -> list[dict[str, Any]]:
    if len(raw_bytes) > MAX_REPORT_BYTES:
        raise ValueError("external report exceeds size limit")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("external JUnit report must be valid UTF-8") from exc
    # A text search would also find a web page that a test printed to the console.
    scanner = expat.ParserCreate()
    scanner.StartDoctypeDeclHandler = _refuse_dtd
    try:
        scanner.Parse(text, True)
        root = ET.fromstring(text)
    except (ET.ParseError, expat.ExpatError) as exc:
        raise ValueError("malformed JUnit XML report") from exc

    if root.tag not in {"testsuite", "testsuites"}:
        raise ValueError("expected <testsuite> or <testsuites> root element")
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    for element in (root, *suites, *(case for suite in suites for case in suite.findall("testcase"))):
        for child in element:
            if child.tag not in _JUNIT_PARTS[element.tag] | _JUNIT_EXTRAS:
                raise ValueError("nested JUnit test suites are not supported" if child.tag == "testsuite"
                                 else "JUnit report holds an element that is not supported")

    records: list[dict[str, Any]] = []
    instant: set[int] = set()
    for suite in suites:
        before = len(records)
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
            runner_case_id = _runner_id(primary)
            aliases = [_runner_id(candidate) for candidate in (primary, raw_id, name) if candidate]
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
            native_status = case.get("status") if runner == "maestro" else None
            if native_status is not None:
                if native_status not in _MAESTRO_STATUSES:
                    raise ValueError("unsupported Maestro flow status")
                expected = _MAESTRO_STATUSES[native_status]
                if status == "passed":
                    status = expected
                elif expected == "passed":
                    raise ValueError("Maestro flow status contradicts its result element")
            if re.fullmatch(r"0+(\.0+)?", case.get("time") or ""):
                instant.add(len(records))
            # One file holds one attempt. The same name twice is two tests, not a retry.
            records.append(
                {
                    "runner_case_id": runner_case_id,
                    "aliases": aliases,
                    "status": status,
                    "attempt": 1,
                    "replica": 0,
                    "failure_type": failure_type,
                }
            )
        listed = records[before:]
        _check_totals(suite, listed)
        uncounted = _uncounted_passes(suite, listed)
        passes = [index for index, record in enumerate(listed, before) if record["status"] == "passed"]
        never_ran = [index for index in passes if index in instant]
        for index in (never_ran if len(never_ran) == uncounted else passes) if uncounted else ():
            records[index].update(status="unknown", uncounted=True)
    if root.tag == "testsuites":
        _check_totals(root, records)
    return records


def _uncounted_passes(suite: ET.Element, records: list[dict[str, Any]]) -> int:
    """Return how many listed cases the suite's own totals leave out although they show no failure.

    jest-junit lists a `test.todo` like a pass and does not count it. It also lists a failed
    `afterAll` hook without counting it, which already reads as a failure.
    """

    tests, failures = _declared(suite, "tests"), _declared(suite, "failures")
    failed = sum(record["status"] in _FAILED for record in records)
    announced = failed if failures is None else failures + (_declared(suite, "errors") or 0)
    return 0 if tests is None else max(0, len(records) - tests - (failed - announced))


def _started_at(raw_bytes: bytes) -> str | None:
    """Earliest suite timestamp of an already parsed JUnit report."""
    stamps = [suite.get("timestamp") or "" for suite in ET.fromstring(raw_bytes).iter("testsuite")]
    # jest-junit writes 1970-01-01 for a suite that never started.
    return min((stamp for stamp in stamps if re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", stamp)
                and not stamp.startswith("1970-01-01")), default=None)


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
        native_id = _safe_runner_id(entry.get("identifier"))
        runner_case_id = _runner_id(native_id)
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
                "aliases": [runner_case_id, _runner_id(native_id.rsplit("/", 1)[-1] or native_id)],
                "status": status,
                "attempt": attempt,
                "replica": replica,
                "failure_type": _safe_failure_type(entry.get("failure_type")),
            }
        )
    return records


def _xcresult_node(value: Any, depth: int, budget: list[int]) -> tuple[str, str, str, list[Any]]:
    budget[0] -= 1
    if depth > MAX_XCRESULT_DEPTH or budget[0] < 0:
        raise ValueError("xcresult test tree exceeds its depth or node limit")
    if not isinstance(value, dict):
        raise ValueError("xcresult test node must be an object")
    kind, name, children = value.get("nodeType"), value.get("name"), value.get("children", [])
    if not isinstance(kind, str) or not isinstance(name, str) or not isinstance(children, list):
        raise ValueError("xcresult test node requires nodeType, name and a children array")
    result = value.get("result", "unknown")
    if not isinstance(result, str) or result not in _XCRESULT_STATUSES:
        raise ValueError("unsupported xcresult test result")
    return kind, name, _XCRESULT_STATUSES[result], children


def _worst(*statuses: str) -> str:
    return min(statuses, key=_XCRESULT_WORST_FIRST.index)


def _xcresult_attempts(value: dict[str, Any], depth: int, budget: list[int]) -> list[tuple[int, str]]:
    """Return (attempt, status) pairs. Several arguments share one attempt and the worst result wins.

    A node's children never outvote it: its last attempt is at most as good as its own result.
    """

    _, _, status, children = _xcresult_node(value, depth, budget)
    nested = []
    for child in children:
        kind = _xcresult_node(child, depth + 1, budget)[0]
        if kind in _XCRESULT_ATTEMPTS or kind == "Arguments":
            nested.append((kind, child))
        elif kind not in _XCRESULT_DETAILS:
            raise ValueError("unsupported xcresult node inside a test case")
    if not nested:
        return [(1, status)]
    if len({kind for kind, _ in nested}) != 1:
        raise ValueError("xcresult test case mixes attempts and arguments")
    runs = []
    for _, child in nested:
        *earlier, (attempt, last) = _xcresult_attempts(child, depth + 1, budget)
        runs.append([*earlier, (attempt, _worst(_XCRESULT_STATUSES[child.get("result", "unknown")], last))])
    if nested[0][0] == "Arguments":
        merged: dict[int, list[str]] = {}
        for attempt, result in (pair for run in runs for pair in run):
            merged.setdefault(attempt, []).append(result)
        return [(attempt, _worst(*results)) for attempt, results in sorted(merged.items())]
    pairs = []
    for (_, child), run in zip(nested, runs):
        number = child.get("nodeIdentifier")
        if not isinstance(number, str) or re.fullmatch(r"[1-9][0-9]{0,5}", number) is None or len(run) != 1:
            raise ValueError("xcresult repetition requires a numeric identifier and one result")
        pairs.append((int(number), run[0][1]))
    return sorted(pairs)


def _parse_xcresult(raw_bytes: bytes) -> list[dict[str, Any]]:
    """Parse Apple's test tree. Message, argument and attachment text is never copied."""

    if len(raw_bytes) > MAX_REPORT_BYTES:
        raise ValueError("external report exceeds size limit")
    payload = decode(raw_bytes)
    if not isinstance(payload, dict) or not all(
            isinstance(payload.get(key), list) for key in ("testNodes", "devices", "testPlanConfigurations")):
        raise ValueError("expected xcresulttool test-results JSON")
    configurations = [item.get("configurationId") if isinstance(item, dict) else None
                      for item in payload["testPlanConfigurations"]]
    if any(not isinstance(item, str) for item in configurations) or len(set(configurations)) != len(configurations):
        raise ValueError("xcresult configurations require unique identifiers")
    # Apple does not list them in a fixed order, so replica numbers follow the identifier.
    configurations.sort(key=lambda item: (len(item), item))
    budget = [MAX_XCRESULT_NODES]
    records: list[dict[str, Any]] = []

    def add_case(value: dict[str, Any], bundle: str, depth: int) -> set[str]:
        _, _, own, children = _xcresult_node(value, depth, budget)
        native_id = value.get("nodeIdentifier")
        if not isinstance(native_id, str) or not bundle:
            raise ValueError("xcresult test case requires an identifier inside a test bundle")
        runner_case_id = _runner_id(f"{bundle}/{native_id}")
        bare = native_id.removesuffix("()")
        aliases = [runner_case_id, *map(_runner_id, (native_id, bare, bare.rsplit("/", 1)[-1] or bare))]
        kinds = {_xcresult_node(child, depth + 1, budget)[0] for child in children}
        if "Device" in kinds:
            raise ValueError("multi-destination xcresult reports are not supported; export one per destination")
        runs = [(0, value)]
        if "Test Plan Configuration" in kinds:
            split = [child for child in children if child["nodeType"] == "Test Plan Configuration"]
            if len(kinds - _XCRESULT_DETAILS) != 1 or any(
                    child.get("nodeIdentifier") not in configurations for child in split):
                raise ValueError("xcresult test case names an unlisted configuration")
            runs = [(configurations.index(child["nodeIdentifier"]), child) for child in split]
        reports = [_XCRESULT_STATUSES[node.get("result", "unknown")] for _, node in runs]
        if _worst(own, *reports) not in reports:
            reports = [own] * len(runs)  # No configuration explains the case's own result, so it counts for all.
        seen = set(reports)
        for (replica, node), reported in zip(runs, reports):
            for attempt, status in _xcresult_attempts(node, depth, budget):
                records.append({
                    "runner_case_id": runner_case_id, "aliases": aliases,
                    "status": status, "attempt": attempt, "replica": replica,
                    "failure_type": None, "reported": reported,
                })
            # A recovered test does not explain a failed suite, so only the final result counts here.
            seen.add(status)
        return seen

    def walk(value: Any, path: tuple[str, ...], bundle: str, depth: int) -> set[str]:
        """Return the results found here and below."""
        kind, name, status, children = _xcresult_node(value, depth, budget)
        if kind == "Test Case":
            return add_case(value, bundle, depth)
        if kind in _XCRESULT_DETAILS:
            return set()
        if kind not in _XCRESULT_CONTAINERS:
            raise ValueError("unsupported xcresult test node type")
        if kind != "Test Plan":
            path = (*path, name)
            bundle = bundle or name
        seen: set[str] = set()
        for child in children:
            seen |= walk(child, path, bundle, depth + 1)
        if status != "passed" and status not in seen:
            # For example a crash in class setup: no case failed, but the suite did.
            suite_id = _runner_id("/".join(path) or name)
            records.append({"runner_case_id": suite_id, "aliases": [suite_id], "attempt": None, "replica": 0,
                            "failure_type": None, "status": "error" if status == "failed" else status,
                            "unconfirmed_suite": status != "failed"})
        return seen | {status}

    for node in payload["testNodes"]:
        walk(node, (), "", 1)
    return records


def parse_report(runner: str, raw: bytes | str | dict[str, Any],
                 report_format: str | None = None) -> tuple[list[dict[str, Any]], str]:
    """Parse an external runner report using the explicitly requested parser."""

    if runner not in SUPPORTED_RUNNERS:
        raise ValueError("unsupported external runner")
    if report_format is None:
        report_format = RUNNER_FORMATS[runner][0]
    if report_format not in RUNNER_FORMATS[runner]:
        raise ValueError("unsupported report format for this runner")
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
    parse = _parse_xcresult if report_format == "xcresult-tests" else _parse_xctest
    return parse(raw_bytes), sha(raw_bytes)


def _parse_executions(runner: str, raws: Any, report_format: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Join one report per runner execution. A case's attempt is the execution that ran it."""

    if not isinstance(raws, list) or not 1 <= len(raws) <= MAX_EXECUTIONS or report_format != "junit-xml":
        raise ValueError(f"reports must list 1 to {MAX_EXECUTIONS} JUnit reports in execution order")
    records: list[dict[str, Any]] = []
    digests: list[str] = []
    previous = None
    for execution, raw in enumerate(raws, 1):
        parsed, digest = parse_report(runner, raw, report_format)
        if digest in digests:
            raise ValueError("reports lists the same report twice")
        started = _started_at(raw.encode("utf-8") if isinstance(raw, str) else bytes(raw))
        if previous is not None and started is not None and started < previous:
            raise ValueError("reports must be listed in execution order")
        previous = started or previous
        digests.append(digest)
        records.extend({**record, "attempt": execution} for record in parsed)
    return records, digests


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
        runner_case_id = _runner_id(_safe_runner_id(entry["id"]))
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
            safe_key = _runner_id(key)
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

    given = [key for key in ("report", "reports", "report_records") if request.get(key) is not None]
    if len(given) != 1:
        raise ValueError("provide exactly one of report, reports or report_records")
    executions = request.get("executions")
    if executions is not None and (type(executions) is not int or not 1 <= executions <= MAX_EXECUTIONS):
        raise ValueError(f"executions must be an integer from 1 to {MAX_EXECUTIONS}")

    if given == ["report_records"]:
        if "report_format" in request or executions is not None:
            raise ValueError("report_format and executions need a runner report")
        parsed_records, source_sha256 = _normalize_records(request["report_records"])
        source_sha256s = [source_sha256]
        report_format = "structured-records"
    else:
        report_format = request.get("report_format", RUNNER_FORMATS[runner][0])
        if report_format not in RUNNER_FORMATS[runner]:
            raise ValueError("unsupported report format for this runner")
        if given == ["reports"]:
            parsed_records, source_sha256s = _parse_executions(runner, request["reports"], report_format)
            source_sha256 = source_sha256s[0] if len(source_sha256s) == 1 else sha(encode(source_sha256s))
        else:
            parsed_records, source_sha256 = parse_report(runner, request["report"], report_format)
            source_sha256s = [source_sha256]

    # `detox test --retries N` restarts Jest, and by default jest-junit overwrites its file each
    # time. A lone Detox report therefore cannot show whether an earlier failure was replaced.
    if executions is not None:
        retry_history = "declared"
    elif report_format in {"structured-records", "xctest-summary", "xcresult-tests"}:
        retry_history = "in_report"
    else:
        retry_history = "unknown" if runner == "detox" else "not_reported"

    expected_sha = request.get("source_sha256")
    if expected_sha is not None:
        if not isinstance(expected_sha, str) or _SHA256_RE.fullmatch(expected_sha) is None:
            raise ValueError("source_sha256 must be 64 lowercase hex characters")
        if expected_sha != source_sha256:
            raise ValueError("source_sha256 mismatch")

    planned_keys = [(case, replica) for case in expected_cases for replica in range(replicas)]
    planned_set = set(planned_keys)
    # A report's names went through `_runner_id`, so a planned name is looked up the same way.
    planned_names = {_runner_id(case): case for case in expected_cases}
    grouped: dict[tuple[str, int], list[dict[str, Any]]] = {key: [] for key in planned_keys}
    unexpected: list[str] = []
    unexpected_failures: list[str] = []
    unconfirmed: list[str] = []
    unplanned_replicas = False

    for rec in parsed_records:
        mapped: str | None = None
        for alias in rec["aliases"]:
            if alias in case_map:
                mapped = case_map[alias]
                break
        if mapped is None:
            for alias in rec["aliases"]:
                if alias in planned_names:
                    mapped = planned_names[alias]
                    break
        key = (mapped, rec["replica"]) if mapped is not None else None
        if key is None or key not in planned_set:
            unexpected.append(rec["runner_case_id"])
            unplanned_replicas = unplanned_replicas or mapped is not None
            if rec["status"] in _FAILED or rec.get("reported") in _FAILED:
                unexpected_failures.append(rec["runner_case_id"])
            # An uncounted case is a `test.todo`: the suite's own totals say that it did not fail.
            if rec.get("unconfirmed_suite") or (
                    "unknown" in (rec["status"], rec.get("reported")) and not rec.get("uncounted")):
                unconfirmed.append(rec["runner_case_id"])
            continue
        grouped[key].append(rec)

    attempts: list[dict[str, Any]] = []
    cases: list[dict[str, Any]] = []
    missing: list[str] = []
    skipped: list[str] = []
    expected_failures: list[str] = []
    collisions: list[dict[str, Any]] = []
    omissions: list[str] = []
    missing_attempt_found = False

    if not expected_cases:
        omissions.append("empty_selection")
    if expected_cases and all(rec.get("unconfirmed_suite") for rec in parsed_records):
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
        # Apple also gives each case one result of its own. A pass needs that result as well.
        reported = {entry["reported"] for _, entry in assigned_entries if "reported" in entry}
        every = reported.union(all_outcomes)
        if len(distinct_ids) > 1 or duplicate_attempt:
            case_outcome = "inconclusive"
        elif final_outcome in _FAILED or reported & _FAILED:
            case_outcome = "failed"
        elif every & _FAILED and final_outcome == "passed" and reported <= {"passed"}:
            case_outcome = "recovered"
        elif every == {"skipped"}:
            skipped.append(label)
            case_outcome = "skipped"
        elif every == {"expected_failure"}:
            expected_failures.append(label)
            case_outcome = "expected_failure"
        elif every == {"passed"}:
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
    if unplanned_replicas:
        omissions.append("unplanned_replicas")
    if executions is not None and executions != len(source_sha256s):
        omissions.append("missing_execution_reports")

    coverage = "complete" if (expected_cases and not omissions) else "incomplete"
    case_outcomes = {row["outcome"] for row in cases}

    if coverage != "complete":
        outcome = "incomplete"
    elif "failed" in case_outcomes or unexpected_failures or exit_code != 0 or cleanup == "failed":
        outcome = "failed"
    elif "recovered" in case_outcomes:
        outcome = "recovered"
    elif case_outcomes != {"passed"} or unconfirmed or cleanup == "unknown" or retry_history == "unknown":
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
            "source_sha256s": source_sha256s,
        },
        "source_sha256": source_sha256,
        "runner_exit_code": exit_code,
        "executions": executions,
        "retry_history": retry_history,
        "expected_cases": expected_cases,
        "replicas": replicas,
        "attempts": attempts,
        "cases": cases,
        "missing": missing,
        "skipped": skipped,
        "expected_failures": expected_failures,
        "collisions": collisions,
        "unexpected": sorted(set(unexpected)),
        "unexpected_failures": sorted(set(unexpected_failures)),
        "unconfirmed": sorted(set(unconfirmed)),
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


def read_beside(base_dir: Path, relative: Any, limit: int = MAX_REPORT_BYTES) -> bytes:
    """Read one bounded regular file below *base_dir* without following a symlink."""

    if not is_relative_path(relative):
        raise ValueError("report_path must be a safe relative path")
    current = base_dir
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("report_path must not traverse a symlink")
    if not current.resolve().is_relative_to(base_dir.resolve()):
        raise ValueError("report_path escapes request directory")
    return read(current, limit)


def load_request(path: str | Path) -> dict[str, Any]:
    """Read a bounded external-results request JSON and optional relative report files."""

    source = Path(path)
    payload = decode(read(source, MAX_REPORT_BYTES))
    if not isinstance(payload, dict):
        raise ValueError("external results request must be a JSON object")
    named = {"report_path", "report_paths"} & payload.keys()
    if not named:
        return payload
    if len(named) > 1 or payload.keys() & {"report", "reports", "report_records"}:
        raise ValueError("provide only one of report_path, report_paths, report, reports or report_records")
    loaded = {key: value for key, value in payload.items() if key not in named}
    if "report_path" in named:
        loaded["report"] = read_beside(source.parent, payload["report_path"]).decode("utf-8")
        return loaded
    paths = payload["report_paths"]
    if not isinstance(paths, list) or not 1 <= len(paths) <= MAX_EXECUTIONS:
        raise ValueError(f"report_paths must list 1 to {MAX_EXECUTIONS} files")
    loaded["reports"] = [read_beside(source.parent, item).decode("utf-8") for item in paths]
    return loaded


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
