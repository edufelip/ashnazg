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
normalize_android_status = produce_android_status

