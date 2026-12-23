"""Pure in-memory provider capability matrix evaluation (G01).

Evaluates whether a requested preview, export, analytics, or external action is
``available_locally``, ``eligible_for_review``, ``unavailable``, or ``unknown``
against a dated, reviewed local policy table.

Evaluation order is strictly fail-closed:
1. Policy completeness and freshness (unknown/incomplete/expired -> ``unknown``).
2. Provider audience and account-class restrictions (BEFORE credentials/scopes/approval).
3. Local-only preview/export operations without account requirements.
4. Account credentials, required scopes, and explicit user approval.

``evaluate(request)`` performs zero filesystem, subprocess, or network I/O and
never mutates its input.  File loading and writing live in ``load_request`` and
``write_report_atomic``.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import stat
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from scripts.experience.contracts import SCHEMA_VERSION, identifier, write_json_atomic
from scripts.experience.replay import contains_credential_literal

MAX_FILE_BYTES = 1024 * 1024  # 1 MiB
CATEGORIES = frozenset({"preview", "export", "analytics", "external_action"})
STATUSES = frozenset({"available_locally", "eligible_for_review", "unavailable", "unknown"})

_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
_TOKEN_PREFIX_RE = re.compile(
    r"(?:^|[\s=:,'\"])(?:ghp_[A-Za-z0-9]{16,}|gho_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|sk-[A-Za-z0-9_-]{16,}|xox[baprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{20,}|AKIA[0-9A-Z]{16})"
)
_EXTRA_SECRET_KEYS = frozenset({"apikey"})
_REQUEST_KEYS = frozenset({"schema", "as_of_date", "policy_rules", "queries"})
_QUERY_KEYS = frozenset({
    "id",
    "provider",
    "operation",
    "profile",
    "intended_use",
    "account_class",
    "credentials_present",
    "granted_scopes",
    "user_approved",
    "operator_confirmed",
    "policy_current",
    "policy_fixture",
})
_RULE_KEYS = frozenset({
    "provider",
    "operation",
    "category",
    "official_url",
    "reviewed_date",
    "max_age_days",
    "permitted_audiences",
    "eligible_account_classes",
    "required_scopes",
    "requires_credentials",
    "requires_user_approval",
    "requires_app_review",
    "human_export_alternative",
})
_DEFAULT_HUMAN_EXPORT = "local_handoff_export"

DEFAULT_RULES: tuple[dict[str, Any], ...] = (
    {
        "provider": "local",
        "operation": "local_crop_preview",
        "category": "preview",
        "official_url": "https://developer.android.com/develop/ui/compose/sharing/send",
        "reviewed_date": "2026-12-23",
        "max_age_days": 180,
        "permitted_audiences": ["any"],
        "eligible_account_classes": ["any"],
        "required_scopes": [],
        "requires_credentials": False,
        "requires_user_approval": False,
        "requires_app_review": False,
        "human_export_alternative": "local_crop_preview",
    },
    {
        "provider": "local",
        "operation": "local_handoff_export",
        "category": "export",
        "official_url": "https://developer.android.com/develop/ui/compose/sharing/send",
        "reviewed_date": "2026-12-23",
        "max_age_days": 180,
        "permitted_audiences": ["any"],
        "eligible_account_classes": ["any"],
        "required_scopes": [],
        "requires_credentials": False,
        "requires_user_approval": False,
        "requires_app_review": False,
        "human_export_alternative": "local_handoff_export",
    },
    {
        "provider": "tiktok",
        "operation": "tiktok_direct_post",
        "category": "external_action",
        "official_url": "https://developers.tiktok.com/docs/en/content-posting-api-overview",
        "reviewed_date": "2026-12-23",
        "max_age_days": 180,
        "permitted_audiences": ["public_creator_app"],
        "eligible_account_classes": ["creator", "business"],
        "required_scopes": ["video.publish"],
        "requires_credentials": True,
        "requires_user_approval": True,
        "requires_app_review": True,
        "human_export_alternative": "local_crop_preview_and_manual_upload",
    },
    {
        "provider": "instagram",
        "operation": "instagram_publish",
        "category": "external_action",
        "official_url": "https://www.postman.com/meta/instagram/documentation/6yqw8pt/instagram-api",
        "reviewed_date": "2026-12-23",
        "max_age_days": 180,
        "permitted_audiences": ["internal_only", "public_creator_app"],
        "eligible_account_classes": ["professional"],
        "required_scopes": ["instagram_content_publish"],
        "requires_credentials": True,
        "requires_user_approval": True,
        "requires_app_review": True,
        "human_export_alternative": "local_crop_preview_and_manual_share",
    },
    {
        "provider": "instagram",
        "operation": "instagram_insights",
        "category": "analytics",
        "official_url": "https://www.postman.com/meta/instagram/documentation/6yqw8pt/instagram-api",
        "reviewed_date": "2026-12-23",
        "max_age_days": 180,
        "permitted_audiences": ["internal_only", "public_creator_app"],
        "eligible_account_classes": ["professional"],
        "required_scopes": ["instagram_basic", "instagram_manage_insights"],
        "requires_credentials": True,
        "requires_user_approval": False,
        "requires_app_review": False,
        "human_export_alternative": "manual_insights_export",
    },
)


def _check_keys(obj: Any, allowed: frozenset[str], label: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError(f"{label} must be an object")
    unknown = set(obj) - allowed
    if unknown:
        raise ValueError(f"unknown {label} keys: {','.join(sorted(unknown))}")
    return obj


def _has_extra_secret_key(value: Any) -> bool:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if str(key).casefold() in _EXTRA_SECRET_KEYS:
                return True
            if _has_extra_secret_key(item):
                return True
        return False
    if isinstance(value, (list, tuple)):
        return any(_has_extra_secret_key(item) for item in value)
    return False


def _has_token_prefix(value: Any) -> bool:
    if isinstance(value, str):
        return _TOKEN_PREFIX_RE.search(value) is not None
    if isinstance(value, Mapping):
        return any(_has_token_prefix(key) or _has_token_prefix(item) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return any(_has_token_prefix(item) for item in value)
    return False


def _is_valid_official_url(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return False
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and bool(parsed.hostname)
        and parsed.username is None
        and parsed.password is None
        and not parsed.query
        and not parsed.fragment
    )


def _reject_secrets(value: Any, label: str = "request") -> None:
    if _has_extra_secret_key(value) or contains_credential_literal(value) or _has_token_prefix(value):
        raise ValueError(f"{label} must not contain secrets or credential literals")


def _require_bool(value: Any, field: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field} must be a boolean")
    return value


def _require_date(value: Any, field: str) -> datetime.date:
    if not isinstance(value, str) or _DATE_RE.fullmatch(value) is None:
        raise ValueError(f"{field} must be a YYYY-MM-DD calendar date")
    try:
        return datetime.date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field} must be a valid YYYY-MM-DD calendar date") from exc


def _require_id(value: Any, field: str) -> str:
    try:
        return identifier(value)
    except ValueError as exc:
        raise ValueError(f"{field} must be a bounded semantic identifier") from exc


def _parse_string_list(value: Any, field: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list of strings")
    result: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item:
            raise ValueError(f"{field}[{index}] must be a non-empty string")
        result.append(item)
    return result


def _parse_rule(raw: Any, index: int) -> dict[str, Any]:
    rule = _check_keys(raw, _RULE_KEYS, f"policy_rules[{index}]")
    if "provider" not in rule or "operation" not in rule:
        raise ValueError(f"policy_rules[{index}] requires provider and operation")
    provider = _require_id(rule["provider"], f"policy_rules[{index}].provider")
    operation = _require_id(rule["operation"], f"policy_rules[{index}].operation")
    parsed: dict[str, Any] = {"provider": provider, "operation": operation}

    if "category" in rule:
        category = rule["category"]
        if not isinstance(category, str) or category not in CATEGORIES:
            raise ValueError(f"policy_rules[{index}].category is invalid")
        parsed["category"] = category
    if "official_url" in rule:
        url = rule["official_url"]
        if not isinstance(url, str):
            raise ValueError(f"policy_rules[{index}].official_url must be a string")
        parsed["official_url"] = url
    if "reviewed_date" in rule:
        if not isinstance(rule["reviewed_date"], str):
            raise ValueError(f"policy_rules[{index}].reviewed_date must be a string")
        parsed["reviewed_date"] = rule["reviewed_date"]
    if "max_age_days" in rule:
        max_age = rule["max_age_days"]
        if type(max_age) is not int or max_age < 1:
            raise ValueError(f"policy_rules[{index}].max_age_days must be a positive integer")
        parsed["max_age_days"] = max_age
    if "permitted_audiences" in rule:
        parsed["permitted_audiences"] = _parse_string_list(
            rule["permitted_audiences"], f"policy_rules[{index}].permitted_audiences"
        )
    if "eligible_account_classes" in rule:
        parsed["eligible_account_classes"] = _parse_string_list(
            rule["eligible_account_classes"], f"policy_rules[{index}].eligible_account_classes"
        )
    if "required_scopes" in rule:
        parsed["required_scopes"] = _parse_string_list(
            rule["required_scopes"], f"policy_rules[{index}].required_scopes"
        )
    for bool_field in ("requires_credentials", "requires_user_approval", "requires_app_review"):
        if bool_field in rule:
            parsed[bool_field] = _require_bool(rule[bool_field], f"policy_rules[{index}].{bool_field}")
    if "human_export_alternative" in rule:
        alt = rule["human_export_alternative"]
        if not isinstance(alt, str) or not alt:
            raise ValueError(f"policy_rules[{index}].human_export_alternative must be a non-empty string")
        parsed["human_export_alternative"] = alt
    return parsed


def _build_rule_index(raw_rules: Any) -> dict[tuple[str, str], dict[str, Any]]:
    index: dict[tuple[str, str], dict[str, Any]] = {
        (rule["provider"], rule["operation"]): dict(rule) for rule in DEFAULT_RULES
    }
    if raw_rules is None:
        return index
    if not isinstance(raw_rules, list):
        raise ValueError("policy_rules must be a list")
    seen: set[tuple[str, str]] = set()
    for position, raw_rule in enumerate(raw_rules):
        parsed = _parse_rule(raw_rule, position)
        key = (parsed["provider"], parsed["operation"])
        if key in seen:
            raise ValueError(f"duplicate policy_rules entry for {key[0]}/{key[1]}")
        seen.add(key)
        index[key] = parsed
    return index


def _parse_query(raw: Any, index: int) -> dict[str, Any]:
    query = _check_keys(raw, _QUERY_KEYS, f"queries[{index}]")
    if "provider" not in query or "operation" not in query:
        raise ValueError(f"queries[{index}] requires provider and operation")
    provider = _require_id(query["provider"], f"queries[{index}].provider")
    operation = _require_id(query["operation"], f"queries[{index}].operation")

    has_profile = "profile" in query
    has_intended_use = "intended_use" in query
    if not has_profile and not has_intended_use:
        raise ValueError(f"queries[{index}] requires profile or intended_use")
    if has_profile and has_intended_use:
        profile = _require_id(query["profile"], f"queries[{index}].profile")
        intended_use = _require_id(query["intended_use"], f"queries[{index}].intended_use")
        if profile != intended_use:
            raise ValueError(f"queries[{index}] profile and intended_use must match when both are provided")
        audience = intended_use
    elif has_intended_use:
        audience = _require_id(query["intended_use"], f"queries[{index}].intended_use")
    else:
        audience = _require_id(query["profile"], f"queries[{index}].profile")

    account_class_raw = query.get("account_class", "unspecified")
    if not isinstance(account_class_raw, str):
        raise ValueError(f"queries[{index}].account_class must be a string")
    account_class = _require_id(account_class_raw, f"queries[{index}].account_class")

    parsed: dict[str, Any] = {
        "provider": provider,
        "operation": operation,
        "profile": audience,
        "intended_use": audience,
        "account_class": account_class,
        "credentials_present": _require_bool(
            query.get("credentials_present", False), f"queries[{index}].credentials_present"
        ),
        "granted_scopes": _parse_string_list(
            query.get("granted_scopes", []), f"queries[{index}].granted_scopes"
        ),
        "user_approved": _require_bool(
            query.get("user_approved", False), f"queries[{index}].user_approved"
        ),
        "operator_confirmed": _require_bool(
            query.get("operator_confirmed", False), f"queries[{index}].operator_confirmed"
        ),
        "policy_current": _require_bool(
            query.get("policy_current", True), f"queries[{index}].policy_current"
        ),
    }
    if "id" in query:
        parsed["id"] = _require_id(query["id"], f"queries[{index}].id")
    if "policy_fixture" in query:
        parsed["policy_fixture"] = _require_id(query["policy_fixture"], f"queries[{index}].policy_fixture")
    return parsed


def _policy_row(
    query: dict[str, Any],
    rule: dict[str, Any] | None,
    *,
    available: bool,
    status: str,
    requires_account_connection: bool,
    reasons: list[str],
    missing_conditions: list[str],
) -> dict[str, Any]:
    human_alt = (
        rule.get("human_export_alternative", _DEFAULT_HUMAN_EXPORT)
        if rule is not None
        else _DEFAULT_HUMAN_EXPORT
    )
    raw_url = rule.get("official_url") if rule is not None else None
    official_url = raw_url if _is_valid_official_url(raw_url) else None
    row: dict[str, Any] = {
        "provider": query["provider"],
        "operation": query["operation"],
        "category": rule.get("category") if rule is not None else None,
        "profile": query["profile"],
        "intended_use": query["intended_use"],
        "account_class": query["account_class"],
        "available": available,
        "status": status,
        "requires_account_connection": requires_account_connection,
        "requires_app_review": bool(rule.get("requires_app_review", False)) if rule is not None else False,
        "official_url": official_url,
        "reviewed_date": rule.get("reviewed_date") if rule is not None else None,
        "reasons": reasons,
        "missing_conditions": missing_conditions,
        "human_export_alternative": human_alt,
        "outbound_requests": 0,
        "remote_write_exposed": False,
        "drafts_created": 0,
        "uploads_performed": 0,
    }
    if "id" in query:
        row["id"] = query["id"]
    if "policy_fixture" in query:
        row["policy_fixture"] = query["policy_fixture"]
    return row


def _evaluate_query(
    query: dict[str, Any],
    rule: dict[str, Any] | None,
    as_of_date: datetime.date,
) -> dict[str, Any]:
    # Step A: Policy completeness and freshness.
    if rule is None:
        return _policy_row(
            query,
            None,
            available=False,
            status="unknown",
            requires_account_connection=False,
            reasons=["policy_unknown"],
            missing_conditions=["reviewed_policy_rule"],
        )

    if not query["policy_current"]:
        return _policy_row(
            query,
            rule,
            available=False,
            status="unknown",
            requires_account_connection=bool(rule.get("requires_credentials", False)),
            reasons=["policy_expired"],
            missing_conditions=["current_policy_snapshot"],
        )

    official_url = rule.get("official_url")
    reviewed_date_raw = rule.get("reviewed_date")
    permitted_audiences = rule.get("permitted_audiences")
    eligible_account_classes = rule.get("eligible_account_classes")
    if (
        not _is_valid_official_url(official_url)
        or not isinstance(reviewed_date_raw, str)
        or not permitted_audiences
        or not eligible_account_classes
        or rule.get("category") not in CATEGORIES
    ):
        return _policy_row(
            query,
            rule,
            available=False,
            status="unknown",
            requires_account_connection=bool(rule.get("requires_credentials", False)),
            reasons=["policy_incomplete"],
            missing_conditions=["complete_policy_metadata"],
        )

    try:
        reviewed_date = _require_date(reviewed_date_raw, "reviewed_date")
    except ValueError:
        return _policy_row(
            query,
            rule,
            available=False,
            status="unknown",
            requires_account_connection=bool(rule.get("requires_credentials", False)),
            reasons=["policy_incomplete"],
            missing_conditions=["valid_reviewed_date"],
        )

    max_age_days = rule.get("max_age_days", 180)
    age_days = (as_of_date - reviewed_date).days
    if age_days < 0:
        return _policy_row(
            query,
            rule,
            available=False,
            status="unknown",
            requires_account_connection=bool(rule.get("requires_credentials", False)),
            reasons=["policy_future_dated"],
            missing_conditions=["current_policy_snapshot"],
        )
    if age_days > max_age_days:
        return _policy_row(
            query,
            rule,
            available=False,
            status="unknown",
            requires_account_connection=bool(rule.get("requires_credentials", False)),
            reasons=["policy_expired"],
            missing_conditions=["current_policy_snapshot"],
        )

    # Step B: Provider restrictions BEFORE account permission and user approval.
    audience = query["profile"]
    account_class = query["account_class"]
    restriction_reasons: list[str] = []
    if "any" not in permitted_audiences and audience not in permitted_audiences:
        restriction_reasons.append("provider_audience_restricted")
    if "any" not in eligible_account_classes and account_class not in eligible_account_classes:
        restriction_reasons.append("account_class_ineligible")
    if restriction_reasons:
        return _policy_row(
            query,
            rule,
            available=False,
            status="unavailable",
            requires_account_connection=bool(rule.get("requires_credentials", False)),
            reasons=restriction_reasons,
            missing_conditions=[],
        )

    # Step C: Local-only preview/export.
    requires_credentials = bool(rule.get("requires_credentials", False))
    if rule["category"] in {"preview", "export"} and not requires_credentials:
        return _policy_row(
            query,
            rule,
            available=True,
            status="available_locally",
            requires_account_connection=False,
            reasons=["local_only_no_account_required"],
            missing_conditions=[],
        )

    # Step D: Account permission and user approval.
    missing_conditions: list[str] = []
    if requires_credentials and not query["credentials_present"]:
        missing_conditions.append("missing_credentials")
    granted_scopes = set(query["granted_scopes"])
    for scope in rule.get("required_scopes", []):
        if scope not in granted_scopes:
            missing_conditions.append(f"missing_scope:{scope}")
    if bool(rule.get("requires_user_approval", False)) and not query["user_approved"]:
        missing_conditions.append("missing_user_approval")

    if missing_conditions:
        return _policy_row(
            query,
            rule,
            available=False,
            status="unavailable",
            requires_account_connection=requires_credentials,
            reasons=["missing_requirements"],
            missing_conditions=missing_conditions,
        )

    return _policy_row(
        query,
        rule,
        available=True,
        status="eligible_for_review",
        requires_account_connection=requires_credentials,
        reasons=["eligible_for_review_no_remote_write"],
        missing_conditions=[],
    )


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Evaluate provider capability queries strictly in memory.

    Raises ``ValueError`` on malformed input, unknown keys, invalid dates, or
    any embedded secret/credential literal.  Never mutates *request*.
    """
    _check_keys(request, _REQUEST_KEYS, "request")
    _reject_secrets(request, "request")
    if "schema" not in request or type(request["schema"]) is not int or request["schema"] != SCHEMA_VERSION:
        raise ValueError("schema must be integer 1")
    if "as_of_date" not in request:
        raise ValueError("as_of_date is required")
    as_of_date = _require_date(request["as_of_date"], "as_of_date")
    if "queries" not in request:
        raise ValueError("queries is required")
    raw_queries = request["queries"]
    if not isinstance(raw_queries, list) or not raw_queries:
        raise ValueError("queries must be a non-empty list")

    rule_index = _build_rule_index(request.get("policy_rules"))
    queries = [_parse_query(item, index) for index, item in enumerate(raw_queries)]
    results = [
        _evaluate_query(query, rule_index.get((query["provider"], query["operation"])), as_of_date)
        for query in queries
    ]

    if any(row["status"] == "unavailable" for row in results):
        outcome = "failed"
        summary_status = "unavailable"
    elif any(row["status"] == "unknown" for row in results):
        outcome = "inconclusive"
        summary_status = "unknown"
    elif any(row["status"] == "eligible_for_review" for row in results):
        outcome = "passed"
        summary_status = "eligible_for_review"
    else:
        outcome = "passed"
        summary_status = "available_locally"

    report: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "as_of_date": as_of_date.isoformat(),
        "available": all(row["available"] for row in results),
        "status": summary_status,
        "outcome": outcome,
        "outbound_requests": 0,
        "remote_write_exposed": False,
        "drafts_created": 0,
        "uploads_performed": 0,
        "live_execution": "not_performed",
        "results": results,
    }
    if len(results) == 1:
        only = results[0]
        report["available"] = only["available"]
        report["status"] = only["status"]
        report["reasons"] = list(only["reasons"])
        report["missing_conditions"] = list(only["missing_conditions"])
        report["human_export_alternative"] = only["human_export_alternative"]
    return report


def _reject_symlink_ancestors(target: Path) -> None:
    current = target.parent
    while current != current.parent:
        if current.is_symlink():
            raise ValueError(f"request parent must not be a symlink: {current}")
        current = current.parent


def load_request(path: str | Path) -> dict[str, Any]:
    """Load a bounded JSON request without following symlinks."""
    target = Path(path)
    _reject_symlink_ancestors(target)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags)
    except OSError as exc:
        raise ValueError(f"cannot open request file safely: {target}") from exc
    try:
        mode = os.fstat(fd).st_mode
        if not stat.S_ISREG(mode):
            raise ValueError("request path must be a regular file")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            raw = stream.read(MAX_FILE_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("request file exceeds 1 MiB limit")

    def reject_constant(constant: str) -> None:
        raise ValueError(f"non-finite JSON value: {constant}")

    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        data = json.loads(
            raw.decode("utf-8"),
            parse_constant=reject_constant,
            object_pairs_hook=reject_duplicates,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"malformed JSON request: {target}") from exc
    if not isinstance(data, dict):
        raise ValueError("request JSON must be an object")
    return data


def write_report_atomic(path: str | Path, report: dict[str, Any]) -> Path:
    """Atomically write an evaluated capability matrix report (<= 1 MiB)."""
    encoded = (json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    if len(encoded) > MAX_FILE_BYTES:
        raise ValueError("report exceeds 1 MiB limit")
    return write_json_atomic(path, report)
