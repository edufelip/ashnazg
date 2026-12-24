"""Explicitly budgeted CI overflow planner (N06).

Zero import-time side effects. ``evaluate(request)`` is pure in-memory and
never mutates its input or performs filesystem, network, subprocess, or device
I/O. Planning never uploads, bills, reserves, or submits cloud jobs.
Filesystem access lives exclusively in ``load_request`` and
``write_report_atomic``.
"""

from __future__ import annotations

import datetime
import json
import math
import os
import re
import stat
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any

from .replay import contains_credential_literal

SCHEMA_VERSION = 1
_MAX_REQUEST_BYTES = 1024 * 1024
# Far above any real queue, price or budget, and small enough to stay finite.
_MAX_NUMBER = 10**12

_COMPACT_KEYS = frozenset({"estimate", "approved_limit", "queue"})
_COMPACT_TOP_LEVEL_KEYS = frozenset({"schema", "estimate", "approved_limit", "queue"})
_GIVEN_TOP_LEVEL_KEYS = frozenset({"schema", "given"})

_SCENARIO_REQUIRED_KEYS = frozenset({
    "local",
    "provider",
    "budget",
    "artifact_policy",
})
_SCENARIO_OPTIONAL_KEYS = frozenset({"scenario_id", "as_of_date"})
_SCENARIO_KEYS = _SCENARIO_REQUIRED_KEYS | _SCENARIO_OPTIONAL_KEYS

_RICH_TOP_LEVEL_KEYS = frozenset({"schema"}) | _SCENARIO_KEYS
_BATCH_TOP_LEVEL_KEYS = frozenset({"schema", "as_of_date", "scenarios"})

_LOCAL_REQUIRED_KEYS = frozenset({"queue_wait_s", "execution_s"})
_LOCAL_KEYS = _LOCAL_REQUIRED_KEYS | frozenset({"uncertainty_s"})

_PROVIDER_REQUIRED_KEYS = frozenset({
    "provider_id",
    "eligible",
    "available",
    "setup_overhead_s",
    "remote_queue_wait_s",
    "execution_s",
    "currency",
    "unit_price_per_minute",
    "billing_increment_s",
    "minimum_billable_s",
    "rate_card_reviewed_date",
    "rate_card_max_age_days",
})
_PROVIDER_KEYS = _PROVIDER_REQUIRED_KEYS | frozenset({"uncertainty_s"})

_BUDGET_KEYS = frozenset({"currency", "approved_limit"})

_ARTIFACT_POLICY_KEYS = frozenset({
    "visibility",
    "export_permitted",
    "consent_active",
    "allowlist_reviewed",
    "artifacts",
    "allowlist",
})

_VALID_VISIBILITIES = frozenset({"public", "private"})

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")

_SECRET_KEY_SUBSTRINGS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "api-key",
    "authorization",
    "cookie",
)

_TOKEN_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:ghp_[A-Za-z0-9]{8,}|gho_[A-Za-z0-9]{8,}|ghs_[A-Za-z0-9]{8,}|"
    r"ghu_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,}|sk-[A-Za-z0-9_-]{12,}|"
    r"xox[baprs]-[A-Za-z0-9-]{8,}|AIza[0-9A-Za-z_-]{8,}|AKIA[0-9A-Z]{8,})"
)


class DisabledOverflowProvider:
    """Mock provider that refuses all dispatch, upload, billing, and reservation calls."""

    def _refuse(self, action: str) -> None:
        raise RuntimeError(
            f"overflow provider is disabled; planning must not perform {action}"
        )

    def submit(self, *args: Any, **kwargs: Any) -> None:
        self._refuse("cloud submission")

    def upload(self, *args: Any, **kwargs: Any) -> None:
        self._refuse("artifact upload")

    def reserve(self, *args: Any, **kwargs: Any) -> None:
        self._refuse("live reservation")

    def bill(self, *args: Any, **kwargs: Any) -> None:
        self._refuse("billing request")


def _check_no_secrets(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            key_str = str(key)
            key_text = key_str.casefold()
            if any(part in key_text for part in _SECRET_KEY_SUBSTRINGS):
                raise ValueError("credential-like key is not allowed in overflow plan request")
            if _TOKEN_PREFIX_RE.search(key_str) is not None:
                raise ValueError("credential token prefix is not allowed in overflow plan request")
            if contains_credential_literal(key_str):
                raise ValueError("credential literal is not allowed in overflow plan request")
            _check_no_secrets(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_no_secrets(item)
    elif isinstance(value, str):
        if _TOKEN_PREFIX_RE.search(value) is not None:
            raise ValueError("credential token prefix is not allowed in overflow plan request")
        if contains_credential_literal(value):
            raise ValueError("credential literal is not allowed in overflow plan request")


def _strict_bool(value: Any, field: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field} must be a boolean")
    return value


def _strict_int(value: Any, field: str, *, minimum: int = 0) -> int:
    if type(value) is not int:
        raise ValueError(f"{field} must be an integer")
    if value < minimum:
        raise ValueError(f"{field} must be >= {minimum}")
    if value > _MAX_NUMBER:
        raise ValueError(f"{field} must be <= {_MAX_NUMBER}")
    return value


def _strict_non_negative_number(value: Any, field: str) -> float:
    if type(value) is bool or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite non-negative number")
    # The comparison also rejects NaN and infinity, and never converts huge integers.
    if not 0 <= value <= _MAX_NUMBER:
        raise ValueError(f"{field} must be a finite number between 0 and {_MAX_NUMBER}")
    return float(value)


def _optional_non_negative_number(value: Any, field: str) -> float | None:
    if value is None:
        return None
    return _strict_non_negative_number(value, field)


def _exact(value: float) -> Fraction:
    """Return the decimal value as written, without binary floating-point noise."""

    return Fraction(repr(value))


def _billable_seconds(used_s: Fraction, increment_s: int, minimum_s: int) -> int:
    # The minimum charge is also sold in whole increments, so round after applying it.
    return math.ceil(max(used_s, Fraction(minimum_s)) / increment_s) * increment_s


def _non_empty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _parse_iso_date(value: Any, field: str) -> tuple[str, datetime.date]:
    text = _non_empty_str(value, field)
    if _ISO_DATE_RE.fullmatch(text) is None:
        raise ValueError(f"{field} must be an ISO date (YYYY-MM-DD)")
    try:
        parsed = datetime.date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{field} is not a valid calendar date") from exc
    return text, parsed


def _check_keys(
    obj: Any,
    *,
    required: frozenset[str],
    allowed: frozenset[str],
    label: str,
) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError(f"{label} must be an object")
    unknown = set(obj) - allowed
    if unknown:
        raise ValueError(f"{label} contains unknown keys: {', '.join(sorted(map(str, unknown)))}")
    missing = required - set(obj)
    if missing:
        raise ValueError(f"{label} missing required keys: {', '.join(sorted(missing))}")
    return obj


def _parse_string_list(value: Any, field: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list of non-empty strings")
    return [_non_empty_str(item, f"{field}[{idx}]") for idx, item in enumerate(value)]


def _base_advisory_fields() -> dict[str, Any]:
    return {
        "schema": SCHEMA_VERSION,
        "advisory_only": True,
        "booking_performed": False,
        "live_execution": "not_performed",
        "cloud_submissions": 0,
        "uploads_performed": 0,
        "billing_requests": 0,
        "live_reservations": 0,
        "ci_required_checks_changed": False,
    }


def _evaluate_compact(raw_given: dict[str, Any]) -> dict[str, Any]:
    given = _check_keys(
        raw_given,
        required=_COMPACT_KEYS,
        allowed=_COMPACT_KEYS,
        label="given",
    )
    estimate = _optional_non_negative_number(given["estimate"], "estimate")
    approved_limit = _optional_non_negative_number(given["approved_limit"], "approved_limit")
    queue = _strict_non_negative_number(given["queue"], "queue")

    blocking_reasons: list[str] = []
    if approved_limit is None:
        blocking_reasons.append("missing_budget_cap")
    if estimate is None:
        blocking_reasons.append("unknown_cost")
    if estimate is not None and approved_limit is not None and estimate > approved_limit:
        blocking_reasons.append("over_budget")
    if not blocking_reasons:
        # The compact form carries no export policy, so it can never justify a remote job.
        blocking_reasons.append("artifact_policy_not_supplied")

    result = _base_advisory_fields()
    result.update({
        "mode": "compact",
        "route": "local_only",
        "outcome": "blocked",
        "blocking_reasons": blocking_reasons,
        "estimated_cost": estimate,
        "estimated_cost_upper": None,
        "approved_limit": approved_limit,
        "remote_queue_wait_s": queue,
        "billable_seconds": None,
        "currency": None,
        "local_total_s": None,
        "remote_total_s": None,
        "time_saved_s": None,
        "uncertainty": {"local_s": 0.0, "remote_s": 0.0, "combined_s": 0.0},
    })
    return result


def _evaluate_scenario(
    raw_scenario: Any,
    *,
    default_as_of_date: str | None = None,
    label: str = "scenario",
    allowed_keys: frozenset[str] = _SCENARIO_KEYS,
) -> dict[str, Any]:
    required_keys = _SCENARIO_REQUIRED_KEYS | (
        frozenset() if default_as_of_date is not None else frozenset({"as_of_date"})
    )
    scenario = _check_keys(
        raw_scenario,
        required=required_keys,
        allowed=allowed_keys,
        label=label,
    )

    scenario_id = (
        _non_empty_str(scenario["scenario_id"], f"{label}.scenario_id")
        if "scenario_id" in scenario
        else None
    )
    raw_as_of = scenario.get("as_of_date", default_as_of_date)
    as_of_text, as_of_date = _parse_iso_date(raw_as_of, f"{label}.as_of_date")

    local_raw = _check_keys(
        scenario["local"],
        required=_LOCAL_REQUIRED_KEYS,
        allowed=_LOCAL_KEYS,
        label=f"{label}.local",
    )
    local_queue_wait_s = _strict_non_negative_number(
        local_raw["queue_wait_s"], f"{label}.local.queue_wait_s"
    )
    local_execution_s = _strict_non_negative_number(
        local_raw["execution_s"], f"{label}.local.execution_s"
    )
    local_uncertainty_s = _strict_non_negative_number(
        local_raw.get("uncertainty_s", 0), f"{label}.local.uncertainty_s"
    )

    provider_raw = _check_keys(
        scenario["provider"],
        required=_PROVIDER_REQUIRED_KEYS,
        allowed=_PROVIDER_KEYS,
        label=f"{label}.provider",
    )
    provider_id = _non_empty_str(provider_raw["provider_id"], f"{label}.provider.provider_id")
    eligible = _strict_bool(provider_raw["eligible"], f"{label}.provider.eligible")
    available = _strict_bool(provider_raw["available"], f"{label}.provider.available")
    setup_overhead_s = _strict_non_negative_number(
        provider_raw["setup_overhead_s"], f"{label}.provider.setup_overhead_s"
    )
    remote_queue_wait_s = _strict_non_negative_number(
        provider_raw["remote_queue_wait_s"], f"{label}.provider.remote_queue_wait_s"
    )
    remote_execution_s = _strict_non_negative_number(
        provider_raw["execution_s"], f"{label}.provider.execution_s"
    )
    remote_uncertainty_s = _strict_non_negative_number(
        provider_raw.get("uncertainty_s", 0), f"{label}.provider.uncertainty_s"
    )
    provider_currency = _non_empty_str(provider_raw["currency"], f"{label}.provider.currency")
    unit_price_per_minute = _optional_non_negative_number(
        provider_raw["unit_price_per_minute"], f"{label}.provider.unit_price_per_minute"
    )
    billing_increment_s = _strict_int(
        provider_raw["billing_increment_s"], f"{label}.provider.billing_increment_s", minimum=1
    )
    minimum_billable_s = _strict_int(
        provider_raw["minimum_billable_s"], f"{label}.provider.minimum_billable_s", minimum=0
    )
    reviewed_text, reviewed_date = _parse_iso_date(
        provider_raw["rate_card_reviewed_date"], f"{label}.provider.rate_card_reviewed_date"
    )
    rate_card_max_age_days = _strict_int(
        provider_raw["rate_card_max_age_days"],
        f"{label}.provider.rate_card_max_age_days",
        minimum=1,
    )

    budget_raw = _check_keys(
        scenario["budget"],
        required=_BUDGET_KEYS,
        allowed=_BUDGET_KEYS,
        label=f"{label}.budget",
    )
    budget_currency = _non_empty_str(budget_raw["currency"], f"{label}.budget.currency")
    approved_limit = _optional_non_negative_number(
        budget_raw["approved_limit"], f"{label}.budget.approved_limit"
    )

    policy_raw = _check_keys(
        scenario["artifact_policy"],
        required=_ARTIFACT_POLICY_KEYS,
        allowed=_ARTIFACT_POLICY_KEYS,
        label=f"{label}.artifact_policy",
    )
    visibility = _non_empty_str(policy_raw["visibility"], f"{label}.artifact_policy.visibility")
    if visibility not in _VALID_VISIBILITIES:
        raise ValueError(f"{label}.artifact_policy.visibility must be 'public' or 'private'")
    export_permitted = _strict_bool(
        policy_raw["export_permitted"], f"{label}.artifact_policy.export_permitted"
    )
    consent_active = _strict_bool(
        policy_raw["consent_active"], f"{label}.artifact_policy.consent_active"
    )
    allowlist_reviewed = _strict_bool(
        policy_raw["allowlist_reviewed"], f"{label}.artifact_policy.allowlist_reviewed"
    )
    artifacts = _parse_string_list(policy_raw["artifacts"], f"{label}.artifact_policy.artifacts")
    allowlist = _parse_string_list(policy_raw["allowlist"], f"{label}.artifact_policy.allowlist")
    allowlist_set = set(allowlist)

    # Always compute timing and billable estimates.
    local_total_s = round(local_queue_wait_s + local_execution_s, 6)
    remote_total_s = round(setup_overhead_s + remote_queue_wait_s + remote_execution_s, 6)
    time_saved_s = round(local_total_s - remote_total_s, 6)

    combined_uncertainty_s = round(local_uncertainty_s + remote_uncertainty_s, 6)

    # The upper bound assumes the whole remote uncertainty turns into billed time.
    used_s = _exact(setup_overhead_s) + _exact(remote_execution_s)
    billable_seconds = _billable_seconds(used_s, billing_increment_s, minimum_billable_s)
    billable_seconds_upper = _billable_seconds(
        used_s + _exact(remote_uncertainty_s), billing_increment_s, minimum_billable_s
    )

    exact_cost: Fraction | None = None
    exact_cost_upper: Fraction | None = None
    if unit_price_per_minute is not None:
        price = _exact(unit_price_per_minute)
        exact_cost = price * billable_seconds / 60
        exact_cost_upper = price * billable_seconds_upper / 60

    # Evaluate all fail-closed gates without short-circuiting.
    blocking_reasons: list[str] = []
    if approved_limit is None:
        blocking_reasons.append("missing_budget_cap")
    if unit_price_per_minute is None:
        blocking_reasons.append("unknown_cost")

    rate_card_age_days = (as_of_date - reviewed_date).days
    if rate_card_age_days < 0:
        blocking_reasons.append("future_rate_card")
    elif rate_card_age_days > rate_card_max_age_days:
        blocking_reasons.append("stale_rate_card")

    if budget_currency != provider_currency:
        blocking_reasons.append("currency_mismatch")
    if not eligible:
        blocking_reasons.append("provider_not_eligible")
    if not available:
        blocking_reasons.append("provider_unavailable")
    if not export_permitted:
        blocking_reasons.append(
            "private_export_not_permitted" if visibility == "private" else "export_not_permitted"
        )
    if not consent_active:
        blocking_reasons.append("consent_revoked")
    if not allowlist_reviewed:
        blocking_reasons.append("allowlist_not_reviewed")
    if not artifacts:
        blocking_reasons.append("artifacts_not_declared")
    if any(artifact not in allowlist_set for artifact in artifacts):
        blocking_reasons.append("artifact_not_in_allowlist")
    if exact_cost is not None and exact_cost_upper is not None and approved_limit is not None:
        # Compare exact values; the rounded report fields could hide a small overrun.
        if exact_cost > _exact(approved_limit):
            blocking_reasons.append("over_budget")
        elif exact_cost_upper > _exact(approved_limit):
            blocking_reasons.append("over_budget_within_uncertainty")
    if remote_total_s >= local_total_s:
        blocking_reasons.append("local_faster_or_equal")
    elif time_saved_s <= combined_uncertainty_s:
        blocking_reasons.append("savings_within_uncertainty")

    route = "proposed_overflow" if not blocking_reasons else "local_only"
    outcome = "passed" if not blocking_reasons else "blocked"

    result = _base_advisory_fields()
    result.update({
        "mode": "scenario",
        "as_of_date": as_of_text,
        "provider_id": provider_id,
        "route": route,
        "outcome": outcome,
        "blocking_reasons": blocking_reasons,
        "local_total_s": local_total_s,
        "remote_total_s": remote_total_s,
        "time_saved_s": time_saved_s,
        "billable_seconds": billable_seconds,
        "billable_seconds_upper": billable_seconds_upper,
        "estimated_cost": None if exact_cost is None else round(float(exact_cost), 6),
        "estimated_cost_upper": (
            None if exact_cost_upper is None else round(float(exact_cost_upper), 6)
        ),
        "approved_limit": approved_limit,
        "currency": budget_currency if budget_currency == provider_currency else provider_currency,
        "budget_currency": budget_currency,
        "provider_currency": provider_currency,
        "rate_card_reviewed_date": reviewed_text,
        "rate_card_age_days": rate_card_age_days,
        "uncertainty": {
            "local_s": local_uncertainty_s,
            "remote_s": remote_uncertainty_s,
            "combined_s": combined_uncertainty_s,
        },
    })
    if scenario_id is not None:
        result["scenario_id"] = scenario_id
    return result


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Evaluate overflow routing purely in memory without mutating *request*."""

    if not isinstance(request, dict):
        raise ValueError("overflow plan request must be an object")
    _check_no_secrets(request)

    schema = request.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise ValueError("overflow plan request requires integer schema 1")

    keys = set(request)
    if "given" in keys:
        _check_keys(
            request,
            required=_GIVEN_TOP_LEVEL_KEYS,
            allowed=_GIVEN_TOP_LEVEL_KEYS,
            label="request",
        )
        return _evaluate_compact(request["given"])

    if "scenarios" in keys:
        _check_keys(
            request,
            required=frozenset({"schema", "scenarios"}),
            allowed=_BATCH_TOP_LEVEL_KEYS,
            label="request",
        )
        default_as_of: str | None = None
        if "as_of_date" in request:
            default_as_of, _ = _parse_iso_date(request["as_of_date"], "as_of_date")
        raw_scenarios = request["scenarios"]
        if not isinstance(raw_scenarios, list) or not raw_scenarios:
            raise ValueError("scenarios must be a non-empty list")
        results = [
            _evaluate_scenario(
                item,
                default_as_of_date=default_as_of,
                label=f"scenarios[{idx}]",
                allowed_keys=_SCENARIO_KEYS,
            )
            for idx, item in enumerate(raw_scenarios)
        ]
        scenario_ids = [item["scenario_id"] for item in results if "scenario_id" in item]
        if len(set(scenario_ids)) != len(scenario_ids):
            raise ValueError("scenarios must not repeat a scenario_id")
        dates = {item["as_of_date"] for item in results} | ({default_as_of} - {None})
        if len(dates) != 1:
            raise ValueError("scenarios in one batch must share the same as_of_date")
        summary = _base_advisory_fields()
        summary.update({
            "mode": "scenarios",
            "as_of_date": dates.pop(),
            "scenario_count": len(results),
            "proposed_overflow_count": sum(1 for r in results if r["route"] == "proposed_overflow"),
            "local_only_count": sum(1 for r in results if r["route"] == "local_only"),
            "outcome": "passed" if all(r["outcome"] == "passed" for r in results) else "blocked",
            "scenarios": results,
        })
        return summary

    if keys & _COMPACT_KEYS and not (keys & _SCENARIO_REQUIRED_KEYS):
        _check_keys(
            request,
            required=_COMPACT_TOP_LEVEL_KEYS,
            allowed=_COMPACT_TOP_LEVEL_KEYS,
            label="request",
        )
        return _evaluate_compact({key: request[key] for key in _COMPACT_KEYS})

    return _evaluate_scenario(
        request,
        default_as_of_date=None,
        label="request",
        allowed_keys=_RICH_TOP_LEVEL_KEYS,
    )


def _check_no_symlink_ancestors(path: Path) -> None:
    raw = Path(path) if path.is_absolute() else Path(os.getcwd()) / path
    parts = raw.parts
    if not parts:
        return
    current = Path(parts[0])
    for part in parts[1:-1]:
        if part == ".":
            continue
        if part == "..":
            current = current.parent
            continue
        current = current / part
        if current.is_symlink():
            raise ValueError("path parent must not be a symlink")


def load_request(path: str | Path) -> dict[str, Any]:
    """Load an overflow-plan request JSON file safely (no symlinks, <= 1 MiB)."""

    source = Path(path)
    _check_no_symlink_ancestors(source)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(source, flags)
    except OSError as exc:
        raise ValueError(
            f"cannot open overflow plan request without following symlinks: {source}"
        ) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("overflow plan request must be a regular file")
        if st.st_size > _MAX_REQUEST_BYTES:
            raise ValueError("overflow plan request exceeds 1 MiB size limit")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(_MAX_REQUEST_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > _MAX_REQUEST_BYTES:
        raise ValueError("overflow plan request exceeds 1 MiB size limit")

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
        raise ValueError(f"malformed JSON in overflow plan request: {source}") from exc
    if not isinstance(payload, dict):
        raise ValueError("overflow plan request JSON must be an object")
    return payload


def write_report_atomic(path: str | Path, report: dict[str, Any]) -> Path:
    """Write an overflow-plan report JSON atomically with mode 0o600."""

    if not isinstance(report, dict):
        raise ValueError("report must be an object")
    target = Path(path)
    _check_no_symlink_ancestors(target)
    if target.is_symlink():
        raise ValueError("overflow plan report output must not be a symlink")
    if target.exists() and target.is_dir():
        raise ValueError("overflow plan report output must not be a directory")
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    _check_no_symlink_ancestors(target)
    encoded = (
        json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")
    temporary: Path | None = None
    fd_open = False
    fd = -1
    try:
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=parent
        )
        fd_open = True
        temporary = Path(temp_name)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb", closefd=True) as stream:
            fd_open = False
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        temporary = None
        return target
    except BaseException:
        if fd_open and fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
        raise
