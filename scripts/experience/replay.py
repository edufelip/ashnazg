"""Deterministic flow replay and stable Maestro export."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


_CREDENTIAL_KEYS = {"password", "passwd", "secret", "token", "authorization", "cookie", "api_key", "api-key"}
_CREDENTIAL = re.compile(
    r"(?i)\b(?:password|passwd|secret|token|authorization|bearer|api[-_]?key)\b"
    r"(?:\s*(?:=|:)\s*|\s+)\S"
)


@dataclass(frozen=True)
class _CompatStep:
    id: str
    op: str
    target: dict[str, Any] | None = None
    platforms: dict[str, dict[str, Any]] | None = None


@dataclass(frozen=True)
class _CompatFlow:
    schema: int
    case_id: str
    requires: tuple[str, ...]
    steps: tuple[_CompatStep, ...]


def _compat_parse_flow(value: Mapping[str, Any]) -> _CompatFlow:
    if not isinstance(value, Mapping) or value.get("schema") != 1 or not isinstance(value.get("steps"), list):
        raise ValueError("flow must have schema 1 and steps")
    case_id = value.get("case_id")
    if not isinstance(case_id, str) or not case_id:
        raise ValueError("flow case_id is required")
    steps: list[_CompatStep] = []
    for raw in value["steps"]:
        if not isinstance(raw, Mapping) or not isinstance(raw.get("id"), str) or not isinstance(raw.get("op"), str):
            raise ValueError("flow steps require id and op")
        target = raw.get("target")
        if target is not None and not isinstance(target, Mapping):
            raise ValueError("flow target must be an object")
        platforms = raw.get("platforms", {})
        if not isinstance(platforms, Mapping):
            raise ValueError("platforms must be an object")
        steps.append(_CompatStep(raw["id"], raw["op"], dict(target) if target else None,
                                 {str(key): dict(value) for key, value in platforms.items() if isinstance(value, Mapping)}))
    return _CompatFlow(1, case_id, tuple(value.get("requires", ())), tuple(steps))


def _compat_resolve_flow(flow: _CompatFlow, platform: str):
    source = None
    try:
        source = json.loads(json.dumps({"schema": flow.schema, "case_id": flow.case_id,
                                       "requires": list(flow.requires),
                                       "steps": [{"id": step.id, "op": step.op,
                                                  **({"target": step.target} if step.target else {}),
                                                  **({"platforms": step.platforms} if step.platforms else {})}
                                                  for step in flow.steps]}))
    except TypeError:
        source = None
    resolved: list[_CompatStep] = []
    for step in flow.steps:
        # The fallback intentionally supports only the shared fixture shape;
        # the iOS-owned resolver is authoritative when available.
        target = step.target
        raw_step = next((item for item in source["steps"] if item["id"] == step.id), {}) if source else {}
        override = raw_step.get("platforms", {}).get(platform, {}) if isinstance(raw_step, Mapping) else {}
        if isinstance(override, Mapping) and isinstance(override.get("target"), Mapping):
            target = dict(override["target"])
        resolved.append(_CompatStep(step.id, step.op, dict(target) if target else None, step.platforms))
    return _CompatFlow(flow.schema, flow.case_id, flow.requires, tuple(resolved))


def _resolve(flow_value: Mapping[str, Any], platform: str):
    try:
        from scripts.flow_spec import parse_flow, resolve_flow
    except ImportError:
        return _compat_resolve_flow(_compat_parse_flow(flow_value), platform)
    parsed = parse_flow(flow_value)
    try:
        return resolve_flow(parsed, platform=platform)
    except TypeError:
        return resolve_flow(parsed, platform)


def _strict_json(path: Path) -> tuple[Any, str, bytes]:
    from scripts.suite_io import decode, read, sha

    data = read(path)
    return decode(data), sha(data), data


def load_frozen_flow(source: str | Path, *, case_id: str | None = None,
                     platform: str = "android", capabilities=None,
                     runner_artifact: bool = False, replica: int = 0) -> tuple[dict[str, Any], dict[str, Any]]:
    """Load one flow from a suite-plan directory or an immutable suite manifest.

    Runner result directories are evidence, not replay input, and are rejected
    when they contain a run identity.  This keeps a local replay from silently
    turning an in-progress/live result into a new execution claim.
    """

    if runner_artifact:
        return load_runner_artifact(source, case_id=case_id, platform=platform,
                                    capabilities=capabilities, replica=replica)
    path = Path(source)
    if path.is_symlink():
        raise ValueError("frozen flow source must not be a symlink")
    if path.is_dir():
        manifest_path = path / "manifest.json"
        if manifest_path.exists():
            manifest, digest, data = _strict_json(manifest_path)
            if isinstance(manifest, Mapping) and "run_id" in manifest:
                raise ValueError("runner result is evidence, not a frozen flow suite")
            return _manifest_flow(manifest, digest, data, case_id, platform)
        from scripts.suite_plan import load_cases
        selected_platform = platform or "android"
        cases = load_cases(path, selected_platform, capabilities)
        selected = _select_case(cases, case_id)
        flow = cases[selected]["flow"]
        from scripts.suite_io import encode, sha
        return flow, {"source_kind": "frozen_suite", "case_id": selected,
                      "flow_sha256": sha(encode(flow)), "manifest_sha256": None}
    if not path.is_file():
        raise ValueError("frozen flow source is missing")
    value, digest, data = _strict_json(path)
    if isinstance(value, Mapping) and "cases" in value and "entries" in value:
        if "run_id" in value:
            raise ValueError("runner result is evidence, not a frozen flow manifest")
        return _manifest_flow(value, digest, data, case_id, platform)
    if not isinstance(value, dict):
        raise ValueError("flow must be a JSON object")
    from scripts.suite_io import encode, sha
    return value, {"source_kind": "flow_file", "case_id": value.get("case_id"),
                   "flow_sha256": sha(encode(value)), "source_sha256": digest,
                   "manifest_sha256": None}


def _select_case(cases: Mapping[str, Any], case_id: str | None) -> str:
    if not isinstance(cases, Mapping) or not cases:
        raise ValueError("frozen suite contains no cases")
    if case_id is None:
        if len(cases) != 1:
            raise ValueError("--case is required when a suite has multiple cases")
        case_id = next(iter(cases))
    if not isinstance(case_id, str) or case_id not in cases:
        raise ValueError("unknown frozen suite case")
    return case_id


def _manifest_flow(manifest: Mapping[str, Any], digest: str, data: bytes, case_id: str | None,
                   platform: str) -> tuple[dict[str, Any], dict[str, Any]]:
    from scripts.suite_evidence import check_manifest

    if not isinstance(manifest, Mapping) or manifest.get("schema") != 1:
        raise ValueError("frozen manifest must have schema 1")
    # Re-encode is intentionally not used here: suite_evidence verifies the
    # original bytes and catches duplicate keys / workload hash mismatches.
    # The manifest is only accepted after its expansion and assertion contract
    # have been checked.
    try:
        checked = check_manifest(data, digest)
    except (KeyError, TypeError, AttributeError, IndexError, RecursionError, ValueError) as exc:
        raise ValueError("frozen manifest is invalid") from exc
    selected = _select_case(checked["cases"], case_id)
    flow = checked["cases"][selected].get("flow")
    if not isinstance(flow, dict):
        raise ValueError("frozen manifest case has no flow")
    return flow, {"source_kind": "frozen_manifest", "case_id": selected,
                  "flow_sha256": checked["cases"][selected].get("flow_sha256"),
                  "manifest_sha256": digest}


def contains_credential_literal(value: Any, *, _sensitive: bool = False) -> bool:
    if isinstance(value, Mapping):
        for key, item in value.items():
            key_text = str(key).casefold()
            if key_text in _CREDENTIAL_KEYS:
                return True
            if contains_credential_literal(key) or contains_credential_literal(
                    item, _sensitive=_sensitive or key_text in {"value", "body"}):
                return True
        return False
    if isinstance(value, list) or isinstance(value, tuple):
        return any(contains_credential_literal(item, _sensitive=_sensitive) for item in value)
    if isinstance(value, str):
        # Credential-shaped literals are unsafe regardless of which flow
        # field contains them.  Keeping this check independent of a key named
        # ``value`` or ``body`` prevents a secret from hiding in a label,
        # assertion, or platform override.
        return _CREDENTIAL.search(value) is not None
    return False


def _require_offline_guest(guest: Any) -> None:
    if getattr(guest, "offline_only", False) is not True:
        raise ValueError("replay requires an explicit offline disposable guest")
    if getattr(guest, "live_backend", False) is not False:
        raise ValueError("replay guest cannot use a live backend")
    calls = getattr(guest, "network_calls", 0)
    if type(calls) is not int or calls != 0:
        raise ValueError("replay guest reports external calls")


def _steps(resolved: Any) -> list[Any]:
    value = resolved.steps if hasattr(resolved, "steps") else resolved.get("steps") if isinstance(resolved, Mapping) else None
    if not isinstance(value, (list, tuple)):
        raise ValueError("resolved flow has no steps")
    return list(value)


def _field(step: Any, key: str, default=None):
    return getattr(step, key, default) if not isinstance(step, Mapping) else step.get(key, default)


def _target_selector(step: Any) -> tuple[str, str]:
    target = _field(step, "target")
    if not isinstance(target, Mapping) or len(target) != 1:
        raise ValueError("resolved step requires one semantic selector target")
    selector, value = next(iter(target.items()))
    if selector not in {"testId", "text"} or not isinstance(value, str) or not value:
        raise ValueError("resolved step requires a semantic testId or text target")
    if value.startswith("/") or ".." in value.split("/"):
        raise ValueError("absolute or traversal target is not allowed")
    return selector, value


def _target_id(step: Any) -> str:
    """Return a selector value for legacy adapters accepting one string."""

    return _target_selector(step)[1]


def _maestro_selector(step: Any) -> str:
    selector, value = _target_selector(step)
    # Maestro calls the semantic test ID selector ``id``; flow JSON keeps the
    # platform-neutral ``testId`` spelling.
    return f"    {'id' if selector == 'testId' else selector}: {json.dumps(value)}"


def _flow_digest(flow: Mapping[str, Any]) -> str:
    from scripts.suite_io import encode, sha

    try:
        return sha(encode(dict(flow)))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("flow cannot be encoded for identity") from exc


def replay(flow: Mapping[str, Any], guest: Any, *, seed: int,
           flow_sha256: str | None = None) -> dict[str, Any]:
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    if contains_credential_literal(flow):
        raise ValueError("credential-like value is not allowed in a replay flow")
    _require_offline_guest(guest)
    platform = getattr(guest, "platform", None)
    if not isinstance(platform, str) or not platform:
        raise ValueError("guest platform is required")
    resolved = _resolve(flow, platform)
    steps = _steps(resolved)
    if not any(str(_field(step, "op")).startswith("assert_") for step in steps):
        raise ValueError("replay flow must contain an assertion")
    case_id = getattr(resolved, "case_id", None) or (resolved.get("case_id") if isinstance(resolved, Mapping) else flow.get("case_id", "flow"))
    calculated_flow_sha256 = _flow_digest(flow)
    if flow_sha256 is not None and flow_sha256 != calculated_flow_sha256:
        raise ValueError("flow_sha256 does not match the original flow")
    flow_sha256 = calculated_flow_sha256
    if not isinstance(flow_sha256, str) or re.fullmatch(r"[0-9a-f]{64}", flow_sha256) is None:
        raise ValueError("flow_sha256 must be 64 lowercase hexadecimal characters")
    # The original frozen flow is part of the replay identity.  A changed
    # flow with the same case/platform/seed must never look like the same run.
    replay_id = hashlib.sha256(f"{flow_sha256}:{case_id}:{platform}:{seed}".encode()).hexdigest()
    assertions: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    for step in steps:
        step_id = _field(step, "id")
        op = _field(step, "op")
        if not isinstance(step_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:@+-]{1,128}", step_id):
            raise ValueError("step id is not a safe identifier")
        try:
            if op == "tap":
                target_id = _target_id(step)
                guest.tap(target_id)
                events.append({"id": step_id, "op": op, "status": "passed"})
            elif op == "text":
                target_id = _target_id(step)
                value = _field(step, "fields", {})
                value = value.get("value") if isinstance(value, Mapping) else _field(step, "value")
                dispatch = getattr(guest, "text", None)
                if not callable(dispatch):
                    raise ValueError("guest does not support text replay")
                dispatch(target_id, value)
                events.append({"id": step_id, "op": op, "status": "passed"})
            elif op == "swipe":
                target_id = _target_id(step)
                direction = _field(step, "direction")
                if direction is None and isinstance(_field(step, "fields"), Mapping):
                    direction = _field(step, "fields").get("direction")
                dispatch = getattr(guest, "swipe", None)
                if not callable(dispatch):
                    raise ValueError("guest does not support swipe replay")
                dispatch(target_id, direction)
                events.append({"id": step_id, "op": op, "status": "passed"})
            elif op == "assert_visible":
                target_id = _target_id(step)
                passed = guest.visible(target_id) is True
                status = "passed" if passed else "failed"
                assertions.append({"id": step_id, "status": status})
                events.append({"id": step_id, "op": op, "status": status})
                if not passed:
                    break
            elif op == "assert_absent":
                target_id = _target_id(step)
                passed = guest.visible(target_id) is False
                status = "passed" if passed else "failed"
                assertions.append({"id": step_id, "status": status})
                events.append({"id": step_id, "op": op, "status": status})
                if not passed:
                    break
            elif op in {"assert_text", "assert_state"}:
                target_id = _target_id(step)
                getter = getattr(guest, "text_value" if op == "assert_text" else "state", None)
                if not callable(getter):
                    raise ValueError(f"guest does not support {op} replay")
                fields = _field(step, "fields", {})
                expected = fields.get("equals") if isinstance(fields, Mapping) else _field(step, "equals")
                passed = getter(target_id) == expected
                status = "passed" if passed else "failed"
                assertions.append({"id": step_id, "status": status})
                events.append({"id": step_id, "op": op, "status": status})
                if not passed:
                    break
            elif op == "screenshot":
                dispatch = getattr(guest, "screenshot", None)
                if not callable(dispatch):
                    raise ValueError("guest does not support screenshot replay")
                dispatch()
                events.append({"id": step_id, "op": op, "status": "passed"})
            else:
                raise ValueError(f"unsupported replay operation {op}")
        except (AssertionError, LookupError, RuntimeError, ValueError):
            if op in {"tap", "text", "swipe"}:
                # Adapter exception text can contain app data or credentials;
                # the deterministic result needs only the failed step.
                assertions.append({"id": step_id, "status": "failed"})
                events.append({"id": step_id, "op": op, "status": "failed"})
                break
            raise
    status = "passed" if assertions and all(row["status"] == "passed" for row in assertions) else "failed"
    _require_offline_guest(guest)
    return {"schema": 1, "case_id": case_id, "platform": platform, "seed": seed,
            "flow_sha256": flow_sha256,
            "replay_id": replay_id, "status": status, "assertions": assertions, "events": events,
            "execution_kind": "deterministic_replay", "live_backend": False, "network_calls": 0,
            "external_calls": 0}


def replay_frozen(source: str | Path, guest: Any, *, seed: int, case_id: str | None = None,
                  platform: str | None = None, capabilities=None,
                  runner_artifact: bool = False, replica: int = 0) -> dict[str, Any]:
    """Deterministically replay a flow from a suite-plan-compatible source."""

    selected_platform = platform or getattr(guest, "platform", None) or "android"
    flow, provenance = load_frozen_flow(source, case_id=case_id, platform=selected_platform,
                                        capabilities=capabilities, runner_artifact=runner_artifact,
                                        replica=replica)
    result = replay(flow, guest, seed=seed, flow_sha256=provenance.get("flow_sha256"))
    result.update(provenance)
    result["execution_kind"] = ("deterministic_verified_runner_replay"
                                 if runner_artifact else "deterministic_frozen_replay")
    result["live_backend"] = False
    result["network_calls"] = 0
    result["external_calls"] = 0
    if runner_artifact:
        result["live_execution"] = "not_performed"
        result["artifact_kind"] = "runner_evidence"
    return result


def _runner_artifact_json(path: Path, *, limit: int = 32 * 1024 * 1024) -> tuple[Any, str, bytes]:
    """Read one runner artifact with the same no-follow/hash rules as the runner."""

    from scripts.suite_io import decode, read, sha

    if path.is_symlink() or not path.is_file():
        raise ValueError(f"runner artifact is not a regular file: {path.name}")
    raw = read(path, limit)
    return decode(raw), sha(raw), raw


def _runner_identity_matches(expected: Mapping[str, Any], value: Mapping[str, Any], *, label: str) -> None:
    for key, expected_value in expected.items():
        if value.get(key) != expected_value:
            raise ValueError(f"runner {label} identity mismatch: {key}")


def _runner_frame_evidence(events: list[dict[str, Any]], receipt: Mapping[str, Any]) -> tuple[list[dict[str, Any]], str]:
    """Extract hash/timestamp-only frame evidence from a verified recording."""

    evidence: list[dict[str, Any]] = []
    for event_index, event in enumerate(events):
        if event.get("kind") != "frame":
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            raise ValueError("runner frame event payload is invalid")
        frame_id = payload.get("id")
        if not isinstance(frame_id, str) or re.fullmatch(r"[A-Za-z0-9_.:@+-]{1,128}", frame_id) is None:
            raise ValueError("runner frame ID is invalid")
        digest = payload.get("sha256")
        if digest is not None and (not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
            raise ValueError("runner frame hash is invalid")
        observed_ns = payload.get("observed_ns")
        if observed_ns is not None and (type(observed_ns) is not int or not 0 <= observed_ns < 2**63):
            raise ValueError("runner observed_ns is invalid")
        dimensions = payload.get("dimensions")
        if dimensions is None and "width" in payload and "height" in payload:
            dimensions = [payload["width"], payload["height"]]
        if dimensions is not None and (not isinstance(dimensions, (list, tuple)) or len(dimensions) != 2
                                       or any(type(item) is not int or item <= 0 for item in dimensions)):
            raise ValueError("runner frame dimensions are invalid")
        item: dict[str, Any] = {"event_index": event_index, "id": frame_id,
                                "sha256": digest, "dimensions": list(dimensions) if dimensions is not None else None}
        if observed_ns is not None:
            item["observed_ns"] = observed_ns
        evidence.append(item)

    # Explicitly retained frame attachments are also evidence, but only their
    # relative path/hash metadata is exposed.  Pixel bytes stay in the runner
    # bundle and are never copied into a replay result.
    attachments = receipt.get("attachments", [])
    if attachments is not None:
        if not isinstance(attachments, list):
            raise ValueError("runner attachments must be an array")
        for attachment in attachments:
            if not isinstance(attachment, Mapping) or attachment.get("kind") != "frame" \
                    or attachment.get("retained") is not True:
                continue
            path = attachment.get("path")
            digest = attachment.get("sha256")
            if (not isinstance(path, str) or not path.startswith("frames/") or path.startswith("/")
                    or ".." in path.split("/") or not path.endswith(".png")
                    or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
                raise ValueError("runner retained frame metadata is invalid")
            dimensions = attachment.get("dimensions")
            if dimensions is not None and (not isinstance(dimensions, (list, tuple)) or len(dimensions) != 2
                                           or any(type(item) is not int or item <= 0 for item in dimensions)):
                raise ValueError("runner retained frame dimensions are invalid")
            evidence.append({"id": Path(path).stem, "path": path, "sha256": digest,
                             "dimensions": list(dimensions) if dimensions is not None else None})
    if any(item.get("sha256") for item in evidence):
        return evidence, "observed"
    return evidence, "inconclusive" if evidence else "missing"


def load_runner_artifact(source: str | Path, *, case_id: str | None = None,
                         replica: int = 0, platform: str | None = None,
                         capabilities=None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Verify a completed ``suite_runner`` bundle and recover its original flow.

    A runner directory is evidence, not a new live execution.  This function
    accepts it only after checking the immutable manifest hash, assignment,
    result, cleanup fence, recording hashes, receipt identity, and frame event
    metadata.  It returns the original frozen flow plus hash-only evidence.
    """

    root = Path(source)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("runner artifact must be a regular directory")
    manifest, manifest_sha256, manifest_bytes = _runner_artifact_json(root / "manifest.json")
    if not isinstance(manifest, Mapping) or "run_id" not in manifest:
        raise ValueError("source is not a suite-runner artifact")
    from scripts.suite_evidence import check_manifest

    try:
        checked = check_manifest(manifest_bytes, manifest_sha256)
    except (KeyError, TypeError, AttributeError, IndexError, RecursionError, ValueError) as exc:
        raise ValueError("runner manifest is invalid") from exc
    if platform is None and isinstance(manifest.get("platform"), str):
        platform = manifest["platform"]
    if platform is not None and manifest.get("platform") != platform:
        raise ValueError("runner platform does not match the requested platform")
    if type(replica) is not int or replica < 0:
        raise ValueError("replica must be a zero-based integer")
    selected = _select_case(checked["cases"], case_id)
    entries = [(index, entry) for index, entry in enumerate(checked["entries"])
               if isinstance(entry, list) and len(entry) == 2 and entry[0] == selected and entry[1] == replica]
    if len(entries) != 1:
        raise ValueError("runner artifact does not contain the requested case replica")
    index, _ = entries[0]
    identity_payload, _, _ = _runner_artifact_json(root / "identity.json")
    if not isinstance(identity_payload, Mapping):
        raise ValueError("runner identity is invalid")
    _runner_identity_matches({"run_id": manifest["run_id"], "manifest_sha256": manifest_sha256},
                             identity_payload, label="identity")
    expected = {"run_id": manifest["run_id"], "manifest_sha256": manifest_sha256,
                "case_id": selected, "replica": replica, "attempt": 1}
    assigned, _, _ = _runner_artifact_json(root / f"{index}.assigned")
    result, _, _ = _runner_artifact_json(root / f"{index}.result")
    cleanup, _, _ = _runner_artifact_json(root / f"{index}.cleanup")
    for label, payload in (("assignment", assigned), ("result", result), ("cleanup", cleanup)):
        if not isinstance(payload, Mapping):
            raise ValueError(f"runner {label} is invalid")
        _runner_identity_matches(expected, payload, label=label)
    for label, payload in (("result", result), ("cleanup", cleanup)):
        for field in ("worker_id", "owner_id", "session_id", "generation", "backend", "mode"):
            if payload.get(field) != assigned.get(field):
                raise ValueError(f"runner {label} identity mismatch: {field}")
    if assigned.get("tombstone") is not None or cleanup.get("verified") is not True:
        raise ValueError("runner artifact is incomplete or cleanup was not verified")
    if result.get("status") not in {"passed", "failed", "blocked", "inconclusive", "unsupported",
                                    "canceled", "infrastructure_error", "failed_to_record"}:
        raise ValueError("runner result status is invalid")

    recording = result.get("recording")
    if not isinstance(recording, Mapping):
        raise ValueError("runner result has no recording hashes")
    recording_root = root / "recordings" / str(index)
    if recording_root.is_symlink() or not recording_root.is_dir():
        raise ValueError("runner recording directory is missing")
    from scripts.suite_io import read, sha
    for name in ("receipt.json", "events.jsonl", "manifest.json"):
        path = recording_root / name
        if name == "events.jsonl":
            if path.is_symlink() or not path.is_file():
                raise ValueError("runner artifact is not a regular file: events.jsonl")
            raw = read(path, 8 * 1024 * 1024)
            payload, digest = None, sha(raw)
        else:
            payload, digest, raw = _runner_artifact_json(path, limit=8 * 1024 * 1024)
        if recording.get(name) != digest:
            raise ValueError(f"runner recording hash mismatch: {name}")
        if name == "receipt.json":
            receipt = payload
        elif name == "manifest.json":
            recording_manifest = payload
    if not isinstance(receipt, Mapping) or not isinstance(recording_manifest, Mapping):
        raise ValueError("runner recording metadata is invalid")
    from scripts.experience.contracts import read_jsonl, validate_record

    validate_record(dict(receipt))
    _runner_identity_matches({**expected, **{key: assigned.get(key) for key in
                             ("worker_id", "session_id", "generation", "backend", "mode")}},
                             receipt, label="receipt")
    if receipt.get("status") != result.get("status") or receipt.get("assertions") != result.get("assertions"):
        raise ValueError("runner receipt does not match result")
    expected_assertions = checked["cases"][selected].get("assertions", [])
    actual_assertions = receipt.get("assertions", [])
    actual_ids = [item.get("id") for item in actual_assertions if isinstance(item, Mapping)]
    if (actual_ids != expected_assertions[:len(actual_ids)]
            or result.get("status") == "passed" and actual_ids != expected_assertions
            or result.get("status") == "passed" and any(item.get("status") != "passed"
                                                          for item in actual_assertions)):
        raise ValueError("runner assertions do not match the frozen flow")
    if result.get("status") == "failed" and not (
            any(item.get("status") == "failed" for item in actual_assertions)
            or result.get("failure_stage") in {"launch", "readiness", "pixel_mismatch"}):
        raise ValueError("runner failed result has no located failure")
    _runner_identity_matches({key: receipt.get(key) for key in
                             ("run_id", "manifest_sha256", "case_id", "replica", "attempt", "worker_id",
                              "session_id", "generation", "backend", "mode")},
                             recording_manifest, label="recording manifest")
    events = read_jsonl(recording_root / "events.jsonl", max_bytes=8 * 1024 * 1024,
                        max_lines=100_000, max_line_bytes=1 * 1024 * 1024)
    frame_evidence, frame_status = _runner_frame_evidence(events, receipt)
    for frame in frame_evidence:
        frame_path = frame.get("path")
        if frame_path is None:
            continue
        path = recording_root / frame_path
        if path.is_symlink() or not path.is_file():
            raise ValueError("runner retained frame is missing")
        raw = read(path, 16 * 1024 * 1024)
        if sha(raw) != frame.get("sha256"):
            raise ValueError("runner retained frame hash mismatch")
    flow = checked["cases"][selected].get("flow")
    if not isinstance(flow, dict):
        raise ValueError("runner case has no original flow")
    if capabilities is not None and not set(flow.get("requires", ())).issubset(capabilities):
        raise ValueError("runner flow requires unsupported capabilities")
    if platform is not None:
        _resolve(flow, platform)
    provenance = {
        "source_kind": "runner_artifact",
        "case_id": selected,
        "replica": replica,
        "flow_sha256": checked["cases"][selected]["flow_sha256"],
        "manifest_sha256": manifest_sha256,
        "runner_run_id": manifest["run_id"],
        "evidence_status": result["status"],
        "evidence_verified": True,
        # The hashes agree with each other. Only a caller holding the original
        # run ID and manifest digest can tell a genuine bundle from a rebuilt one.
        "evidence_basis": "self_consistent",
        "frame_evidence": frame_evidence,
        "frame_evidence_status": frame_status,
    }
    return flow, provenance


def replay_runner_artifact(source: str | Path, guest: Any, *, seed: int,
                           case_id: str | None = None, replica: int = 0,
                           platform: str | None = None, capabilities=None) -> dict[str, Any]:
    """Replay the original flow after verifying a completed runner bundle."""

    selected_platform = platform or getattr(guest, "platform", None) or "android"
    flow, provenance = load_runner_artifact(source, case_id=case_id, replica=replica,
                                            platform=selected_platform, capabilities=capabilities)
    result = replay(flow, guest, seed=seed, flow_sha256=provenance["flow_sha256"])
    result.update(provenance)
    result["execution_kind"] = "deterministic_verified_runner_replay"
    result["live_backend"] = False
    result["network_calls"] = 0
    result["external_calls"] = 0
    result["live_execution"] = "not_performed"
    result["artifact_kind"] = "runner_evidence"
    return result


verify_runner_artifact = load_runner_artifact


def export_maestro(flow: Mapping[str, Any], *, platform: str, package_id: str) -> str:
    if contains_credential_literal(flow):
        raise ValueError("credential-like value is not allowed in an export")
    if not isinstance(package_id, str) or re.fullmatch(r"[A-Za-z0-9_.-]+", package_id) is None:
        raise ValueError("package_id is invalid")
    steps = _steps(_resolve(flow, platform))
    lines = [f'appId: {json.dumps(package_id)}', "---"]
    for step in steps:
        op = _field(step, "op")
        fields = _field(step, "fields", {})
        fields = fields if isinstance(fields, Mapping) else {}
        if op == "tap":
            lines += ["- tapOn:", _maestro_selector(step)]
        elif op == "assert_visible":
            lines += ["- assertVisible:", _maestro_selector(step)]
        elif op == "assert_absent":
            lines += ["- assertNotVisible:", _maestro_selector(step)]
        elif op == "assert_text":
            selector, target_value = _target_selector(step)
            expected = fields.get("equals")
            if selector == "text":
                if expected != target_value:
                    raise ValueError("Maestro cannot represent a text selector with a different text assertion")
                lines += ["- assertVisible:", _maestro_selector(step)]
            else:
                lines += ["- assertVisible:", _maestro_selector(step),
                          f"    text: {json.dumps(expected)}"]
        elif op == "text":
            lines += ["- tapOn:", _maestro_selector(step),
                      f"- inputText: {json.dumps(fields.get('value'))}"]
        elif op == "screenshot":
            name = fields.get("name", _field(step, "id"))
            lines += [f"- takeScreenshot: {json.dumps(name)}"]
        else:
            raise ValueError(f"cannot export operation {op}")
    return "\n".join(lines) + "\n"
