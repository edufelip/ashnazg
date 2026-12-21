"""Evidence-safe receipts for explicitly simulated Android services."""

from __future__ import annotations

from collections.abc import Mapping


class SimulatedServiceError(ValueError):
    """A requested simulated dependency did not produce a complete receipt."""


_SECRET_KEYS = {"token", "access_token", "authorization", "password", "secret", "cookie"}


def _redact(value):
    if isinstance(value, Mapping):
        return {
            str(key): "[REDACTED]" if str(key).lower() in _SECRET_KEYS else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact(item) for item in value)
    return value


def validate_service_requests(requests: list[dict], expected_routes: set[str] | list[str] = ()) -> None:
    expected = set(expected_routes)
    observed: set[str] = set()
    for item in requests:
        route = item.get("route")
        status = item.get("status")
        if not isinstance(route, str) or status is None:
            raise SimulatedServiceError("missing mock response")
        if not isinstance(status, int) or not 100 <= status <= 599:
            raise SimulatedServiceError("invalid mock response status")
        observed.add(route)
    missing = sorted(expected - observed)
    if missing:
        raise SimulatedServiceError("missing mock response: " + ", ".join(missing))


def service_receipt(service_id: str, requests: list[dict], mode: str = "simulated") -> dict:
    if not service_id or mode != "simulated":
        raise SimulatedServiceError("service receipt must be simulated")
    validate_service_requests(requests)
    return {
        "schema_version": 1,
        "service_id": service_id,
        "mode": "simulated",
        "request_count": len(requests),
        "routes": [item["route"] for item in requests],
        "status_codes": [item["status"] for item in requests],
        "request_summaries": [
            {
                "route": item["route"],
                "status": item["status"],
                "request": _redact(item.get("request", {})),
            }
            for item in requests
        ],
        "production_reachability": "unobserved",
        "authentication": "simulated_only",
    }


def permission_result(requests: list[dict]) -> str:
    if any(item.get("route") == "/location" for item in requests):
        return "location_data_observed"
    return "permission_dialog_unobserved"
