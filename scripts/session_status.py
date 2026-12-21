"""Schema-1 normalized status validation shared by platform adapters."""

from __future__ import annotations

import json
import math
import re
from typing import Any, Mapping


class StatusError(ValueError):
    """Status is missing bounded lease or evidence fields."""


BACKENDS = frozenset(
    {
        "redroid",
        "android-vm",
        "adb",
        "avd",
        "google-apksim",
        "aglose-apksim",
        "x86sim",
        "darling",
        "apple-sim",
    }
)
MODES = frozenset({"fresh", "retained", "quickboot", "pool", "relaunch", "reuse", "interactive"})
READINESS = frozenset({"starting", "ready", "degraded", "stopped", "unknown"})
CLEANUP = frozenset({"pending", "clean", "failed", "unknown"})
_IDENTIFIER = re.compile(r"[^\x00-\x20/\\]{1,256}\Z")
_HEX = re.compile(r"[0-9a-fA-F]+\Z")
_MAX_U64 = (1 << 64) - 1


def _identifier(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise StatusError(f"{name} must be a bounded opaque identifier")
    return value


def _digest(value: Any, name: str, length: int) -> str:
    if not isinstance(value, str) or len(value) != length or not _HEX.fullmatch(value):
        raise StatusError(f"{name} must be a hexadecimal digest")
    return value.lower()


def _nested(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise StatusError(f"{name} must be an object")
    return value


def normalize_status(value: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and return only the bounded normalized status projection."""

    if not isinstance(value, Mapping):
        raise StatusError("status must be an object")
    allowed = {"schema", "session_id", "generation", "owner_id", "backend", "mode", "build", "readiness", "reserve", "cleanup", "expires_at"}
    unknown = set(value) - allowed
    if unknown:
        raise StatusError(f"status contains an unknown field {sorted(unknown)[0]!r}")
    schema = value.get("schema")
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != 1:
        raise StatusError("status schema must be 1")
    session_id = _identifier(value.get("session_id"), "session_id")
    generation = value.get("generation")
    if (
        isinstance(generation, bool)
        or not isinstance(generation, int)
        or not 1 <= generation <= _MAX_U64
    ):
        raise StatusError("generation must be a positive integer")
    owner_id = _identifier(value.get("owner_id"), "owner_id")
    backend = value.get("backend")
    if backend not in BACKENDS:
        raise StatusError("unknown backend")
    mode = value.get("mode")
    if mode not in MODES:
        raise StatusError("unknown mode")

    output: dict[str, Any] = {
        "schema": 1,
        "session_id": session_id,
        "generation": generation,
        "owner_id": owner_id,
        "backend": backend,
        "mode": mode,
    }
    if "build" in value:
        build = _nested(value["build"], "build")
        if set(build) - {"source_sha", "app_sha256", "bundle_id"}:
            raise StatusError("build contains an unknown field")
        clean_build: dict[str, Any] = {}
        if "source_sha" in build:
            source = build["source_sha"]
            if (
                not isinstance(source, str)
                or len(source) not in {40, 64}
                or not _HEX.fullmatch(source)
            ):
                raise StatusError("build source_sha is invalid")
            clean_build["source_sha"] = source.lower()
        if "app_sha256" in build:
            clean_build["app_sha256"] = _digest(build["app_sha256"], "build app_sha256", 64)
        if "bundle_id" in build:
            clean_build["bundle_id"] = _identifier(build["bundle_id"], "build bundle_id")
        output["build"] = clean_build

    readiness = _nested(value.get("readiness"), "readiness")
    if set(readiness) - {"state", "observed_target", "checked_at"}:
        raise StatusError("readiness contains an unknown field")
    if readiness.get("state") not in READINESS:
        raise StatusError("unknown readiness state")
    clean_readiness: dict[str, Any] = {"state": readiness["state"]}
    for key in ("observed_target", "checked_at"):
        if key in readiness:
            clean_readiness[key] = _identifier(readiness[key], f"readiness {key}")
    output["readiness"] = clean_readiness

    reserve = _nested(value.get("reserve"), "reserve")
    if set(reserve) - {"required_bytes", "available_bytes", "load_1m", "admitted"}:
        raise StatusError("reserve contains an unknown field")
    if not isinstance(reserve.get("admitted"), bool):
        raise StatusError("reserve admitted must be boolean")
    clean_reserve: dict[str, Any] = {"admitted": reserve["admitted"]}
    for key in ("required_bytes", "available_bytes"):
        if key in reserve:
            number = reserve[key]
            if (
                isinstance(number, bool)
                or not isinstance(number, int)
                or not 0 <= number <= _MAX_U64
            ):
                raise StatusError(f"reserve {key} must be non-negative")
            clean_reserve[key] = number
    if "load_1m" in reserve:
        load = reserve["load_1m"]
        if isinstance(load, bool) or not isinstance(load, (int, float)):
            raise StatusError("reserve load_1m must be non-negative")
        try:
            finite = math.isfinite(load)
        except (OverflowError, ValueError):
            finite = False
        if not finite or load < 0:
            raise StatusError("reserve load_1m must be non-negative")
        clean_reserve["load_1m"] = load
    output["reserve"] = clean_reserve

    cleanup = _nested(value.get("cleanup"), "cleanup")
    if set(cleanup) - {"state", "device_empty", "helpers_empty"}:
        raise StatusError("cleanup contains an unknown field")
    state = cleanup.get("state")
    if state not in CLEANUP:
        raise StatusError("unknown cleanup state")
    clean_cleanup: dict[str, Any] = {"state": state}
    for key in ("device_empty", "helpers_empty"):
        if key in cleanup:
            if not isinstance(cleanup[key], bool):
                raise StatusError(f"cleanup {key} must be boolean")
            clean_cleanup[key] = cleanup[key]
    if state == "clean" and (clean_cleanup.get("device_empty") is not True or clean_cleanup.get("helpers_empty") is not True):
        raise StatusError("clean cleanup requires observed empty device and helpers")
    output["cleanup"] = clean_cleanup
    if "expires_at" in value:
        output["expires_at"] = _identifier(value["expires_at"], "expires_at")
    return output


def serialize_status(value: Mapping[str, Any]) -> str:
    """Return deterministic JSON for the validated normalized projection.

    This is intentionally a serializer for the public contract, rather than a
    dump of an adapter's diagnostics.  Rust's contract tests use the same
    fixture objects and compare their serialized projection to this shape.
    """

    return json.dumps(
        normalize_status(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _producer_status(
    lease: Mapping[str, Any],
    *,
    backend: str,
    observed: Mapping[str, Any],
    reserve: Mapping[str, Any],
    cleanup: Mapping[str, Any],
    build: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Build normalized status from one real backend observation.

    Producers accept only observed state and do not infer readiness from a
    lease, an admitted host, or a successful command return.  In particular,
    a ``ready`` observation without a concrete target is rejected.
    """

    if not isinstance(lease, Mapping) or not isinstance(observed, Mapping) or not isinstance(reserve, Mapping) or not isinstance(cleanup, Mapping):
        raise StatusError("status producer inputs must be objects")
    state = observed.get("state")
    if state not in READINESS:
        raise StatusError("backend observation has an invalid readiness state")
    target = observed.get("target", observed.get("observed_target"))
    if state == "ready" and not isinstance(target, str):
        raise StatusError("ready backend observation lacks a target")
    readiness: dict[str, Any] = {"state": state}
    if target is not None:
        readiness["observed_target"] = target
    if "checked_at" in observed:
        readiness["checked_at"] = observed["checked_at"]
    clean_cleanup: dict[str, Any]
    if "state" in cleanup:
        clean_cleanup = dict(cleanup)
    elif cleanup.get("cleaned") is True and cleanup.get("device_empty") is True and cleanup.get("helpers_empty") is True:
        clean_cleanup = {"state": "clean", "device_empty": True, "helpers_empty": True}
    elif cleanup.get("failed") is True or cleanup.get("cleaned") is False:
        clean_cleanup = {"state": "failed"}
    else:
        # A flow_done receipt without an observed cleanup receipt is explicitly
        # unknown; it can never be upgraded to a clean claim by the adapter.
        clean_cleanup = {"state": "unknown"}
    payload: dict[str, Any] = {
        "schema": 1,
        "session_id": lease.get("session_id"),
        "generation": lease.get("generation"),
        "owner_id": lease.get("owner_id"),
        "backend": backend,
        "mode": lease.get("mode"),
        "readiness": readiness,
        "reserve": dict(reserve),
        "cleanup": clean_cleanup,
    }
    if build is not None:
        payload["build"] = dict(build)
    if "expires_at" in lease:
        payload["expires_at"] = lease["expires_at"]
    return normalize_status(payload)


def produce_x86sim_status(
    lease: Mapping[str, Any],
    *,
    host: Mapping[str, Any],
    reserve: Mapping[str, Any],
    cleanup: Mapping[str, Any],
    build: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize an observed x86Sim session status without live probing."""

    return _producer_status(lease, backend="x86sim", observed=host, reserve=reserve, cleanup=cleanup, build=build)


def _x86sim_visible_target(
    tree: Mapping[str, Any],
    *,
    target: str,
    bundle_id: str | None,
) -> bool:
    """Return whether exactly one app element proves ``target`` is visible.

    ``research/x86sim/session.py tree`` reports the compatibility harness' raw
    ``elements`` array.  It is deliberately consumed only as evidence for the
    caller-provided target; this function never chooses a first element or
    turns an arbitrary UI label into a readiness claim.
    """

    if not isinstance(tree, Mapping):
        raise StatusError("x86Sim tree observation must be an object")
    elements = tree.get("elements")
    if not isinstance(elements, list):
        raise StatusError("x86Sim tree observation omitted elements")
    if len(elements) > 4096:
        raise StatusError("x86Sim tree contains too many elements")
    matches = 0
    for element in elements:
        if not isinstance(element, Mapping):
            raise StatusError("x86Sim tree observation contains a non-object element")
        identifier = element.get("id", element.get("testId"))
        if identifier is not None and not isinstance(identifier, str):
            raise StatusError("x86Sim tree element id must be a string")
        app = element.get("app")
        if app is not None and not isinstance(app, str):
            raise StatusError("x86Sim tree element app must be a string")
        for key in ("offscreen", "covered", "enabled"):
            if key in element and not isinstance(element[key], bool):
                raise StatusError(f"x86Sim tree element {key} must be boolean")
        if identifier != target or (bundle_id is not None and app != bundle_id):
            continue
        frame = element.get("frame", element.get("bounds"))
        if not isinstance(frame, list) or len(frame) != 4:
            continue
        if not all(isinstance(value, int) and not isinstance(value, bool) for value in frame):
            raise StatusError("x86Sim tree element frame must contain integers")
        if (
            frame[2] <= 0
            or frame[3] <= 0
            or element.get("offscreen", False)
            or element.get("covered", False)
            or element.get("enabled", True) is not True
        ):
            continue
        matches += 1
    return matches == 1


def observe_x86sim_session(
    session: Mapping[str, Any],
    *,
    tree: Mapping[str, Any] | None = None,
    target: str | None = None,
    bundle_id: str | None = None,
) -> dict[str, Any]:
    """Map the read-only x86Sim session interface to a bounded observation.

    The harness' ``session status`` reports device health (running/home/input)
    rather than the normalized contract's semantic target.  A running phone is
    therefore only ``degraded`` until the caller supplies a target and a fresh
    tree proves exactly one visible element for it.  This is intentionally
    fail-closed: no target is inferred from arbitrary tree contents.
    """

    if not isinstance(session, Mapping):
        raise StatusError("x86Sim session observation must be an object")
    state = session.get("state")
    if not isinstance(state, str):
        raise StatusError("x86Sim session observation omitted state")
    if target is not None:
        target = _identifier(target, "x86Sim target")
    if bundle_id is not None:
        bundle_id = _identifier(bundle_id, "x86Sim bundle_id")

    phone = session.get("name", session.get("phone"))
    if phone is not None:
        phone = _identifier(phone, "x86Sim device name")
    if tree is not None:
        tree_phone = tree.get("phone") if isinstance(tree, Mapping) else None
        if tree_phone is not None:
            tree_phone = _identifier(tree_phone, "x86Sim tree phone")
            if phone is not None and tree_phone != phone:
                raise StatusError("x86Sim status and tree identify different phones")

    normalized_state = state.lower()
    if normalized_state in {"stopped", "shutdown", "deleted", "terminated"}:
        return {"state": "stopped"}
    if normalized_state in {"starting", "booting", "creating", "launching"}:
        return {"state": "starting"}
    if normalized_state in {"failed", "error", "crashed"}:
        return {"state": "degraded"}
    if normalized_state != "running":
        return {"state": "unknown"}

    expected = {"home": True, "responsive": True, "input": "ready", "backboardd": True}
    healthy = True
    for key, expected_value in expected.items():
        if key not in session:
            healthy = False
            continue
        actual = session[key]
        if isinstance(expected_value, bool):
            if not isinstance(actual, bool):
                raise StatusError(f"x86Sim session {key} must be boolean")
        elif not isinstance(actual, str):
            raise StatusError(f"x86Sim session {key} must be a string")
        healthy = healthy and actual == expected_value

    if not healthy:
        return {"state": "degraded"}
    if target is None or tree is None:
        return {"state": "degraded"}
    if _x86sim_visible_target(tree, target=target, bundle_id=bundle_id):
        return {"state": "ready", "target": target}
    return {"state": "degraded"}


def produce_x86sim_session_status(
    lease: Mapping[str, Any],
    *,
    session: Mapping[str, Any],
    reserve: Mapping[str, Any],
    cleanup: Mapping[str, Any],
    tree: Mapping[str, Any] | None = None,
    target: str | None = None,
    build: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize one existing x86Sim ``session status`` observation.

    ``reserve`` and ``cleanup`` are supplied by the owner/admission and
    teardown receipts.  They are never inferred from the device status command
    and remain explicit evidence in the shared schema.
    """

    bundle_id = None
    if build is not None:
        if not isinstance(build, Mapping):
            raise StatusError("build must be an object")
        candidate = build.get("bundle_id")
        if candidate is not None:
            bundle_id = candidate
    observed = observe_x86sim_session(session, tree=tree, target=target, bundle_id=bundle_id)
    return produce_x86sim_status(
        lease,
        host=observed,
        reserve=reserve,
        cleanup=cleanup,
        build=build,
    )


def produce_android_status(
    lease: Mapping[str, Any],
    *,
    agent: Mapping[str, Any],
    reserve: Mapping[str, Any],
    cleanup: Mapping[str, Any],
    build: Mapping[str, Any] | None = None,
    backend: str = "adb",
) -> dict[str, Any]:
    """Normalize an observed Android agent status without inventing readiness."""

    if backend not in {"redroid", "android-vm", "adb", "avd", "google-apksim", "aglose-apksim"}:
        raise StatusError("unknown Android backend")
    return _producer_status(lease, backend=backend, observed=agent, reserve=reserve, cleanup=cleanup, build=build)


# Explicit aliases make the producer/source boundary discoverable to callers
# that name the platform rather than the normalized status schema.
normalize_x86sim_status = produce_x86sim_status
normalize_android_status = produce_android_status

