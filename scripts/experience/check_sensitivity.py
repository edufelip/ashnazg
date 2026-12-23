"""Measure whether a frozen assertion set catches deliberately injected faults."""

from __future__ import annotations

from typing import Any

from .contracts import identifier
from .replay import contains_credential_literal

_REQUEST_KEYS = {
    "schema",
    "assertions",
    "fault_assertions",
    "clean_control",
    "injections",
}
_CONTROL_KEYS = {"status", "assertions", "fired_faults"}
_CONTROL_REQUIRED = {"status", "assertions"}
_INJECTION_KEYS = {
    "fault_id",
    "fired",
    "status",
    "assertions",
    "attempt",
    "crash_reason",
}
_INJECTION_REQUIRED = {"fault_id", "fired", "status", "assertions"}
_ASSERTION_KEYS = {"id", "status"}
_RUN_STATUSES = {"passed", "failed", "crashed", "inconclusive"}
_ASSERTION_STATUSES = {"passed", "failed", "inconclusive"}


def _safe_id(value: Any, name: str) -> str:
    safe = identifier(value)
    if contains_credential_literal(safe):
        raise ValueError(f"credential-like identifier in {name}")
    return safe


def _validate_assertions(
    raw: Any,
    declared: set[str],
    *,
    require_complete: bool,
    context: str,
) -> dict[str, str]:
    if not isinstance(raw, list):
        raise ValueError(f"{context} assertions must be a list")
    observed: dict[str, str] = {}
    for entry in raw:
        if not isinstance(entry, dict) or entry.keys() != _ASSERTION_KEYS:
            raise ValueError(f"{context} assertion entry requires exact keys id and status")
        assertion_id = _safe_id(entry["id"], f"{context}.assertions.id")
        if assertion_id not in declared:
            raise ValueError(f"unknown assertion id in {context}: {assertion_id}")
        if assertion_id in observed:
            raise ValueError(f"duplicate assertion id in {context}: {assertion_id}")
        status = entry["status"]
        if not isinstance(status, str) or status not in _ASSERTION_STATUSES:
            raise ValueError(f"invalid assertion status in {context}: {status}")
        observed[assertion_id] = status
    if require_complete and observed.keys() != declared:
        missing = sorted(declared - observed.keys())
        raise ValueError(f"{context} missing declared assertions: {', '.join(missing)}")
    return observed


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Classify each declared fault against a clean control and first-attempt injections."""

    if not isinstance(request, dict) or request.keys() != _REQUEST_KEYS:
        raise ValueError("invalid check sensitivity request keys")
    if type(request.get("schema")) is not int or request["schema"] != 1:
        raise ValueError("check sensitivity request requires schema 1")

    raw_assertions = request["assertions"]
    if not isinstance(raw_assertions, list) or not raw_assertions:
        raise ValueError("assertions must be a non-empty list")
    assertions: list[str] = []
    declared_assertions: set[str] = set()
    for item in raw_assertions:
        safe = _safe_id(item, "assertions")
        if safe in declared_assertions:
            raise ValueError(f"duplicate assertion id: {safe}")
        assertions.append(safe)
        declared_assertions.add(safe)

    raw_fault_map = request["fault_assertions"]
    if not isinstance(raw_fault_map, dict) or not raw_fault_map:
        raise ValueError("fault_assertions must be a non-empty object")
    fault_assertions: dict[str, str] = {}
    for raw_fault_id, raw_expected in raw_fault_map.items():
        fault_id = _safe_id(raw_fault_id, "fault_assertions")
        expected_id = _safe_id(raw_expected, "fault_assertions.value")
        if expected_id not in declared_assertions:
            raise ValueError(f"fault {fault_id} references unknown assertion {expected_id}")
        fault_assertions[fault_id] = expected_id

    raw_control = request["clean_control"]
    if (
        not isinstance(raw_control, dict)
        or not _CONTROL_REQUIRED <= raw_control.keys()
        or raw_control.keys() - _CONTROL_KEYS
    ):
        raise ValueError("invalid clean_control object")
    control_status = raw_control["status"]
    if not isinstance(control_status, str) or control_status not in _RUN_STATUSES:
        raise ValueError(f"invalid clean_control status: {control_status}")
    control_assertions = _validate_assertions(
        raw_control["assertions"],
        declared_assertions,
        require_complete=True,
        context="clean_control",
    )
    raw_fired_faults = raw_control.get("fired_faults", [])
    if not isinstance(raw_fired_faults, list):
        raise ValueError("clean_control.fired_faults must be a list")
    fired_faults = [_safe_id(item, "clean_control.fired_faults") for item in raw_fired_faults]

    raw_injections = request["injections"]
    if not isinstance(raw_injections, list):
        raise ValueError("injections must be a list")

    first_attempts: dict[str, dict[str, Any]] = {}
    seen_attempts: set[tuple[str, int]] = set()
    for index, entry in enumerate(raw_injections):
        if (
            not isinstance(entry, dict)
            or not _INJECTION_REQUIRED <= entry.keys()
            or entry.keys() - _INJECTION_KEYS
        ):
            raise ValueError(f"invalid injection entry at index {index}")
        fault_id = _safe_id(entry["fault_id"], "injections.fault_id")
        if fault_id not in fault_assertions:
            raise ValueError(f"unknown fault_id in injections: {fault_id}")
        fired = entry["fired"]
        if type(fired) is not bool:
            raise ValueError(f"injection {fault_id} fired flag must be boolean")
        status = entry["status"]
        if not isinstance(status, str) or status not in _RUN_STATUSES:
            raise ValueError(f"invalid injection status for {fault_id}: {status}")
        if "attempt" in entry:
            attempt = entry["attempt"]
            if type(attempt) is not int or attempt < 1:
                raise ValueError(f"injection {fault_id} attempt must be integer >= 1")
        else:
            attempt = 1
        key = (fault_id, attempt)
        if key in seen_attempts:
            raise ValueError(f"duplicate injection attempt for {fault_id}: attempt {attempt}")
        seen_attempts.add(key)

        if "crash_reason" in entry and entry["crash_reason"] is not None:
            _safe_id(entry["crash_reason"], "injections.crash_reason")

        observed_assertions = _validate_assertions(
            entry["assertions"],
            declared_assertions,
            require_complete=False,
            context=f"injection:{fault_id}:{attempt}",
        )
        if status == "passed" and any(state != "passed" for state in observed_assertions.values()):
            raise ValueError(f"injection {fault_id} cannot report status passed with non-passing assertions")
        if attempt == 1:
            first_attempts[fault_id] = {
                "fault_id": fault_id,
                "fired": fired,
                "status": status,
                "assertions": observed_assertions,
                "attempt": attempt,
            }

    if control_status != "passed":
        control_valid = False
        control_reason: str | None = f"control_status_{control_status}"
    elif fired_faults:
        control_valid = False
        control_reason = "fault_fired_in_control"
    elif any(state != "passed" for state in control_assertions.values()):
        control_valid = False
        control_reason = "control_assertion_not_passed"
    else:
        control_valid = True
        control_reason = None

    rows: list[dict[str, Any]] = []
    detected: list[str] = []
    escaped: list[str] = []
    invalid: list[str] = []
    inconclusive: list[str] = []

    for fault_id, expected_assertion in sorted(fault_assertions.items()):
        injection = first_attempts.get(fault_id)
        if injection is None:
            fired_val: bool | None = None
            status_val: str | None = None
            failed_assertions: list[str] = []
            attempt_val: int | None = None
        else:
            fired_val = injection["fired"]
            status_val = injection["status"]
            failed_assertions = sorted(
                assertion_id
                for assertion_id, state in injection["assertions"].items()
                if state == "failed"
            )
            attempt_val = injection["attempt"]

        if not control_valid:
            classification = "invalid"
            row_reason: str | None = "clean_control_failed"
        elif injection is None:
            classification = "inconclusive"
            row_reason = "missing_injection"
        elif fired_val is not True:
            classification = "invalid"
            row_reason = "fault_not_fired"
        elif status_val == "crashed":
            classification = "invalid"
            row_reason = "unrelated_crash"
        elif status_val == "inconclusive":
            classification = "inconclusive"
            row_reason = "injection_inconclusive"
        elif (
            expected_assertion not in injection["assertions"]
            or injection["assertions"][expected_assertion] == "inconclusive"
        ):
            classification = "inconclusive"
            row_reason = "expected_assertion_unobserved"
        elif injection["assertions"][expected_assertion] == "failed":
            classification = "detected"
            row_reason = None
        else:
            classification = "escaped"
            row_reason = "wrong_assertion_failed" if failed_assertions else "fault_escaped"

        if classification == "detected":
            detected.append(fault_id)
        elif classification == "escaped":
            escaped.append(fault_id)
        elif classification == "invalid":
            invalid.append(fault_id)
        else:
            inconclusive.append(fault_id)

        rows.append(
            {
                "fault_id": fault_id,
                "expected_assertion": expected_assertion,
                "fired": fired_val,
                "status": status_val,
                "failed_assertions": failed_assertions,
                "classification": classification,
                "reason": row_reason,
                "attempt": attempt_val,
            }
        )

    fault_count = len(fault_assertions)
    detected_count = len(detected)
    escaped_count = len(escaped)
    invalid_count = len(invalid)
    inconclusive_count = len(inconclusive)

    if control_valid and detected_count == fault_count:
        outcome = "passed"
        reason: str | None = None
    elif not control_valid:
        outcome = "inconclusive"
        reason = "clean_control_failed"
    elif escaped_count == 0 and invalid_count == 0 and inconclusive_count > 0:
        outcome = "inconclusive"
        reason = "incomplete_matrix"
    else:
        outcome = "failed"
        reason = "fault_escaped" if escaped_count > 0 else "invalid_injection"

    return {
        "schema": 1,
        "clean_control": {
            "valid": control_valid,
            "status": control_status,
            "reason": control_reason,
        },
        "fault_count": fault_count,
        "detected_count": detected_count,
        "escaped_count": escaped_count,
        "invalid_count": invalid_count,
        "inconclusive_count": inconclusive_count,
        "detected": detected,
        "escaped": escaped,
        "invalid": invalid,
        "inconclusive": inconclusive,
        "rows": rows,
        "outcome": outcome,
        "reason": reason,
        "live_execution": "not_performed",
    }
