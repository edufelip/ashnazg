"""Produce a retained iOS action receipt from an existing x86Sim trial.

This is a read-only adapter for the records written by
``research/x86sim/trial.py --profile``.  It never starts x86Sim, reads a live
session, sends a network request, or guesses a step from a visible target.  A
schema-1 shared flow is mandatory; every retained journey row must match that
flow in order, operation, target and observed details before a normalized
record is emitted.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
import sys
from pathlib import Path
from typing import Any, Mapping

from .contracts import is_relative_path
from .flight_recorder import _png_dimensions
from scripts.flow_spec import PROFILE_BUNDLES, FlowError, FlowStep, parse_flow, resolve_flow
from scripts.suite_io import decode, encode, read, sha


MAX_JSON_BYTES = 64 * 1024 * 1024
MAX_STEPS = 256
_ROW_STATUS = {"pass": "passed", "fail": "failed", "inconclusive": "inconclusive"}
_PROFILE_STAGES = (
    "preflight", "created", "booted", "services_ready", "install_requested", "installed",
    "launch_requested", "launch_returned", "foreground", "test_ready", "flow_done", "stopped", "cleaned",
)
_TRIAL_NAME = re.compile(r"ax[0-9a-f]{4}\Z")
_ERROR_FIELDS = frozenset({"error", "failure", "install_error", "capture_error", "diagnostic_errors"})
_LEGACY_ACTION = {
    "tap": "tap_id",
    "assert_visible": "assert_visible",
    "assert_absent": "assert_absent",
    "assert_text": "assert_text",
    "text": "text",
    "key": "key",
    "screenshot": "screenshot",
}


class IosObservationError(ValueError):
    """The retained iOS trial cannot prove the supplied flow."""


def _json(path: Path, *, limit: int = MAX_JSON_BYTES) -> Any:
    if path.is_symlink() or not path.is_file():
        raise IosObservationError(f"iOS evidence file is missing or unsafe: {path.name}")
    try:
        return decode(read(path, limit))
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        raise IosObservationError(f"iOS evidence file is malformed: {path.name}") from exc


def _safe_trial(path: str | Path) -> Path:
    root = Path(path)
    if root.is_symlink() or not root.is_dir():
        raise IosObservationError("an x86Sim trial directory is required")
    current = root.absolute()
    ancestors = []
    while current != current.parent:
        ancestors.append(current)
        current = current.parent
    ancestors.append(current)
    if any(item.is_symlink() for item in ancestors):
        raise IosObservationError("x86Sim trial path cannot contain symlinks")
    try:
        root = root.resolve(strict=True)
    except OSError as exc:
        raise IosObservationError("x86Sim trial directory cannot be resolved") from exc
    if root.is_symlink():
        raise IosObservationError("x86Sim trial directory cannot be a symlink")
    return root


def _flow(raw: Mapping[str, Any]) -> tuple[Mapping[str, Any], tuple[FlowStep, ...], str]:
    try:
        parsed = parse_flow(dict(raw))
        resolved = resolve_flow(parsed, "ios")
    except (FlowError, TypeError, ValueError) as exc:
        raise IosObservationError(f"iOS comparison flow is invalid: {exc}") from exc
    # Hash the original, unmodified flow. Platform target overrides do not
    # change the cross-platform action contract.
    return raw, resolved.steps, sha(encode(raw))


def _target(step: FlowStep) -> str | None:
    target = step.target
    if target is None or len(target) != 1:
        return None
    selected = next(iter(target.values()))
    return selected if isinstance(selected, str) else None


def _expected_name(step: FlowStep, legacy_action: str, target: str | None) -> str:
    if step.op == "screenshot":
        name = step.fields.get("name", step.id)
        if not isinstance(name, str) or not name or not is_relative_path(f"{name}.png"):
            raise IosObservationError(f"screenshot step {step.id} has an invalid name")
        return name
    if target is None:
        raise IosObservationError(f"iOS x86Sim adapter cannot identify target for step {step.id}")
    return f"{legacy_action}:{target}"


def _check_row_shape(row: Any, index: int) -> Mapping[str, Any]:
    if not isinstance(row, Mapping):
        raise IosObservationError(f"journey row {index} is not an object")
    if row.get("index") != index:
        raise IosObservationError(f"journey row {index} has a non-sequential index")
    if row.get("status") not in _ROW_STATUS:
        raise IosObservationError(f"journey row {index} has an invalid status")
    if not isinstance(row.get("action"), str) or not isinstance(row.get("name"), str):
        raise IosObservationError(f"journey row {index} has no action name")
    if not isinstance(row.get("details"), Mapping):
        raise IosObservationError(f"journey row {index} has no observation details")
    return row


def _observed_details(step: FlowStep, row: Mapping[str, Any], trial: Path) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Validate a legacy row and keep only bounded, non-secret observations."""

    details = row["details"]
    target = _target(step)
    observed: dict[str, Any] = {}
    frame = None
    if step.op == "assert_visible":
        if details.get("matched") != [target]:
            raise IosObservationError(f"step {step.id} did not observe its exact visible target")
        observed["matched"] = [target]
        for field in ("source", "titles"):
            if field in details:
                value = details[field]
                if field == "source" and not isinstance(value, str):
                    raise IosObservationError(f"step {step.id} has malformed visibility source")
                if field == "titles" and (not isinstance(value, list)
                                           or not all(isinstance(item, str) for item in value)):
                    raise IosObservationError(f"step {step.id} has malformed visibility titles")
                observed[field] = value
    elif step.op == "assert_absent":
        if details.get("id") != target or details.get("absent_from_full_snapshot") is not True:
            raise IosObservationError(f"step {step.id} did not observe exact absence")
        observed.update(id=target, absent_from_full_snapshot=True)
    elif step.op == "tap":
        if (details.get("id") != target or not isinstance(details.get("ref"), str)
                or not details["ref"] or len(details["ref"]) > 256):
            raise IosObservationError(f"step {step.id} did not observe its exact tap target")
        observed["id"] = target
        observed["ref"] = details["ref"]
    elif step.op == "assert_text":
        expected = step.fields.get("equals")
        if (details.get("id") != target or details.get("casefold_equal") is not True
                or details.get("expected_length") != len(expected)
                or type(details.get("observed_length")) is not int
                or details["observed_length"] < 0):
            raise IosObservationError(f"step {step.id} did not observe its exact text target")
        observed.update(id=target, casefold_equal=True, observed_length=details.get("observed_length"))
    elif step.op == "screenshot":
        filename = details.get("file")
        digest = details.get("sha256")
        if not isinstance(filename, str) or not is_relative_path(filename) or not filename.endswith(".png"):
            raise IosObservationError(f"step {step.id} has an invalid screenshot path")
        expected_name = f"{step.fields.get('name', step.id)}.png"
        if filename != expected_name or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise IosObservationError(f"step {step.id} screenshot identity is invalid")
        image = trial / filename
        current = trial
        if any((current := current / part).is_symlink() for part in Path(filename).parts):
            raise IosObservationError(f"step {step.id} screenshot path contains a symlink")
        if image.is_symlink() or not image.is_file():
            raise IosObservationError(f"step {step.id} screenshot file is missing")
        try:
            data = read(image, 16 * 1024 * 1024)
        except (OSError, ValueError) as exc:
            raise IosObservationError(f"step {step.id} screenshot file is not a bounded regular file") from exc
        actual = hashlib.sha256(data).hexdigest()
        if actual != digest:
            raise IosObservationError(f"step {step.id} screenshot hash does not match its file")
        try:
            dimensions = list(_png_dimensions(data))
        except (ValueError, struct.error) as exc:
            raise IosObservationError(f"step {step.id} screenshot is not a retained PNG") from exc
        observed.update(file=filename, sha256=digest, dimensions=dimensions)
        frame = {"path": filename, "sha256": digest, "dimensions": dimensions}
    elif step.op in {"text", "key"}:
        # These operations are not part of the signed-out profiles, but retain
        # only the bounded fact that the legacy driver reported completion.
        if step.op == "text":
            value = step.fields.get("value")
            per_key = details.get("per_key")
            if (not isinstance(value, str) or details.get("keys") != len(value)
                    or type(details.get("readback")) is not bool
                    or not isinstance(per_key, list) or len(per_key) != len(value)):
                raise IosObservationError(f"step {step.id} has incomplete text observations")
            for index, item in enumerate(per_key):
                if not isinstance(item, Mapping) or item.get("index") != index:
                    raise IosObservationError(f"step {step.id} has malformed text observations")
                if details["readback"] is True and item.get("casefold_equal") is not True:
                    raise IosObservationError(f"step {step.id} text readback did not match")
            observed.update(keys=len(value), readback=details["readback"])
            return observed, frame
        observed["completed"] = True
    else:
        raise IosObservationError(f"unsupported iOS x86Sim flow operation: {step.op}")
    return observed, frame


def _cleanup(result: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    stages = result.get("stages")
    if not isinstance(stages, Mapping):
        return {"state": "unknown", "verified": False}, False
    values = {key: stages.get(key) for key in ("test_ready", "flow_done", "stopped", "cleaned")}
    all_values = [stages.get(key) for key in _PROFILE_STAGES]
    numeric = all(type(value) in (int, float) for value in all_values)
    ordered = numeric and all(left <= right for left, right in zip(all_values, all_values[1:]))
    clean = bool(ordered)
    return {"state": "clean" if clean else "unknown", "verified": clean}, clean


def _build_identity(result: Mapping[str, Any]) -> dict[str, Any]:
    bundle = result.get("bundle")
    if not isinstance(bundle, str) or not bundle or "/" in bundle or "\\" in bundle:
        raise IosObservationError("iOS result has no bounded bundle identity")
    executable = result.get("executable")
    if (not isinstance(executable, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_. -]{0,255}", executable)
            or executable in {".", "..", "main.jsbundle"} or "/" in executable
            or "\\" in executable or "\x00" in executable):
        raise IosObservationError("iOS result has no bounded executable identity")
    hashes = result.get("sha256")
    if not isinstance(hashes, Mapping) or not hashes:
        raise IosObservationError("iOS result has no app identity hashes")
    if set(hashes) != {executable, "main.jsbundle"}:
        raise IosObservationError("iOS result app identity hashes are incomplete")
    clean = {}
    for name, digest in hashes.items():
        if not isinstance(name, str) or name not in {executable, "main.jsbundle"} or not isinstance(digest, str) \
                or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise IosObservationError("iOS result has malformed app identity hashes")
        clean[name] = digest
    return {"bundle_id": bundle, "executable": executable, "sha256": clean}


def produce_ios_observation(source: str | Path, flow: Mapping[str, Any]) -> dict[str, Any]:
    """Convert one completed x86Sim trial into a strict action receipt."""

    trial = _safe_trial(source)
    raw_flow, steps, flow_digest = _flow(flow)
    result = _json(trial / "result.json")
    evidence = _json(trial / "journey-evidence.json")
    if not isinstance(result, Mapping) or not isinstance(evidence, Mapping):
        raise IosObservationError("iOS trial receipts must be objects")
    if result.get("device") != trial.name or _TRIAL_NAME.fullmatch(trial.name) is None:
        raise IosObservationError("iOS trial device identity does not match its directory")
    if _ERROR_FIELDS.intersection(result):
        raise IosObservationError("iOS trial contains a lifecycle or capture error")
    stages = result.get("stages")
    if not isinstance(stages, Mapping) or list(stages) != list(_PROFILE_STAGES):
        raise IosObservationError("iOS trial lifecycle stages are not one clean profile trial")
    journey = result.get("journey")
    if not isinstance(journey, list) or not journey or len(journey) != len(steps) or len(journey) > MAX_STEPS:
        raise IosObservationError("iOS trial journey does not have the flow's exact step count")
    if evidence.get("steps") != journey or set(evidence) != {"steps"}:
        raise IosObservationError("journey-evidence.json does not exactly match result.json")
    identity = _build_identity(result)
    expected_bundle = PROFILE_BUNDLES.get(raw_flow.get("case_id"))
    if expected_bundle is not None and identity["bundle_id"] != expected_bundle:
        raise IosObservationError("iOS trial bundle does not match the comparison flow")
    expected_profile = raw_flow.get("case_id", "")
    if isinstance(expected_profile, str) and expected_profile.startswith("profile."):
        expected_profile = expected_profile[len("profile."):].removesuffix(".signed_out")
    if not isinstance(result.get("profile"), str) or result.get("profile") != expected_profile:
        raise IosObservationError("iOS trial profile does not match the comparison flow")
    first_target = _target(steps[0]) if steps else None
    if (result.get("visible_targets") != [first_target]
            or not isinstance(result.get("last_visible_ids"), list)
            or first_target not in result["last_visible_ids"]):
        raise IosObservationError("iOS trial did not retain its verified initial target")
    actions: list[dict[str, Any]] = []
    assertions: list[dict[str, Any]] = []
    frames: list[dict[str, Any]] = []
    statuses: list[str] = []
    for index, (step, raw_row) in enumerate(zip(steps, journey)):
        row = _check_row_shape(raw_row, index)
        legacy_action = _LEGACY_ACTION.get(step.op)
        if legacy_action is None or row["action"] != legacy_action:
            raise IosObservationError(f"journey step {index} operation does not match flow step {step.id}")
        expected_name = _expected_name(step, legacy_action, _target(step))
        if row["name"] != expected_name:
            raise IosObservationError(f"journey step {index} name does not match flow step {step.id}")
        status = _ROW_STATUS[row["status"]]
        if row["status"] == "pass":
            observed, frame = _observed_details(step, row, trial)
        else:
            # Preserve a non-passing step without manufacturing the expected
            # observation.  The retained source remains the authority for its
            # bounded error/details, while this normalized projection stays
            # safe for comparison and is necessarily non-passing.
            observed, frame = {"legacy_status": row["status"]}, None
        statuses.append(status)
        action = {"id": step.id, "op": step.op, "status": status, "observed": observed}
        actions.append(action)
        if step.op.startswith("assert_"):
            assertions.append({"id": step.id, "status": status})
        if frame is not None:
            frames.append({"step_id": step.id, **frame})
    cleanup, cleanup_verified = _cleanup(result)
    result_status = result.get("result")
    if result_status == "failed":
        final_status = "failed"
    elif result_status not in {"pass", "inconclusive"}:
        final_status = "failed" if any(status == "failed" for status in statuses) else "inconclusive"
    elif any(status == "failed" for status in statuses):
        final_status = "failed"
    elif any(status == "inconclusive" for status in statuses) or result_status == "inconclusive":
        final_status = "inconclusive"
    else:
        final_status = "passed"
    record: dict[str, Any] = {
        "schema": 1,
        "record_kind": "ios_qualification_record",
        "source_kind": "ios_x86sim_qualification",
        "platform": "ios",
        "retained_observation": True,
        "case_id": raw_flow.get("case_id"),
        "flow_sha256": flow_digest,
        "status": final_status,
        "assertions": assertions,
        "asserted_action_ids": [item["id"] for item in assertions],
        "actions": actions,
        "cleanup": cleanup,
        "cleanup_verified": cleanup_verified,
        "app_identity": identity,
        "bundle": identity["bundle_id"],
        "executable": identity["executable"],
        "sha256": identity["sha256"],
        "profile": result.get("profile"),
        "frames": frames,
        "source": {"kind": "x86sim_trial", "files": ["result.json", "journey-evidence.json"]},
    }
    if frames:
        record["frame"] = frames[-1]
    return record


def _read_flow(path: Path) -> Mapping[str, Any]:
    value = _json(path)
    if not isinstance(value, Mapping):
        raise IosObservationError("flow file must contain an object")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="produce an offline iOS action receipt from a retained x86Sim trial")
    parser.add_argument("trial", type=Path)
    parser.add_argument("--flow", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(produce_ios_observation(args.trial, _read_flow(args.flow)),
                         sort_keys=True, indent=2, ensure_ascii=False))
        return 0
    except (IosObservationError, OSError, ValueError) as exc:
        print(json.dumps({"schema": 1, "status": "failed", "error": str(exc)}, sort_keys=True),
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

