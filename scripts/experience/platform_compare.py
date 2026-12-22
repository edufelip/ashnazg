"""Evidence-gated comparison of platform observations.

The original :func:`compare_runs` helper compares two already-normalized
objects.  ``compare_retained`` adds the evidence boundary needed for a
cross-platform claim: both sides must be retained records from an accepted
producer, carry the same flow and asserted action IDs, and have independently
verified cleanup.  Tree geometry/labels and screenshot bytes are reported as
presentation evidence; they do not silently change a semantic-equivalence
result.

This module is deliberately offline and read-only.  The loaders only read
bounded JSON and runner artifacts; they never invoke a device, runtime, or
network command.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Mapping

from .contracts import is_relative_path
from .divergence import _pixel_diff


_STATUSES = {"passed", "failed", "blocked", "inconclusive", "unsupported", "canceled",
             "infrastructure_error", "failed_to_record"}
_ASSERTION_STATUSES = _STATUSES | {"not_attempted"}
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+\-]{0,255}\Z")
_MAX_JSON_BYTES = 64 * 1024 * 1024
_MAX_NODES = 4096
_MAX_ASSERTIONS = 4096
_KNOWN_ANDROID_SOURCES = frozenset({"android_suite_artifact", "android_suite", "android_runner"})
_KNOWN_IOS_SOURCES = frozenset({
    "ios_qualification_record", "ios_x86sim_qualification", "ios_independent_record",
    "ios_session_record",
})


def _tree_nodes(tree: Any):
    """Normalize a strict semantic tree, retaining presentation fields too."""

    if (not isinstance(tree, Mapping) or not isinstance(tree.get("nodes"), list)
            or not tree["nodes"] or len(tree["nodes"]) > _MAX_NODES):
        return None, "missing tree"
    nodes = []
    seen: set[str] = set()
    for node in tree["nodes"]:
        if (not isinstance(node, Mapping) or not isinstance(node.get("testId"), str)
                or not node["testId"].strip() or not isinstance(node.get("role"), str)
                or not node["role"].strip() or type(node.get("visible")) is not bool
                or type(node.get("enabled")) is not bool
                or not isinstance(node.get("bounds"), list) or len(node["bounds"]) != 4
                or any(type(value) is not int for value in node["bounds"])
                or node.get("label") is not None and not isinstance(node["label"], str)):
            return None, "malformed tree node"
        test_id = node["testId"]
        if test_id in seen:
            return None, f"duplicate test ID: {test_id}"
        seen.add(test_id)
        label = node.get("label")
        label_hash = hashlib.sha256(label.encode()).hexdigest() if isinstance(label, str) else None
        nodes.append({"test_id": test_id, "role": node.get("role"), "visible": node.get("visible"),
                      "enabled": node.get("enabled"), "bounds": node.get("bounds"),
                      "label_hash": label_hash})
    return sorted(nodes, key=lambda item: item["test_id"]), None


def _semantic_nodes(tree: Any):
    nodes, reason = _tree_nodes(tree)
    if nodes is None:
        return None, reason
    return [{key: node[key] for key in ("test_id", "role", "visible", "enabled")} for node in nodes], None


def _accessibility(left: Mapping[str, Any], right: Mapping[str, Any]) -> dict[str, Any]:
    """Legacy strict accessibility comparison used by ``compare_runs``."""

    a, reason_a = _tree_nodes(left.get("tree"))
    b, reason_b = _tree_nodes(right.get("tree"))
    if a is None or b is None:
        reason = reason_a or reason_b or "missing tree"
        return {"status": "blocked" if reason.startswith("duplicate") else "inconclusive", "reason": reason}
    if a == b:
        return {"status": "passed", "reason": "normalized trees match", "nodes": len(a)}
    return {"status": "failed", "reason": "normalized accessibility trees differ", "base": a, "branch": b}


def _assertion_map(run: Mapping[str, Any]):
    value = run.get("assertions")
    if not isinstance(value, list) or not value or len(value) > _MAX_ASSERTIONS:
        return None
    result = {}
    for item in value:
        if (not isinstance(item, Mapping) or not isinstance(item.get("id"), str)
                or not _ID.fullmatch(item["id"])):
            return None
        if item["id"] in result:
            return None
        if item.get("status") not in _ASSERTION_STATUSES:
            raise ValueError("comparison assertion status is invalid")
        result[item["id"]] = item.get("status")
    return result


def _behavior(left: Mapping[str, Any], right: Mapping[str, Any]) -> dict[str, Any]:
    a, b = _assertion_map(left), _assertion_map(right)
    if a is None or b is None:
        return {"status": "inconclusive", "reason": "missing assertions"}
    if a == b and any(value != "passed" for value in a.values()):
        return {"status": "inconclusive", "reason": "matching non-passing assertions"}
    if a == b:
        return {"status": "passed", "reason": "assertion statuses match", "assertions": a}
    return {"status": "failed", "reason": "assertion statuses differ", "base": a, "branch": b}


def _frame(run: Mapping[str, Any]):
    value = run.get("frame")
    if not isinstance(value, Mapping):
        return None
    path = value.get("path")
    digest = value.get("sha256")
    dimensions = value.get("dimensions")
    if dimensions is None and "width" in value and "height" in value:
        dimensions = [value["width"], value["height"]]
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        return None
    if path is not None and not is_relative_path(path):
        return None
    if dimensions is not None and (not isinstance(dimensions, (list, tuple)) or len(dimensions) != 2
                                   or any(type(item) is not int or item <= 0 for item in dimensions)):
        return None
    return {"path": path, "sha256": digest, "dimensions": dimensions}


def _frame_bytes(root: Path, frame: Mapping[str, Any]) -> tuple[bytes | None, str | None]:
    if frame.get("path") is None:
        return None, "frame file is not retained"
    path = root / frame["path"]
    current = root
    for component in Path(frame["path"]).parts:
        current = current / component
        if current.is_symlink():
            return None, "frame file contains a symlink"
    if path.is_symlink() or not path.is_file():
        return None, "frame file is missing"
    from scripts.suite_io import read
    data = read(path, 16 * 1024 * 1024)
    if hashlib.sha256(data).hexdigest() != frame["sha256"]:
        return None, "frame file hash does not match retained digest"
    return data, None


def _visual(left: Mapping[str, Any], right: Mapping[str, Any], *, base_root: Path | None = None,
            branch_root: Path | None = None) -> dict[str, Any]:
    a, b = _frame(left), _frame(right)
    if a is None or b is None:
        return {"status": "inconclusive", "reason": "missing frame evidence"}
    if a["dimensions"] is None or b["dimensions"] is None:
        return {"status": "inconclusive", "reason": "frame dimensions are missing", "base": a, "branch": b}
    if a["dimensions"] != b["dimensions"]:
        return {"status": "failed", "reason": "frame dimensions differ", "base": a, "branch": b,
                "pixel_diff": {"status": "unavailable", "reason": "frame dimensions differ"}}
    left_bytes = right_bytes = None
    if base_root is not None and branch_root is not None:
        if (base_root.is_symlink() or branch_root.is_symlink()
                or not base_root.is_dir() or not branch_root.is_dir()):
            raise ValueError("comparison frame roots must be regular directories")
        left_bytes, left_error = _frame_bytes(base_root, a)
        right_bytes, right_error = _frame_bytes(branch_root, b)
        if left_error or right_error:
            return {"status": "inconclusive", "reason": left_error or right_error,
                    "base": a, "branch": b,
                    "pixel_diff": {"status": "unavailable", "reason": left_error or right_error}}
    if a["sha256"] != b["sha256"]:
        pixel_diff = {"status": "unavailable", "reason": "raw frame bytes were not opted in"}
        if base_root is not None and branch_root is not None:
            pixel_diff = _pixel_diff(left_bytes, right_bytes)
        return {"status": "failed", "reason": "frame bytes differ", "base": a, "branch": b,
                "pixel_diff": pixel_diff}
    return {"status": "passed", "reason": "frame evidence matches", "frame": a,
            "pixel_diff": {"status": "same", "different_pixels": 0, "ratio": 0.0}}


def compare_runs(base: Mapping[str, Any], branch: Mapping[str, Any], *, base_root: str | Path | None = None,
                 branch_root: str | Path | None = None) -> dict[str, Any]:
    """Compare two already-normalized run objects without an evidence claim."""

    if not isinstance(base, Mapping) or not isinstance(branch, Mapping):
        raise ValueError("runs must be objects")
    for run in (base, branch):
        if "status" in run and run["status"] not in _STATUSES:
            raise ValueError("comparison run status is invalid")
    left_root = Path(base_root) if base_root is not None else None
    right_root = Path(branch_root) if branch_root is not None else None
    return {"schema": 1, "platforms": {"base": base.get("platform"), "branch": branch.get("platform")},
            "accessibility": _accessibility(base, branch),
            "behavior": _behavior(base, branch),
            "visual": _visual(base, branch, base_root=left_root, branch_root=right_root),
            "comparison_kind": "evidence_only", "live_execution": "not_performed",
            "live_backend": False, "external_calls": 0}


def _flow_contract(flow: Mapping[str, Any]) -> tuple[str, str, list[str]]:
    if not isinstance(flow, Mapping) or flow.get("schema") != 1 or not isinstance(flow.get("steps"), list):
        raise ValueError("flow must have schema 1 and steps")
    case_id = flow.get("case_id")
    if not isinstance(case_id, str) or not _ID.fullmatch(case_id):
        raise ValueError("flow case_id is invalid")
    ids: list[str] = []
    for step in flow["steps"]:
        if not isinstance(step, Mapping) or not isinstance(step.get("id"), str) or not _ID.fullmatch(step["id"]):
            raise ValueError("flow step ID is invalid")
        if step["id"] in ids:
            raise ValueError("flow contains duplicate step IDs")
        ids.append(step["id"])
    assertions = [step_id for step_id, step in zip(ids, flow["steps"])
                  if isinstance(step.get("op"), str) and step["op"].startswith("assert_")]
    if not assertions:
        raise ValueError("flow must contain an assertion step")
    from scripts.suite_io import encode, sha
    return case_id, sha(encode(flow)), assertions


def _safe_json(path: Path, *, limit: int = _MAX_JSON_BYTES) -> tuple[Any, bytes]:
    from scripts.suite_io import decode, read
    if path.is_symlink() or not path.is_file():
        raise ValueError("observation artifact must be a regular file")
    data = read(path, limit)
    return decode(data), data


def _safe_child(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not is_relative_path(relative):
        raise ValueError("artifact path must be relative")
    target = root.joinpath(*relative.split("/"))
    current = root
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("observation artifact cannot contain symlinks")
    return target


def _frame_from_attachments(receipt: Mapping[str, Any]) -> dict[str, Any] | None:
    attachments = receipt.get("attachments")
    if not isinstance(attachments, list):
        return None
    frames = []
    for item in attachments:
        if not isinstance(item, Mapping) or item.get("kind") != "frame":
            continue
        path, digest = item.get("path"), item.get("sha256")
        if path is not None and not is_relative_path(path):
            raise ValueError("frame attachment path is invalid")
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise ValueError("frame attachment digest is invalid")
        dimensions = item.get("dimensions")
        if (not isinstance(dimensions, list) or len(dimensions) != 2
                or any(type(value) is not int or value <= 0 for value in dimensions)):
            raise ValueError("frame attachment dimensions are invalid")
        frames.append({"path": path, "sha256": digest, "dimensions": dimensions})
    return frames[-1] if frames else None


def _record_assertions(value: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """Accept only observed assertion/action records, never target lists."""

    candidates = value.get("assertions")
    if candidates is None:
        for key in ("asserted_actions", "actions", "checkpoints", "observations", "journey"):
            if isinstance(value.get(key), list):
                candidates = value[key]
                break
    if not isinstance(candidates, list) or not candidates or len(candidates) > _MAX_ASSERTIONS:
        return None
    result = []
    seen: set[str] = set()
    for item in candidates:
        if not isinstance(item, Mapping):
            return None
        identifier = item.get("id", item.get("assertion_id", item.get("action_id")))
        status = item.get("status", item.get("result"))
        if (not isinstance(identifier, str) or not _ID.fullmatch(identifier)
                or identifier in seen or status not in _ASSERTION_STATUSES):
            return None
        seen.add(identifier)
        result.append({"id": identifier, "status": status})
    return result


def _valid_id_list(value: Any) -> bool:
    return (isinstance(value, list) and bool(value) and len(value) <= _MAX_ASSERTIONS
            and all(isinstance(item, str) and _ID.fullmatch(item) for item in value)
            and len(set(value)) == len(value))


def _retained_record(value: Mapping[str, Any], *, platform: str, source_kind: str,
                     flow: Mapping[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("retained observation must be an object")
    observed_platform = value.get("platform", platform)
    if observed_platform != platform:
        raise ValueError(f"observation platform must be {platform}")
    case_id = value.get("case_id")
    expected_case, expected_flow, expected_ids = (None, None, None)
    if flow is not None:
        expected_case, expected_flow, expected_ids = _flow_contract(flow)
        if case_id is None:
            case_id = expected_case
        elif case_id != expected_case:
            raise ValueError("observation case_id does not match flow")
    if not isinstance(case_id, str) or not _ID.fullmatch(case_id):
        raise ValueError("observation case_id is required")
    digest = value.get("flow_sha256")
    if digest is None and isinstance(value.get("flow"), Mapping):
        _, digest, _ = _flow_contract(value["flow"])
    if digest is None:
        digest = expected_flow
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise ValueError("retained observation requires flow_sha256")
    if expected_flow is not None and digest != expected_flow:
        raise ValueError("observation flow_sha256 does not match flow")
    assertions = _record_assertions(value)
    ids = [item["id"] for item in assertions] if assertions else None
    declared_ids = value.get("asserted_action_ids")
    if declared_ids is not None:
        if (not isinstance(declared_ids, list) or not declared_ids or len(declared_ids) > _MAX_ASSERTIONS
                or any(not isinstance(item, str) or not _ID.fullmatch(item) for item in declared_ids)
                or len(set(declared_ids)) != len(declared_ids)):
            raise ValueError("asserted_action_ids are invalid")
        if ids is not None and ids != declared_ids:
            raise ValueError("asserted_action_ids do not match assertions")
        ids = list(declared_ids)
    status = value.get("status")
    if status not in _STATUSES:
        raise ValueError("retained observation status is invalid")
    if expected_ids is not None and ids is not None and ids != expected_ids:
        partial = status != "passed" and ids == expected_ids[:len(ids)]
        if not partial:
            raise ValueError("observed assertion IDs do not match flow")
    cleanup_verified = value.get("cleanup_verified")
    cleanup = value.get("cleanup")
    if cleanup_verified is None and isinstance(cleanup, Mapping):
        cleanup_verified = cleanup.get("verified")
        if cleanup_verified is None:
            cleanup_verified = cleanup.get("verified_absent")
        if cleanup_verified is None and cleanup.get("state") == "clean":
            cleanup_verified = True
        if cleanup_verified is None and cleanup.get("simulator_deleted") is True:
            cleanup_verified = True
    result = dict(value)
    result.update(platform=platform, source_kind=source_kind, case_id=case_id,
                  flow_sha256=digest, retained_observation=value.get("retained_observation") is True,
                  cleanup_verified=cleanup_verified is True)
    if assertions is not None:
        result["assertions"] = assertions
        result["asserted_action_ids"] = ids
    elif ids is not None:
        result["asserted_action_ids"] = ids
    if expected_ids is not None:
        result["expected_asserted_action_ids"] = expected_ids
    return result


def load_android_retained(source: str | Path, *, case_id: str | None = None,
                          replica: int = 0, flow: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Load one independently verified Android suite result."""

    path = Path(source)
    if path.is_file():
        value, _ = _safe_json(path)
        return _retained_record(value, platform="android",
                                source_kind=value.get("source_kind", "android_suite_artifact"), flow=flow)
    if path.is_symlink() or not path.is_dir():
        raise ValueError("Android retained source must be a suite directory or JSON record")
    manifest_path = _safe_child(path, "manifest.json")
    manifest, manifest_bytes = _safe_json(manifest_path)
    if not isinstance(manifest, Mapping):
        raise ValueError("Android suite manifest must be an object")
    from scripts.suite_evidence import verify
    from scripts.suite_io import sha
    if manifest.get("platform") != "android":
        raise ValueError("Android suite manifest has the wrong platform")
    run_id = manifest.get("run_id")
    manifest_digest = sha(manifest_bytes)
    verdict = verify(path, run_id, manifest_digest)
    if verdict.get("status") not in _STATUSES:
        raise ValueError("Android suite verifier returned an invalid status")
    entries = manifest.get("entries")
    if not isinstance(entries, list):
        raise ValueError("Android suite manifest has no entries")
    selected = None
    for index, entry in enumerate(entries):
        if (isinstance(entry, list) and len(entry) == 2 and entry[1] == replica
                and (case_id is None or entry[0] == case_id)):
            selected = (index, entry[0])
            break
    if selected is None:
        raise ValueError("Android suite case/replica was not found")
    index, selected_case = selected
    assignment, _ = _safe_json(_safe_child(path, f"{index}.assigned"))
    result, _ = _safe_json(_safe_child(path, f"{index}.result"))
    cleanup, _ = _safe_json(_safe_child(path, f"{index}.cleanup"))
    recording_root = _safe_child(path, f"recordings/{index}")
    if recording_root.is_symlink() or not recording_root.is_dir():
        raise ValueError("Android recording directory is missing")
    receipt, _ = _safe_json(_safe_child(recording_root, "receipt.json"))
    if not isinstance(result, Mapping) or not isinstance(cleanup, Mapping) or not isinstance(receipt, Mapping):
        raise ValueError("Android suite record is malformed")
    case = manifest.get("cases", {}).get(selected_case)
    if not isinstance(case, Mapping):
        raise ValueError("Android suite case is missing")
    sidecar_path = _safe_child(path, f"{index}.status.json")
    sidecar = {}
    if sidecar_path.exists():
        sidecar, _ = _safe_json(sidecar_path)
        if not isinstance(sidecar, Mapping):
            raise ValueError("Android status sidecar is malformed")
    sidecar_status = sidecar.get("status") if isinstance(sidecar.get("status"), Mapping) else {}
    frame = _frame_from_attachments(receipt)
    receipt_assertions = receipt.get("assertions")
    observed_ids = None
    if isinstance(receipt_assertions, list):
        candidate_ids = [item.get("id") for item in receipt_assertions if isinstance(item, Mapping)]
        if len(candidate_ids) == len(receipt_assertions) and _valid_id_list(candidate_ids):
            observed_ids = candidate_ids
    source_record: dict[str, Any] = {
        "platform": "android", "source_kind": "android_suite_artifact",
        "retained_observation": True,
        "status": result.get("status"), "case_id": selected_case,
        "replica": replica, "flow_sha256": case.get("flow_sha256"),
        "assertions": receipt.get("assertions"),
        "asserted_action_ids": observed_ids,
        "cleanup": cleanup, "cleanup_verified": cleanup.get("verified") is True,
        "tree": sidecar.get("tree", sidecar_status.get("tree", result.get("tree", receipt.get("tree")))),
        "frame": frame, "recording_verified": True,
        "suite_verdict": verdict.get("status"),
        # Recorder attachment paths are relative to recordings/<index>, not
        # the suite root. Keep this private root out of the JSON report.
        "_artifact_root": recording_root,
    }
    if not isinstance(assignment, Mapping) or assignment.get("case_id") != selected_case:
        raise ValueError("Android suite assignment identity is invalid")
    return _retained_record(source_record, platform="android",
                            source_kind="android_suite_artifact",
                            flow=flow if flow is not None else case.get("flow"))


def _find_ios_record(path: Path) -> tuple[Path, Path]:
    if path.is_file():
        return path, path.parent
    if path.is_symlink() or not path.is_dir():
        raise ValueError("iOS retained source must be a record file or directory")
    candidates = [path / name for name in ("record.json", "observation.json", "receipt.json")]
    existing = [candidate for candidate in candidates if candidate.exists()]
    if len(existing) != 1:
        raise ValueError("iOS source must contain exactly one record.json, observation.json, or receipt.json")
    return existing[0], path


def load_ios_observation(source: str | Path, *, flow: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Load an independent iOS qualification-compatible observation."""

    source_path = Path(source)
    # x86Sim profile trials predate the shared comparison receipt.  Convert
    # them only when the caller supplies the explicit schema-1 flow; a result
    # summary by itself is never treated as an observation.
    if source_path.is_dir() and not source_path.is_symlink():
        has_trial_receipts = (source_path / "result.json").is_file() and (source_path / "journey-evidence.json").is_file()
        if has_trial_receipts:
            if flow is None:
                raise ValueError("x86Sim iOS trials require an explicit comparison flow")
            from .ios_observation import IosObservationError, produce_ios_observation
            try:
                result = produce_ios_observation(source_path, flow)
            except IosObservationError as exc:
                raise ValueError(str(exc)) from exc
            result = _retained_record(result, platform="ios", source_kind="ios_x86sim_qualification", flow=flow)
            result["_artifact_root"] = source_path
            return result
    record_path, root = _find_ios_record(source_path)
    value, _ = _safe_json(record_path)
    if not isinstance(value, Mapping):
        raise ValueError("iOS observation must be an object")
    source_kind = value.get("source_kind", "ios_qualification_record")
    if source_kind not in _KNOWN_IOS_SOURCES:
        raise ValueError("iOS observation source_kind is not qualification-compatible")
    result = _retained_record(value, platform="ios", source_kind=source_kind, flow=flow)
    result["_artifact_root"] = root
    return result


def load_retained_observation(source: str | Path, *, platform: str, case_id: str | None = None,
                              replica: int = 0, flow: Mapping[str, Any] | None = None) -> dict[str, Any]:
    if platform == "android":
        return load_android_retained(source, case_id=case_id, replica=replica, flow=flow)
    if platform == "ios":
        return load_ios_observation(source, flow=flow)
    raise ValueError("platform must be android or ios")


def _gate(record: Mapping[str, Any], platform: str) -> list[str]:
    problems = []
    if record.get("platform") != platform:
        problems.append(f"{platform} platform identity is missing")
    expected_sources = _KNOWN_ANDROID_SOURCES if platform == "android" else _KNOWN_IOS_SOURCES
    if record.get("source_kind") not in expected_sources:
        problems.append(f"{platform} source is not a retained producer")
    if record.get("retained_observation") is not True:
        problems.append(f"{platform} retained observation marker is missing")
    if record.get("cleanup_verified") is not True:
        problems.append(f"{platform} cleanup was not independently verified")
    if not isinstance(record.get("flow_sha256"), str) or not _DIGEST.fullmatch(record["flow_sha256"]):
        problems.append(f"{platform} flow_sha256 is missing")
    if record.get("status") not in _STATUSES:
        problems.append(f"{platform} status is invalid")
    if _record_assertions(record) is None and not _valid_id_list(record.get("asserted_action_ids")):
        problems.append(f"{platform} observed asserted action IDs are missing")
    return problems


def _action_compare(base: Mapping[str, Any], branch: Mapping[str, Any], flow: Mapping[str, Any] | None) -> dict[str, Any]:
    base_assertions, branch_assertions = _record_assertions(base), _record_assertions(branch)
    base_ids = [item["id"] for item in base_assertions] if base_assertions else base.get("asserted_action_ids")
    branch_ids = [item["id"] for item in branch_assertions] if branch_assertions else branch.get("asserted_action_ids")
    if not _valid_id_list(base_ids) or not _valid_id_list(branch_ids):
        return {"status": "blocked", "reason": "observed asserted action IDs are missing"}
    if base_ids != branch_ids:
        return {"status": "blocked", "reason": "asserted action IDs differ", "base": base_ids, "branch": branch_ids}
    if base.get("flow_sha256") != branch.get("flow_sha256"):
        return {"status": "blocked", "reason": "flow_sha256 differs",
                "base": base.get("flow_sha256"), "branch": branch.get("flow_sha256")}
    if flow is not None:
        _, digest, expected = _flow_contract(flow)
        if digest != base.get("flow_sha256"):
            return {"status": "blocked", "reason": "observations do not use the supplied flow"}
        if base_ids != expected:
            if (base.get("status") != "passed" and base_ids == expected[:len(base_ids)]
                    and branch_ids == expected[:len(branch_ids)]):
                return {"status": "inconclusive", "reason": "matching partial assertion prefix",
                        "expected": expected, "ids": base_ids}
            return {"status": "blocked", "reason": "asserted action IDs do not match supplied flow",
                    "expected": expected, "observed": base_ids}
    if base_assertions is None or branch_assertions is None:
        return {"status": "inconclusive", "reason": "action IDs exist without observed statuses", "ids": base_ids}
    base_status = {item["id"]: item["status"] for item in base_assertions}
    branch_status = {item["id"]: item["status"] for item in branch_assertions}
    if base_status != branch_status:
        return {"status": "failed", "reason": "asserted action statuses differ", "base": base_status,
                "branch": branch_status, "ids": base_ids}
    if any(status != "passed" for status in base_status.values()):
        return {"status": "inconclusive", "reason": "matching non-passing asserted actions",
                "assertions": base_status, "ids": base_ids}
    return {"status": "passed", "reason": "same asserted action IDs and statuses", "assertions": base_status,
            "ids": base_ids}


def _semantic_compare(base: Mapping[str, Any], branch: Mapping[str, Any]) -> dict[str, Any]:
    left, left_reason = _semantic_nodes(base.get("tree"))
    right, right_reason = _semantic_nodes(branch.get("tree"))
    if left is None or right is None:
        reason = left_reason or right_reason or "missing tree"
        return {"status": "blocked" if reason.startswith("duplicate") else "inconclusive", "reason": reason}
    if left == right:
        return {"status": "passed", "reason": "semantic trees match", "nodes": len(left)}
    return {"status": "failed", "reason": "semantic trees differ", "base": left, "branch": right}


def _presentation_compare(base: Mapping[str, Any], branch: Mapping[str, Any]) -> dict[str, Any]:
    left, left_reason = _tree_nodes(base.get("tree"))
    right, right_reason = _tree_nodes(branch.get("tree"))
    if left is None or right is None:
        reason = left_reason or right_reason or "missing tree"
        return {"status": "blocked" if reason.startswith("duplicate") else "inconclusive", "reason": reason}
    if left == right:
        return {"status": "same", "reason": "bounds and label hashes match", "nodes": len(left)}
    return {"status": "different", "reason": "intentional styling/layout evidence differs", "base": left, "branch": right}


def compare_retained(base: Mapping[str, Any], branch: Mapping[str, Any], *, flow: Mapping[str, Any] | None = None,
                     base_root: str | Path | None = None, branch_root: str | Path | None = None) -> dict[str, Any]:
    """Compare verified Android and iOS observations without a winner score."""

    if not isinstance(base, Mapping) or not isinstance(branch, Mapping):
        raise ValueError("retained observations must be objects")
    base_problems = _gate(base, "android")
    branch_problems = _gate(branch, "ios")
    if base_problems or branch_problems:
        return {
            "schema": 1, "comparison_kind": "retained_platform_observations",
            "platforms": {"base": base.get("platform"), "branch": branch.get("platform")},
            "status": "blocked", "reason": "retained evidence gates are incomplete",
            "gates": {"base": base_problems, "branch": branch_problems},
            "live_execution": "not_performed", "live_backend": False, "external_calls": 0,
        }
    if base.get("case_id") != branch.get("case_id"):
        action = {"status": "blocked", "reason": "case IDs differ"}
    else:
        action = _action_compare(base, branch, flow)
    semantic = _semantic_compare(base, branch)
    presentation = _presentation_compare(base, branch)
    visual = _visual(base, branch, base_root=Path(base_root) if base_root is not None else None,
                     branch_root=Path(branch_root) if branch_root is not None else None)
    outcomes = {"base": base.get("status"), "branch": branch.get("status"),
                "base_suite": base.get("suite_verdict", base.get("status"))}
    unfinished = any(outcome != "passed" for outcome in outcomes.values())
    # Presentation and changed frame bytes are deliberately not semantic
    # failures.  Missing/invalid visual evidence remains inconclusive so the
    # report cannot be mistaken for a complete equivalence claim.
    if action["status"] == "blocked" or semantic["status"] == "blocked":
        status = "blocked"
    elif action["status"] == "failed" or semantic["status"] == "failed":
        status = "failed"
    elif (action["status"] == "inconclusive" or semantic["status"] == "inconclusive"
          or visual["status"] == "inconclusive" or unfinished):
        # A run that failed or was cut short proves nothing about equivalence,
        # even when everything it managed to record matches.
        status = "inconclusive"
    else:
        status = "passed"
    return {
        "schema": 1, "comparison_kind": "retained_platform_observations",
        "platforms": {"base": "android", "branch": "ios"}, "case_id": base.get("case_id"),
        "flow_sha256": base.get("flow_sha256"), "status": status,
        "run_outcomes": outcomes,
        "asserted_actions": action, "semantic_equivalence": semantic,
        "presentation": presentation, "visual": visual,
        "live_execution": "not_performed", "live_backend": False, "external_calls": 0,
    }
