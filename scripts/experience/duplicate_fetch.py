"""Offline duplicate request detection after navigation (D05).

Zero import-time side effects. ``evaluate(request)`` is pure in-memory and
never mutates its input or performs filesystem, network, subprocess, or device
I/O. Filesystem access lives exclusively in ``load_request`` and
``write_report_atomic``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from .contracts import _safe_parent
from .replay import contains_credential_literal

SCHEMA_VERSION = 1
_MAX_REQUEST_BYTES = 1024 * 1024

_TOP_LEVEL_KEYS = {
    "schema",
    "given",
    "focus",
    "pages",
    "same_query",
    "events",
    "runs",
    "comparison",
    "declared_identity_fields",
    "pagination_key",
}

_GIVEN_KEYS = {"focus", "pages", "same_query"}

_RUN_KEYS = {
    "events",
    "focus",
    "pages",
    "same_query",
    "declared_identity_fields",
    "pagination_key",
}

_EVENT_KEYS = {
    "request_id",
    "navigation_id",
    "focus",
    "focus_seq",
    "method",
    "endpoint",
    "route_template",
    "query",
    "params",
    "payload_signature",
    "pagination_key",
    "page",
    "cursor",
    "trigger",
    "reason",
    "retry_reason",
}

ALLOWED_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
ALLOWED_TRIGGERS = {
    "effect",
    "initial",
    "retry",
    "prefetch",
    "pagination",
    "pull_to_refresh",
    "manual_refresh",
}
INTENTIONAL_TRIGGERS = {"retry", "prefetch", "pull_to_refresh", "manual_refresh"}

_DEFAULT_PAGINATION_KEYS = ("page", "cursor")

_SECRET_KEY_SUBSTRINGS = (
    "api_key",
    "apikey",
    "api-key",
    "password",
    "passwd",
    "secret",
    "token",
    "authorization",
    "cookie",
)

_SAFE_PAGINATION_TOKEN_KEYS = frozenset(
    {
        "offset_token",
        "page_token",
        "next_page_token",
        "cursor_token",
        "continuation_token",
    }
)

_TOKEN_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:ghp_[A-Za-z0-9]{8,}|gho_[A-Za-z0-9]{8,}|ghs_[A-Za-z0-9]{8,}|"
    r"ghu_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,}|sk-[A-Za-z0-9_-]{12,}|"
    r"xox[baprs]-[A-Za-z0-9-]{8,}|AIza[0-9A-Za-z_-]{8,}|AKIA[0-9A-Z]{8,}|"
    r"glpat-[A-Za-z0-9_-]{8,}|npm_[A-Za-z0-9]{20,})"
)

_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_NUMERIC_SEGMENT_RE = re.compile(r"(?<=/)\d+(?=/|\?|$)")


def _strict_int(value: Any, field: str, *, minimum: int | None = None) -> int:
    if type(value) is not int:
        raise ValueError(f"{field} must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"{field} must be >= {minimum}")
    return value


def _strict_bool(value: Any, field: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field} must be a boolean")
    return value


def _validate_nonempty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value.strip()


def _validate_focus(value: Any, field: str) -> int | str | None:
    if value is None:
        return None
    if type(value) is int:
        return value
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise ValueError(f"{field} must be an integer, non-empty string, or null")


def _validate_page_value(value: Any, field: str) -> int | str:
    if type(value) is int:
        return value
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise ValueError(f"{field} must be an integer or non-empty string")


def _is_forbidden_declared_key(key: str) -> bool:
    folded = key.casefold()
    if folded in _SAFE_PAGINATION_TOKEN_KEYS:
        return False
    return any(part in folded for part in _SECRET_KEY_SUBSTRINGS)


def _validate_declared_pagination_key(value: Any, field: str) -> str:
    key = _validate_nonempty_str(value, field)
    if _is_forbidden_declared_key(key):
        raise ValueError(f"{field} cannot be a credential key name")
    return key


def _extract_allowed_declared_keys(request: dict[str, Any]) -> frozenset[str]:
    allowed: set[str] = set()
    if "pagination_key" in request and request["pagination_key"] is not None:
        key = _validate_declared_pagination_key(request["pagination_key"], "pagination_key")
        allowed.add(key.casefold())
    if "declared_identity_fields" in request and request["declared_identity_fields"] is not None:
        fields = request["declared_identity_fields"]
        if not isinstance(fields, list):
            raise ValueError("declared_identity_fields must be a list of strings")
        for idx, item in enumerate(fields):
            key = _validate_nonempty_str(item, f"declared_identity_fields[{idx}]")
            if _is_forbidden_declared_key(key):
                raise ValueError(f"declared_identity_fields[{idx}] cannot be a credential key name")
            allowed.add(key.casefold())
    for event in request.get("events", []) if isinstance(request.get("events"), list) else ():
        if isinstance(event, dict) and event.get("pagination_key") is not None:
            key = _validate_declared_pagination_key(
                event["pagination_key"], "events[].pagination_key"
            )
            allowed.add(key.casefold())
    return frozenset(allowed)


def _check_no_secrets(value: Any, *, allowed_keys: frozenset[str] = frozenset()) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            key_text = str(key).casefold()
            if key_text not in allowed_keys and any(
                part in key_text for part in _SECRET_KEY_SUBSTRINGS
            ):
                raise ValueError(f"credential-like key is not allowed: {key}")
            _check_no_secrets(item, allowed_keys=allowed_keys)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_no_secrets(item, allowed_keys=allowed_keys)
    elif isinstance(value, str):
        if _TOKEN_PREFIX_RE.search(value) is not None:
            raise ValueError("credential token prefix is not allowed in duplicate-fetch request")
    if contains_credential_literal(value):
        raise ValueError("credential literal is not allowed in duplicate-fetch request")


def _normalize_endpoint_path(path: str) -> str:
    cleaned = _UUID_RE.sub("{uuid}", path.strip())
    cleaned = _NUMERIC_SEGMENT_RE.sub("{id}", cleaned)
    return cleaned


def _split_endpoint_and_query(
    raw_endpoint: str,
    explicit_query: dict[str, Any],
    *,
    allowed_keys: frozenset[str],
    field: str,
) -> tuple[str, dict[str, Any]]:
    parts = urlsplit(raw_endpoint.strip())
    if not parts.path:
        raise ValueError(f"{field} must contain a path")
    normalized_path = _normalize_endpoint_path(parts.path)
    merged: dict[str, Any] = {}
    for key, val in parse_qsl(parts.query, keep_blank_values=True):
        key_cf = key.casefold()
        if key_cf not in allowed_keys and any(
            part in key_cf for part in _SECRET_KEY_SUBSTRINGS
        ):
            raise ValueError(f"credential-like query key is not allowed: {key}")
        if _TOKEN_PREFIX_RE.search(val) is not None or contains_credential_literal(val):
            raise ValueError("credential value is not allowed in endpoint query string")
        if key in merged and str(merged[key]) != val:
            raise ValueError(f"{field} contains conflicting query values for {key}")
        merged[key] = val
    for key, val in explicit_query.items():
        if not isinstance(key, str) or not key:
            raise ValueError(f"{field} query keys must be non-empty strings")
        if key in merged and str(merged[key]) != str(val):
            raise ValueError(f"{field} conflicts with explicit query value for {key}")
        merged[key] = val
    return normalized_path, merged


def _sha256_prefix(value: Any) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _page_sort_key(value: int | str) -> tuple[int, Any]:
    if type(value) is int:
        return (0, value)
    return (1, value)


def _normalize_compact_events(
    focus: Any,
    pages: Any,
    same_query: Any,
) -> list[dict[str, Any]]:
    validated_focus = _validate_focus(focus, "focus")
    if not isinstance(pages, list):
        raise ValueError("pages must be a list")
    is_same_query = _strict_bool(same_query, "same_query")
    events: list[dict[str, Any]] = []
    for index, raw_page in enumerate(pages):
        page_val = _validate_page_value(raw_page, f"pages[{index}]")
        query: dict[str, Any] = {"page": page_val}
        if not is_same_query:
            query["variant"] = f"q-{index}"
        events.append(
            {
                "request_id": f"compact-{index}",
                "navigation_id": f"nav-{validated_focus}" if validated_focus is not None else "nav-missing",
                "focus_seq": validated_focus,
                "method": "GET",
                "endpoint": "/items",
                "query": query,
                "trigger": "effect",
            }
        )
    return events


def _normalize_event(
    raw: Any,
    index: int,
    *,
    default_pagination_key: str | None,
    allowed_keys: frozenset[str],
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"events[{index}] must be an object")
    unknown = set(raw) - _EVENT_KEYS
    if unknown:
        raise ValueError(
            f"events[{index}] contains unknown keys: {', '.join(sorted(unknown))}"
        )

    request_id = _validate_nonempty_str(raw.get("request_id"), f"events[{index}].request_id")
    navigation_id = _validate_nonempty_str(
        raw.get("navigation_id"), f"events[{index}].navigation_id"
    )

    if "focus" in raw and "focus_seq" in raw:
        raise ValueError(f"events[{index}] must not specify both focus and focus_seq")
    raw_focus = raw["focus"] if "focus" in raw else raw.get("focus_seq")
    focus_seq = _validate_focus(raw_focus, f"events[{index}].focus_seq")

    raw_method = raw.get("method")
    if not isinstance(raw_method, str) or raw_method.upper() not in ALLOWED_METHODS:
        raise ValueError(f"events[{index}].method must be one of {sorted(ALLOWED_METHODS)}")
    method = raw_method.upper()

    if "endpoint" in raw and "route_template" in raw:
        raise ValueError(f"events[{index}] must not specify both endpoint and route_template")
    raw_endpoint = raw["endpoint"] if "endpoint" in raw else raw.get("route_template")
    raw_endpoint_str = _validate_nonempty_str(raw_endpoint, f"events[{index}].endpoint")

    if "query" in raw and "params" in raw:
        raise ValueError(f"events[{index}] must not specify both query and params")
    raw_query = raw["query"] if "query" in raw else raw.get("params", {})
    if not isinstance(raw_query, dict):
        raise ValueError(f"events[{index}].query must be an object")

    endpoint_template, merged_query = _split_endpoint_and_query(
        raw_endpoint_str,
        raw_query,
        allowed_keys=allowed_keys,
        field=f"events[{index}].endpoint",
    )

    if "trigger" in raw and "reason" in raw:
        raise ValueError(f"events[{index}] must not specify both trigger and reason")
    raw_trigger = raw["trigger"] if "trigger" in raw else raw.get("reason", "effect")
    if not isinstance(raw_trigger, str) or raw_trigger not in ALLOWED_TRIGGERS:
        raise ValueError(f"events[{index}].trigger must be one of {sorted(ALLOWED_TRIGGERS)}")
    trigger = raw_trigger

    retry_reason: str | None = None
    if "retry_reason" in raw and raw["retry_reason"] is not None:
        retry_reason = _validate_nonempty_str(raw["retry_reason"], f"events[{index}].retry_reason")

    payload_signature: str | None = None
    if "payload_signature" in raw and raw["payload_signature"] is not None:
        payload_signature = _validate_nonempty_str(
            raw["payload_signature"], f"events[{index}].payload_signature"
        )

    event_pagination_key = default_pagination_key
    if "pagination_key" in raw and raw["pagination_key"] is not None:
        event_pagination_key = _validate_declared_pagination_key(
            raw["pagination_key"], f"events[{index}].pagination_key"
        )

    pagination_keys: set[str] = (
        {event_pagination_key} if event_pagination_key else set(_DEFAULT_PAGINATION_KEYS)
    )

    pagination_value: int | str | None = None
    if "page" in raw and raw["page"] is not None:
        pagination_value = _validate_page_value(raw["page"], f"events[{index}].page")
    elif "cursor" in raw and raw["cursor"] is not None:
        pagination_value = _validate_page_value(raw["cursor"], f"events[{index}].cursor")
    else:
        for pkey in sorted(pagination_keys):
            if pkey in merged_query and merged_query[pkey] is not None:
                pagination_value = _validate_page_value(
                    merged_query[pkey], f"events[{index}].query.{pkey}"
                )
                break

    query_redacted: dict[str, Any] = {}
    canonical_query_all: list[tuple[str, Any]] = []
    canonical_query_no_page: list[tuple[str, Any]] = []
    for key in sorted(merged_query):
        val = merged_query[key]
        if key in pagination_keys:
            if val is not None:
                val = _validate_page_value(val, f"events[{index}].query.{key}")
            query_redacted[key] = val
            canonical_query_all.append((key, val))
        else:
            query_redacted[key] = "<redacted>"
            digest_pair = (key, _sha256_prefix(val))
            canonical_query_all.append(digest_pair)
            canonical_query_no_page.append(digest_pair)

    query_digest = _sha256_prefix(canonical_query_all)
    query_digest_no_page = _sha256_prefix(canonical_query_no_page)

    return {
        "request_id": request_id,
        "navigation_id": navigation_id,
        "focus_seq": focus_seq,
        "method": method,
        "endpoint_template": endpoint_template,
        "query_redacted": query_redacted,
        "query_digest": query_digest,
        "query_digest_no_page": query_digest_no_page,
        "payload_signature": payload_signature,
        "pagination_value": pagination_value,
        "trigger": trigger,
        "retry_reason": retry_reason,
    }


def _evaluate_events(
    raw_events: list[dict[str, Any]],
    *,
    default_pagination_key: str | None,
    allowed_keys: frozenset[str],
) -> dict[str, Any]:
    events = [
        _normalize_event(
            item,
            index,
            default_pagination_key=default_pagination_key,
            allowed_keys=allowed_keys,
        )
        for index, item in enumerate(raw_events)
    ]

    seen_request_ids: set[str] = set()
    for event in events:
        if event["request_id"] in seen_request_ids:
            raise ValueError(f"duplicate request_id in events: {event['request_id']}")
        seen_request_ids.add(event["request_id"])

    logical_groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    pagination_series: dict[tuple[Any, ...], set[int | str]] = {}
    all_unique_pages: set[int | str] = set()
    unclassified_requests: list[dict[str, Any]] = []
    intentional: dict[str, list[dict[str, Any]]] = {
        "retries": [],
        "prefetches": [],
        "refreshes": [],
    }

    duplicate_count = 0
    logical_request_count = 0
    duplicate_request_ids: list[str] = []

    for event in events:
        if event["focus_seq"] is None:
            unclassified_requests.append(
                {
                    "request_id": event["request_id"],
                    "navigation_id": event["navigation_id"],
                    "method": event["method"],
                    "endpoint_template": event["endpoint_template"],
                    "query_redacted": event["query_redacted"],
                    "trigger": event["trigger"],
                    "reason": "missing_focus",
                }
            )
            continue

        if event["trigger"] in INTENTIONAL_TRIGGERS:
            summary: dict[str, Any] = {
                "request_id": event["request_id"],
                "navigation_id": event["navigation_id"],
                "focus_seq": event["focus_seq"],
                "method": event["method"],
                "endpoint_template": event["endpoint_template"],
                "query_redacted": event["query_redacted"],
                "trigger": event["trigger"],
            }
            if event["retry_reason"] is not None:
                summary["retry_reason"] = event["retry_reason"]
            if event["trigger"] == "retry":
                intentional["retries"].append(summary)
            elif event["trigger"] == "prefetch":
                intentional["prefetches"].append(summary)
            else:
                intentional["refreshes"].append(summary)
            logical_request_count += 1
            continue

        series_key = (
            event["navigation_id"],
            event["focus_seq"],
            event["method"],
            event["endpoint_template"],
            event["query_digest_no_page"],
            event["payload_signature"],
        )
        if event["pagination_value"] is not None:
            pagination_series.setdefault(series_key, set()).add(event["pagination_value"])
            all_unique_pages.add(event["pagination_value"])

        canonical_key = (
            event["navigation_id"],
            event["focus_seq"],
            event["method"],
            event["endpoint_template"],
            event["query_digest"],
            event["payload_signature"],
            event["pagination_value"],
        )
        if canonical_key in logical_groups:
            group = logical_groups[canonical_key]
            group["duplicate_request_ids"].append(event["request_id"])
            group["count"] += 1
            duplicate_request_ids.append(event["request_id"])
            duplicate_count += 1
        else:
            logical_groups[canonical_key] = {
                "navigation_id": event["navigation_id"],
                "focus_seq": event["focus_seq"],
                "method": event["method"],
                "endpoint_template": event["endpoint_template"],
                "query_redacted": event["query_redacted"],
                "query_digest": event["query_digest"],
                "payload_signature": event["payload_signature"],
                "pagination_value": event["pagination_value"],
                "primary_request_id": event["request_id"],
                "duplicate_request_ids": [],
                "count": 1,
            }
            logical_request_count += 1

    duplicate_groups = [
        group for group in logical_groups.values() if group["duplicate_request_ids"]
    ]
    duplicate_groups.sort(
        key=lambda g: (
            str(g["navigation_id"]),
            str(g["focus_seq"]),
            g["method"],
            g["endpoint_template"],
            g["primary_request_id"],
        )
    )

    distinct_pagination_count = sum(
        max(0, len(values) - 1) for values in pagination_series.values()
    )
    unique_pages = sorted(all_unique_pages, key=_page_sort_key)
    intentional_counts = {
        "retries": len(intentional["retries"]),
        "prefetches": len(intentional["prefetches"]),
        "refreshes": len(intentional["refreshes"]),
    }
    intentional_count = sum(intentional_counts.values())
    unclassified_count = len(unclassified_requests)

    if duplicate_count > 0:
        outcome = "failed"
    elif unclassified_count > 0:
        outcome = "inconclusive"
    else:
        outcome = "passed"

    return {
        "schema": SCHEMA_VERSION,
        "total_requests": len(events),
        "logical_request_count": logical_request_count,
        "duplicate_count": duplicate_count,
        "duplicate_request_ids": duplicate_request_ids,
        "duplicate_groups": duplicate_groups,
        "unique_pages": unique_pages,
        "distinct_pagination_count": distinct_pagination_count,
        "intentional": intentional,
        "intentional_counts": intentional_counts,
        "intentional_count": intentional_count,
        "unclassified_count": unclassified_count,
        "unclassified_requests": unclassified_requests,
        "outcome": outcome,
        "live_execution": "not_performed",
    }


def _evaluate_run_object(
    run_obj: dict[str, Any],
    *,
    field: str,
    inherited_pagination_key: str | None,
    inherited_allowed_keys: frozenset[str],
) -> dict[str, Any]:
    if not isinstance(run_obj, dict):
        raise ValueError(f"{field} must be an object")
    unknown = set(run_obj) - _RUN_KEYS
    if unknown:
        raise ValueError(f"{field} contains unknown keys: {', '.join(sorted(unknown))}")

    allowed_keys = inherited_allowed_keys | _extract_allowed_declared_keys(run_obj)
    _check_no_secrets(run_obj, allowed_keys=allowed_keys)
    pagination_key = inherited_pagination_key
    if "pagination_key" in run_obj and run_obj["pagination_key"] is not None:
        pagination_key = _validate_declared_pagination_key(
            run_obj["pagination_key"], f"{field}.pagination_key"
        )

    has_events = "events" in run_obj
    has_compact = any(key in run_obj for key in ("focus", "pages", "same_query"))
    if has_events and has_compact:
        raise ValueError(f"{field} must not mix events with compact focus/pages/same_query")
    if has_events:
        raw_events = run_obj["events"]
        if not isinstance(raw_events, list):
            raise ValueError(f"{field}.events must be a list")
    elif has_compact:
        if not all(key in run_obj for key in ("focus", "pages", "same_query")):
            raise ValueError(f"{field} compact form requires focus, pages, and same_query")
        raw_events = _normalize_compact_events(
            run_obj["focus"], run_obj["pages"], run_obj["same_query"]
        )
    else:
        raise ValueError(f"{field} must contain events or focus/pages/same_query")

    return _evaluate_events(
        raw_events,
        default_pagination_key=pagination_key,
        allowed_keys=allowed_keys,
    )


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Attribute duplicate network fetches to navigation focus purely in memory."""

    if not isinstance(request, dict):
        raise ValueError("duplicate-fetch request must be an object")
    unknown = set(request) - _TOP_LEVEL_KEYS
    if unknown:
        raise ValueError(
            f"duplicate-fetch request contains unknown keys: {', '.join(sorted(unknown))}"
        )

    schema = request.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise ValueError("duplicate-fetch request requires integer schema 1")

    allowed_keys = _extract_allowed_declared_keys(request)
    # Validate top-level keys with empty allowed_keys so no declared key can exempt top-level fields.
    top_level_payload = {
        key: val for key, val in request.items() if key not in ("events", "runs", "comparison")
    }
    _check_no_secrets(top_level_payload, allowed_keys=frozenset())
    if "events" in request:
        _check_no_secrets(request["events"], allowed_keys=allowed_keys)

    default_pagination_key: str | None = None
    if "pagination_key" in request and request["pagination_key"] is not None:
        default_pagination_key = _validate_declared_pagination_key(
            request["pagination_key"], "pagination_key"
        )

    has_given = "given" in request
    has_compact = any(key in request for key in ("focus", "pages", "same_query"))
    has_events = "events" in request
    has_runs = "runs" in request
    has_comparison = "comparison" in request

    mode_count = sum(
        bool(flag) for flag in (has_given, has_compact, has_events, has_runs, has_comparison)
    )
    if mode_count != 1:
        raise ValueError(
            "duplicate-fetch request must specify exactly one of: given, focus/pages/same_query, events, runs, or comparison"
        )

    if has_given:
        given = request["given"]
        if not isinstance(given, dict):
            raise ValueError("given must be an object")
        unknown_given = set(given) - _GIVEN_KEYS
        if unknown_given:
            raise ValueError(f"given contains unknown keys: {', '.join(sorted(unknown_given))}")
        if not all(key in given for key in ("focus", "pages", "same_query")):
            raise ValueError("given requires focus, pages, and same_query")
        raw_events = _normalize_compact_events(
            given["focus"], given["pages"], given["same_query"]
        )
        return _evaluate_events(
            raw_events,
            default_pagination_key=default_pagination_key,
            allowed_keys=allowed_keys,
        )

    if has_compact:
        if not all(key in request for key in ("focus", "pages", "same_query")):
            raise ValueError("compact form requires focus, pages, and same_query")
        raw_events = _normalize_compact_events(
            request["focus"], request["pages"], request["same_query"]
        )
        return _evaluate_events(
            raw_events,
            default_pagination_key=default_pagination_key,
            allowed_keys=allowed_keys,
        )

    if has_events:
        raw_events = request["events"]
        if not isinstance(raw_events, list):
            raise ValueError("events must be a list")
        return _evaluate_events(
            raw_events,
            default_pagination_key=default_pagination_key,
            allowed_keys=allowed_keys,
        )

    # Multi-run / comparison mode.
    container_name = "runs" if has_runs else "comparison"
    container = request[container_name]
    if not isinstance(container, dict) or not container:
        raise ValueError(f"{container_name} must be a non-empty object mapping run names to objects")

    run_reports: dict[str, dict[str, Any]] = {}
    per_run_counts: dict[str, dict[str, Any]] = {}
    highlighted_duplicates: list[dict[str, Any]] = []
    any_failed = False
    any_inconclusive = False

    for run_name in sorted(container):
        run_id = _validate_nonempty_str(run_name, f"{container_name} key")
        _check_no_secrets(run_id, allowed_keys=frozenset())
        run_report = _evaluate_run_object(
            container[run_name],
            field=f"{container_name}.{run_id}",
            inherited_pagination_key=default_pagination_key,
            inherited_allowed_keys=allowed_keys,
        )
        run_reports[run_id] = run_report
        per_run_counts[run_id] = {
            "total_requests": run_report["total_requests"],
            "logical_request_count": run_report["logical_request_count"],
            "duplicate_count": run_report["duplicate_count"],
            "distinct_pagination_count": run_report["distinct_pagination_count"],
            "intentional_count": run_report["intentional_count"],
            "unclassified_count": run_report["unclassified_count"],
            "outcome": run_report["outcome"],
        }
        if run_report["outcome"] == "failed":
            any_failed = True
        elif run_report["outcome"] == "inconclusive":
            any_inconclusive = True
        for group in run_report["duplicate_groups"]:
            highlighted_duplicates.append(
                {
                    "run": run_id,
                    "navigation_id": group["navigation_id"],
                    "focus_seq": group["focus_seq"],
                    "endpoint_template": group["endpoint_template"],
                    "duplicate_request_ids": list(group["duplicate_request_ids"]),
                    "count": group["count"],
                }
            )

    if any_failed:
        outcome = "failed"
    elif any_inconclusive:
        outcome = "inconclusive"
    else:
        outcome = "passed"

    return {
        "schema": SCHEMA_VERSION,
        "runs": run_reports,
        "comparison": {
            "per_run_counts": per_run_counts,
            "highlighted_duplicates": highlighted_duplicates,
        },
        "outcome": outcome,
        "live_execution": "not_performed",
    }


def _check_no_symlink_ancestors(path: Path) -> None:
    current = Path(os.path.abspath(str(path))).parent
    while current != current.parent:
        if current.is_symlink():
            raise ValueError("path ancestor must not be a symlink")
        current = current.parent


def load_request(path: str | Path) -> dict[str, Any]:
    """Load a duplicate-fetch request JSON file safely (no symlinks, <= 1 MiB)."""

    source = Path(path)
    _check_no_symlink_ancestors(source)
    if source.is_symlink():
        raise ValueError(f"duplicate-fetch request must not be a symlink: {source}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(source, flags)
    except OSError as exc:
        raise ValueError(
            f"cannot open duplicate-fetch request without following symlinks: {source}"
        ) from exc
    fd_open = True
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("duplicate-fetch request must be a regular file")
        if st.st_size > _MAX_REQUEST_BYTES:
            raise ValueError("duplicate-fetch request exceeds 1 MiB size limit")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(_MAX_REQUEST_BYTES + 1)
    except BaseException:
        if fd_open:
            os.close(fd)
            fd_open = False
        raise
    else:
        if fd_open:
            os.close(fd)
            fd_open = False
    if len(raw) > _MAX_REQUEST_BYTES:
        raise ValueError("duplicate-fetch request exceeds 1 MiB size limit")

    def reject_constant(value: str) -> Any:
        raise ValueError(f"non-finite JSON value: {value}")

    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        payload = json.loads(
            raw.decode("utf-8"),
            parse_constant=reject_constant,
            object_pairs_hook=reject_duplicates,
        )
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"malformed JSON in duplicate-fetch request: {source}") from exc
    if not isinstance(payload, dict):
        raise ValueError("duplicate-fetch request JSON must be an object")
    return payload


def write_report_atomic(path: str | Path, report: dict[str, Any]) -> Path:
    """Write a duplicate-fetch report JSON atomically with mode 0o600."""

    if not isinstance(report, dict):
        raise ValueError("report must be an object")
    target = Path(path)
    _check_no_symlink_ancestors(target)
    if target.is_symlink():
        raise ValueError("duplicate-fetch report output must not be a symlink")
    if target.exists() and target.is_dir():
        raise ValueError("duplicate-fetch report output must not be a directory")
    parent = _safe_parent(target)
    encoded = (
        json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{target.name}.", suffix=".tmp", dir=parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            os.fchmod(stream.fileno(), 0o600)
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        temporary = None
        return target
    finally:
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
