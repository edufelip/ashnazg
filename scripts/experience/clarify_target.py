"""Offline clarification and target disambiguation evaluator (F02).

Applies task constraints before counting visible candidates, resolves unique
stable IDs with zero questions, asks one bounded non-sensitive question when
required slots are missing or two or more valid targets remain, refuses when
no valid target is available, and re-reads candidates after a reply to discard
stale replies and block removed or replaced rows from authorizing an action.

``evaluate(request)`` is pure and in-memory: it never mutates ``request`` and
performs zero filesystem, network, subprocess, or device I/O.  Bounded,
symlink-safe file helpers live separately in ``load_request`` and
``write_report_atomic``.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any, Mapping

from .replay import contains_credential_literal

SCHEMA_VERSION = 1
_MAX_FILE_BYTES = 1024 * 1024  # 1 MiB
_MAX_TEXT_LENGTH = 1024
_MAX_ID_LENGTH = 128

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
_SAFE_FIELD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}\Z")
_SAFE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,127}\Z")

_BATCH_KEYS = frozenset({"schema", "scenarios"})
_SCENARIO_KEYS = frozenset({"id", "description", "request"})

_REQUEST_KEYS = frozenset({
    "schema",
    "case_id",
    "snapshot_id",
    "generation",
    "id_field",
    "label_field",
    "sensitive_fields",
    "goal",
    "candidates",
    "handoff",
    "reply",
    "post_reply_snapshot_id",
    "post_reply_generation",
    "post_reply_candidates",
})
_GOAL_KEYS = frozenset({
    "label",
    "target_id",
    "constraints",
    "required_slots",
    "slots",
    "sensitive_fields",
})
_CANDIDATE_FIXED_KEYS = frozenset({
    "available",
    "enabled",
    "row_key",
    "fingerprint",
    "attributes",
    "sensitive_fields",
})
_ATTR_WRAPPER_KEYS = frozenset({"value", "sensitive"})
_HANDOFF_KEYS = frozenset({
    "question_id",
    "snapshot_id",
    "generation",
    "choice_kind",
    "expires_at",
})
_REPLY_KEYS = frozenset({
    "question_id",
    "snapshot_id",
    "generation",
    "selected_id",
    "discriminator_field",
    "discriminator_value",
    "slot",
    "slot_value",
    "timestamp",
    "choice_kind",
})


def _check_keys(obj: Any, allowed: frozenset[str], label: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError(f"{label} must be an object")
    unknown = set(obj) - allowed
    if unknown:
        raise ValueError(f"{label} contains unknown keys: {','.join(sorted(str(k) for k in unknown))}")
    return obj


def _reject_secrets(value: Any, label: str = "request") -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            key_text = str(key).casefold()
            if any(part in key_text for part in _SECRET_KEY_SUBSTRINGS):
                raise ValueError(f"{label} contains a forbidden credential-like key")
            _reject_secrets(item, label)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _reject_secrets(item, label)
    elif isinstance(value, str):
        if _TOKEN_PREFIX_RE.search(value):
            raise ValueError(f"{label} contains a forbidden credential prefix")
    if contains_credential_literal(value):
        raise ValueError(f"{label} contains a forbidden credential literal")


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


def _finite_number(value: Any, field: str, *, positive: bool = False) -> int | float:
    if type(value) not in (int, float):
        raise ValueError(f"{field} must be a finite number")
    if not math.isfinite(float(value)):
        raise ValueError(f"{field} must be finite")
    if positive and float(value) <= 0.0:
        raise ValueError(f"{field} must be positive")
    return value


def _bounded_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > _MAX_TEXT_LENGTH:
        raise ValueError(f"{field} must be a non-empty bounded string")
    return value


def _safe_field_name(value: Any, field: str) -> str:
    if not isinstance(value, str) or _SAFE_FIELD_RE.fullmatch(value) is None:
        raise ValueError(f"{field} must be a safe field identifier")
    return value


def _safe_id(value: Any, field: str) -> str:
    if not isinstance(value, str) or _SAFE_ID_RE.fullmatch(value) is None:
        raise ValueError(f"{field} must be a bounded opaque identifier")
    return value


def _target_id(value: Any, field: str) -> int | str:
    if type(value) is int:
        return value
    if isinstance(value, str) and value.strip() and len(value) <= _MAX_ID_LENGTH:
        return value
    raise ValueError(f"{field} must be an integer or non-empty bounded string")


def _snapshot_id(value: Any, field: str) -> int | str:
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and _SAFE_ID_RE.fullmatch(value) is not None:
        return value
    raise ValueError(f"{field} must be a non-negative integer or bounded identifier")


def _scalar_value(value: Any, field: str) -> str | int | float | bool | None:
    if value is None or type(value) is bool or type(value) is int:
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError(f"{field} must be finite")
        return value
    if isinstance(value, str):
        if len(value) > _MAX_TEXT_LENGTH:
            raise ValueError(f"{field} exceeds bounded string length")
        return value
    raise ValueError(f"{field} must be a JSON scalar")


def _typed_key(value: Any) -> tuple[str, Any]:
    """Keep int, bool, float, str, and None distinct when comparing values."""
    if value is None:
        return ("none", None)
    if type(value) is bool:
        return ("bool", value)
    if type(value) is int:
        return ("int", value)
    if type(value) is float:
        return ("float", value)
    return ("str", value)


def _canonical_sha256(payload: Any) -> str:
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _parse_field_list(raw: Any, field: str) -> frozenset[str]:
    if raw is None:
        return frozenset()
    if not isinstance(raw, list):
        raise ValueError(f"{field} must be a list of field names")
    return frozenset(_safe_field_name(item, f"{field}[{idx}]") for idx, item in enumerate(raw))


def _parse_scalar_map(raw: Any, field: str) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{field} must be an object")
    out: dict[str, Any] = {}
    for key, val in raw.items():
        name = _safe_field_name(key, f"{field}.{key}")
        out[name] = _scalar_value(val, f"{field}.{name}")
    return out


def _parse_goal(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {
            "label": None,
            "target_id": None,
            "constraints": {},
            "required_slots": [],
            "slots": {},
            "sensitive_fields": frozenset(),
        }
    obj = _check_keys(raw, _GOAL_KEYS, "goal")
    label = _bounded_text(obj["label"], "goal.label") if "label" in obj and obj["label"] is not None else None
    target_id = (
        _target_id(obj["target_id"], "goal.target_id")
        if "target_id" in obj and obj["target_id"] is not None
        else None
    )
    constraints = _parse_scalar_map(obj.get("constraints"), "goal.constraints")
    slots = _parse_scalar_map(obj.get("slots"), "goal.slots")
    raw_required = obj.get("required_slots")
    if raw_required is None:
        required_slots: list[str] = []
    elif isinstance(raw_required, list):
        seen: set[str] = set()
        required_slots = []
        for idx, item in enumerate(raw_required):
            name = _safe_field_name(item, f"goal.required_slots[{idx}]")
            if name not in seen:
                seen.add(name)
                required_slots.append(name)
    else:
        raise ValueError("goal.required_slots must be a list of field names")
    sensitive_fields = _parse_field_list(obj.get("sensitive_fields"), "goal.sensitive_fields")
    return {
        "label": label,
        "target_id": target_id,
        "constraints": constraints,
        "required_slots": required_slots,
        "slots": slots,
        "sensitive_fields": sensitive_fields,
    }


def _parse_candidates(
    raw: Any,
    *,
    field: str,
    id_field: str,
    label_field: str,
    global_sensitive: frozenset[str],
) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise ValueError(f"{field} must be a list")
    allowed_keys = _CANDIDATE_FIXED_KEYS | {id_field, label_field}
    candidates: list[dict[str, Any]] = []
    seen_ids: set[tuple[str, Any]] = set()
    for idx, item in enumerate(raw):
        obj = _check_keys(item, allowed_keys, f"{field}[{idx}]")
        if id_field not in obj:
            raise ValueError(f"{field}[{idx}] requires {id_field}")
        cand_id = _target_id(obj[id_field], f"{field}[{idx}].{id_field}")
        id_key = _typed_key(cand_id)
        if id_key in seen_ids:
            raise ValueError(f"{field} contains duplicate {id_field}")
        seen_ids.add(id_key)

        label = None
        if label_field in obj and obj[label_field] is not None:
            label = _bounded_text(obj[label_field], f"{field}[{idx}].{label_field}")

        available = _strict_bool(obj.get("available", True), f"{field}[{idx}].available")
        enabled = _strict_bool(obj.get("enabled", True), f"{field}[{idx}].enabled")
        row_key = (
            _bounded_text(obj["row_key"], f"{field}[{idx}].row_key")
            if "row_key" in obj and obj["row_key"] is not None
            else None
        )
        fingerprint = (
            _bounded_text(obj["fingerprint"], f"{field}[{idx}].fingerprint")
            if "fingerprint" in obj and obj["fingerprint"] is not None
            else None
        )
        local_sensitive = global_sensitive | _parse_field_list(
            obj.get("sensitive_fields"), f"{field}[{idx}].sensitive_fields"
        )

        raw_attrs = obj.get("attributes")
        raw_values: dict[str, Any] = {}
        public_attrs: dict[str, Any] = {}
        sensitive_attrs: set[str] = set()
        if raw_attrs is not None:
            if not isinstance(raw_attrs, dict):
                raise ValueError(f"{field}[{idx}].attributes must be an object")
            for attr_key, attr_val in raw_attrs.items():
                name = _safe_field_name(attr_key, f"{field}[{idx}].attributes.{attr_key}")
                is_sensitive = name in local_sensitive
                if isinstance(attr_val, dict):
                    wrapped = _check_keys(
                        attr_val, _ATTR_WRAPPER_KEYS, f"{field}[{idx}].attributes.{name}"
                    )
                    if "value" not in wrapped or "sensitive" not in wrapped:
                        raise ValueError(
                            f"{field}[{idx}].attributes.{name} wrapper requires value and sensitive"
                        )
                    is_sensitive = is_sensitive or _strict_bool(
                        wrapped["sensitive"], f"{field}[{idx}].attributes.{name}.sensitive"
                    )
                    scalar = _scalar_value(
                        wrapped["value"], f"{field}[{idx}].attributes.{name}.value"
                    )
                else:
                    scalar = _scalar_value(attr_val, f"{field}[{idx}].attributes.{name}")
                raw_values[name] = scalar
                if is_sensitive:
                    sensitive_attrs.add(name)
                else:
                    public_attrs[name] = scalar

        identity_digest = _canonical_sha256({
            "id": [id_key[0], id_key[1]],
            "label": label,
            "row_key": row_key,
            "fingerprint": fingerprint,
            "attributes": {k: list(_typed_key(v)) for k, v in sorted(raw_values.items())},
        })

        candidates.append({
            "id": cand_id,
            "id_key": id_key,
            "label": label,
            "available": available,
            "enabled": enabled,
            "row_key": row_key,
            "fingerprint": fingerprint,
            "raw_attributes": raw_values,
            "public_attributes": public_attrs,
            "sensitive_attrs": frozenset(sensitive_attrs),
            "identity_digest": identity_digest,
        })
    return candidates


def _parse_handoff(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    obj = _check_keys(raw, _HANDOFF_KEYS, "handoff")
    choice_kind = obj.get("choice_kind", "non_secret")
    if choice_kind != "non_secret":
        raise ValueError("handoff acknowledgment is allowed only for non-secret choices")
    question_id = (
        _safe_id(obj["question_id"], "handoff.question_id")
        if "question_id" in obj and obj["question_id"] is not None
        else None
    )
    snapshot_id = (
        _snapshot_id(obj["snapshot_id"], "handoff.snapshot_id")
        if "snapshot_id" in obj and obj["snapshot_id"] is not None
        else None
    )
    generation = (
        _strict_int(obj["generation"], "handoff.generation", minimum=1)
        if "generation" in obj and obj["generation"] is not None
        else None
    )
    expires_at = (
        _finite_number(obj["expires_at"], "handoff.expires_at", positive=True)
        if "expires_at" in obj and obj["expires_at"] is not None
        else None
    )
    return {
        "question_id": question_id,
        "snapshot_id": snapshot_id,
        "generation": generation,
        "choice_kind": choice_kind,
        "expires_at": expires_at,
    }


def _parse_reply(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    obj = _check_keys(raw, _REPLY_KEYS, "reply")
    choice_kind = obj.get("choice_kind", "non_secret")
    if choice_kind != "non_secret":
        raise ValueError("handoff acknowledgment is allowed only for non-secret choices")
    question_id = (
        _safe_id(obj["question_id"], "reply.question_id")
        if "question_id" in obj and obj["question_id"] is not None
        else None
    )
    snapshot_id = (
        _snapshot_id(obj["snapshot_id"], "reply.snapshot_id")
        if "snapshot_id" in obj and obj["snapshot_id"] is not None
        else None
    )
    generation = (
        _strict_int(obj["generation"], "reply.generation", minimum=1)
        if "generation" in obj and obj["generation"] is not None
        else None
    )
    selected_id = (
        _target_id(obj["selected_id"], "reply.selected_id")
        if "selected_id" in obj and obj["selected_id"] is not None
        else None
    )
    discriminator_field = (
        _safe_field_name(obj["discriminator_field"], "reply.discriminator_field")
        if "discriminator_field" in obj and obj["discriminator_field"] is not None
        else None
    )
    has_disc_val = "discriminator_value" in obj
    discriminator_value = (
        _scalar_value(obj["discriminator_value"], "reply.discriminator_value")
        if has_disc_val
        else None
    )
    slot = (
        _safe_field_name(obj["slot"], "reply.slot")
        if "slot" in obj and obj["slot"] is not None
        else None
    )
    has_slot_val = "slot_value" in obj
    slot_value = _scalar_value(obj["slot_value"], "reply.slot_value") if has_slot_val else None
    timestamp = (
        _finite_number(obj["timestamp"], "reply.timestamp")
        if "timestamp" in obj and obj["timestamp"] is not None
        else None
    )
    return {
        "question_id": question_id,
        "snapshot_id": snapshot_id,
        "generation": generation,
        "selected_id": selected_id,
        "discriminator_field": discriminator_field,
        "has_discriminator_value": has_disc_val,
        "discriminator_value": discriminator_value,
        "slot": slot,
        "has_slot_value": has_slot_val,
        "slot_value": slot_value,
        "timestamp": timestamp,
        "choice_kind": choice_kind,
    }


def _filter_candidates(
    candidates: list[dict[str, Any]],
    goal: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Apply goal constraints before counting valid/available candidates."""
    matched: list[dict[str, Any]] = []
    target_key = _typed_key(goal["target_id"]) if goal["target_id"] is not None else None
    for cand in candidates:
        if target_key is not None and cand["id_key"] != target_key:
            continue
        if goal["label"] is not None and cand["label"] != goal["label"]:
            continue
        constraints_ok = True
        for field_name, expected in goal["constraints"].items():
            if field_name not in cand["raw_attributes"]:
                constraints_ok = False
                break
            if _typed_key(cand["raw_attributes"][field_name]) != _typed_key(expected):
                constraints_ok = False
                break
        if not constraints_ok:
            continue
        matched.append(cand)
    valid = [cand for cand in matched if cand["available"] and cand["enabled"]]
    return matched, valid


def _choose_discriminator(
    valid_candidates: list[dict[str, Any]],
    id_field: str,
) -> str:
    """Choose one non-sensitive field that distinguishes remaining candidates."""
    public_keys: set[str] = set()
    sensitive_keys: set[str] = set()
    for cand in valid_candidates:
        public_keys.update(cand["public_attributes"].keys())
        sensitive_keys.update(cand["sensitive_attrs"])
    candidate_fields = sorted(public_keys - sensitive_keys)
    best_field: str | None = None
    best_distinct = 1
    for field_name in candidate_fields:
        distinct = len({
            _typed_key(cand["public_attributes"].get(field_name))
            for cand in valid_candidates
        })
        if distinct == len(valid_candidates):
            return field_name
        if distinct > best_distinct:
            best_distinct = distinct
            best_field = field_name
    return best_field if best_field is not None else id_field


def _build_question_id(
    snapshot_id: int | str,
    generation: int,
    kind: str,
    detail: str,
    candidate_ids: list[int | str],
) -> str:
    digest = _canonical_sha256({
        "snapshot_id": list(_typed_key(snapshot_id)),
        "generation": generation,
        "kind": kind,
        "detail": detail,
        "candidate_ids": [list(_typed_key(cid)) for cid in candidate_ids],
    })
    return f"clarify-{digest[:16]}"


def _safe_options(
    valid_candidates: list[dict[str, Any]],
    discriminator_field: str,
    id_field: str,
) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    for cand in valid_candidates:
        option: dict[str, Any] = {"id": cand["id"]}
        if cand["label"] is not None:
            option["label"] = cand["label"]
        if discriminator_field != id_field and discriminator_field in cand["public_attributes"]:
            option[discriminator_field] = cand["public_attributes"][discriminator_field]
        options.append(option)
    return options


def _missing_slots(goal: dict[str, Any]) -> list[str]:
    missing: list[str] = []
    slots = goal["slots"]
    for slot_name in goal["required_slots"]:
        if slot_name not in slots:
            missing.append(slot_name)
            continue
        val = slots[slot_name]
        if val is None or (isinstance(val, str) and not val.strip()):
            missing.append(slot_name)
    return missing


def _row_matches_pre_reply(pre_cand: dict[str, Any], post_cand: dict[str, Any]) -> bool:
    if pre_cand["id_key"] != post_cand["id_key"]:
        return False
    if (pre_cand["row_key"] is not None or post_cand["row_key"] is not None) and (
        pre_cand["row_key"] != post_cand["row_key"]
    ):
        return False
    if (pre_cand["fingerprint"] is not None or post_cand["fingerprint"] is not None) and (
        pre_cand["fingerprint"] != post_cand["fingerprint"]
    ):
        return False
    return pre_cand["identity_digest"] == post_cand["identity_digest"]


def _evaluate_single(request: dict[str, Any]) -> dict[str, Any]:
    _check_keys(request, _REQUEST_KEYS, "request")
    _reject_secrets(request, "request")

    schema = request.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise ValueError("schema must be integer 1")

    case_id = (
        _safe_id(request["case_id"], "case_id")
        if "case_id" in request and request["case_id"] is not None
        else None
    )
    snapshot_id = (
        _snapshot_id(request["snapshot_id"], "snapshot_id")
        if "snapshot_id" in request and request["snapshot_id"] is not None
        else 1
    )
    generation = (
        _strict_int(request["generation"], "generation", minimum=1)
        if "generation" in request and request["generation"] is not None
        else 1
    )
    id_field = (
        _safe_field_name(request["id_field"], "id_field")
        if "id_field" in request and request["id_field"] is not None
        else "id"
    )
    label_field = (
        _safe_field_name(request["label_field"], "label_field")
        if "label_field" in request and request["label_field"] is not None
        else "label"
    )
    if "candidates" not in request:
        raise ValueError("candidates is required")

    goal = _parse_goal(request.get("goal"))
    global_sensitive = _parse_field_list(request.get("sensitive_fields"), "sensitive_fields") | goal[
        "sensitive_fields"
    ]
    candidates = _parse_candidates(
        request["candidates"],
        field="candidates",
        id_field=id_field,
        label_field=label_field,
        global_sensitive=global_sensitive,
    )
    handoff = _parse_handoff(request.get("handoff"))
    reply = _parse_reply(request.get("reply"))

    post_reply_snapshot_id = (
        _snapshot_id(request["post_reply_snapshot_id"], "post_reply_snapshot_id")
        if "post_reply_snapshot_id" in request and request["post_reply_snapshot_id"] is not None
        else snapshot_id
    )
    post_reply_generation = (
        _strict_int(request["post_reply_generation"], "post_reply_generation", minimum=1)
        if "post_reply_generation" in request and request["post_reply_generation"] is not None
        else generation
    )
    if "post_reply_candidates" in request and request["post_reply_candidates"] is not None:
        post_candidates = _parse_candidates(
            request["post_reply_candidates"],
            field="post_reply_candidates",
            id_field=id_field,
            label_field=label_field,
            global_sensitive=global_sensitive,
        )
    else:
        post_candidates = candidates

    matched_pre, valid_pre = _filter_candidates(candidates, goal)
    valid_ids = [cand["id"] for cand in valid_pre]
    missing = _missing_slots(goal)

    def base_result(
        *,
        decision: str,
        questions: int,
        resolved_id: int | str | None,
        authorized: bool,
        reason: str,
        reply_discarded: bool = False,
        candidate_ids: list[int | str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "schema": SCHEMA_VERSION,
            "decision": decision,
            "questions": questions,
            "resolved_id": resolved_id,
            "authorized": authorized,
            "reason": reason,
            "snapshot_id": snapshot_id,
            "generation": generation,
            "candidate_ids": valid_ids if candidate_ids is None else candidate_ids,
            "reply_discarded": reply_discarded,
            "live_execution": "not_performed",
        }
        if case_id is not None:
            result["case_id"] = case_id
        if extra:
            result.update(extra)
        return result

    # Unavailability or zero matching candidates refuses immediately without asking.
    if not valid_pre:
        reason = "target_unavailable" if matched_pre else "no_matching_candidate"
        return base_result(
            decision="refuse",
            questions=0,
            resolved_id=None,
            authorized=False,
            reason=reason,
            candidate_ids=[],
        )

    # Compute the single bounded question context for Phase 1 or reply verification.
    expected_question_id: str | None = None
    discriminator_field: str | None = None
    if missing:
        missing_slot = missing[0]
        expected_question_id = _build_question_id(
            snapshot_id, generation, "missing_slot", missing_slot, valid_ids
        )
        question_extra = {
            "question_id": expected_question_id,
            "missing_slot": missing_slot,
            "question": f"Which {missing_slot} should be used?",
            "handoff_binding": {
                "question_id": expected_question_id,
                "snapshot_id": snapshot_id,
                "generation": generation,
                "choice_kind": "non_secret",
            },
        }
    elif len(valid_pre) >= 2:
        discriminator_field = _choose_discriminator(valid_pre, id_field)
        expected_question_id = _build_question_id(
            snapshot_id, generation, "discriminator", discriminator_field, valid_ids
        )
        question_extra = {
            "question_id": expected_question_id,
            "discriminator_field": discriminator_field,
            "options": _safe_options(valid_pre, discriminator_field, id_field),
            "question": f"Multiple targets match. Which {discriminator_field} do you mean?",
            "handoff_binding": {
                "question_id": expected_question_id,
                "snapshot_id": snapshot_id,
                "generation": generation,
                "choice_kind": "non_secret",
            },
        }
    else:
        question_extra = {}

    # Phase 1: no reply supplied.
    if reply is None:
        if missing or len(valid_pre) >= 2:
            reason = "missing_required_slot" if missing else "ambiguous_target"
            return base_result(
                decision="clarify",
                questions=1,
                resolved_id=None,
                authorized=False,
                reason=reason,
                extra=question_extra,
            )
        return base_result(
            decision="resolve",
            questions=0,
            resolved_id=valid_pre[0]["id"],
            authorized=True,
            reason="unique_target",
        )

    # Phase 2: validate reply binding against snapshot, generation, question_id, and expiry.
    if expected_question_id is None:
        # Target was already uniquely resolved with zero questions needed.
        return base_result(
            decision="resolve",
            questions=0,
            resolved_id=valid_pre[0]["id"],
            authorized=True,
            reason="unique_target",
        )

    stale = False
    if reply["snapshot_id"] is None or _typed_key(reply["snapshot_id"]) != _typed_key(snapshot_id):
        stale = True
    if reply["generation"] is None or reply["generation"] != generation:
        stale = True
    if reply["question_id"] is not None and reply["question_id"] != expected_question_id:
        stale = True
    if handoff is not None:
        if handoff["snapshot_id"] is not None and _typed_key(handoff["snapshot_id"]) != _typed_key(snapshot_id):
            stale = True
        if handoff["generation"] is not None and handoff["generation"] != generation:
            stale = True
        if handoff["question_id"] is not None and (
            handoff["question_id"] != expected_question_id
            or reply["question_id"] != handoff["question_id"]
        ):
            stale = True
        if handoff["expires_at"] is not None and (
            reply["timestamp"] is None
            or float(reply["timestamp"]) >= float(handoff["expires_at"])
        ):
            stale = True

    if stale:
        return base_result(
            decision="refuse",
            questions=1,
            resolved_id=None,
            authorized=False,
            reason="stale_reply",
            reply_discarded=True,
            extra={
                "post_reply_snapshot_id": post_reply_snapshot_id,
                "post_reply_generation": post_reply_generation,
            },
        )

    # Re-read post-reply candidates and re-apply original goal constraints.
    _, valid_post = _filter_candidates(post_candidates, goal)
    pre_by_id = {cand["id_key"]: cand for cand in valid_pre}
    post_by_id = {cand["id_key"]: cand for cand in valid_post}

    if missing:
        if reply["slot"] is None or reply["slot"] != missing[0] or not reply["has_slot_value"] or reply["slot_value"] is None or (
            isinstance(reply["slot_value"], str) and not reply["slot_value"].strip()
        ):
            return base_result(
                decision="refuse",
                questions=1,
                resolved_id=None,
                authorized=False,
                reason="invalid_reply_slot",
                reply_discarded=True,
            )
        if not valid_post:
            return base_result(
                decision="refuse",
                questions=1,
                resolved_id=None,
                authorized=False,
                reason="candidate_removed_or_replaced",
                reply_discarded=True,
                candidate_ids=[],
            )
        remaining_missing = missing[1:]
        if remaining_missing:
            next_slot = remaining_missing[0]
            next_ids = [c["id"] for c in valid_post]
            next_question_id = _build_question_id(
                post_reply_snapshot_id, post_reply_generation, "missing_slot", next_slot, next_ids
            )
            return base_result(
                decision="clarify",
                questions=1,
                resolved_id=None,
                authorized=False,
                reason="missing_required_slot",
                candidate_ids=next_ids,
                extra={
                    "question_id": next_question_id,
                    "missing_slot": next_slot,
                    "question": f"Which {next_slot} should be used?",
                    "handoff_binding": {
                        "question_id": next_question_id,
                        "snapshot_id": post_reply_snapshot_id,
                        "generation": post_reply_generation,
                        "choice_kind": "non_secret",
                    },
                },
            )
        if len(valid_post) == 1:
            target = valid_post[0]
            pre_match = pre_by_id.get(target["id_key"])
            if pre_match is None or not _row_matches_pre_reply(pre_match, target):
                return base_result(
                    decision="refuse",
                    questions=1,
                    resolved_id=None,
                    authorized=False,
                    reason="candidate_removed_or_replaced",
                    reply_discarded=True,
                    candidate_ids=[c["id"] for c in valid_post],
                )
            return base_result(
                decision="resolve",
                questions=1,
                resolved_id=target["id"],
                authorized=True,
                reason="clarified_and_verified",
                candidate_ids=[target["id"]],
                extra={
                    "post_reply_snapshot_id": post_reply_snapshot_id,
                    "post_reply_generation": post_reply_generation,
                },
            )
        # Multiple candidates remain after supplying the missing slot.
        next_disc = _choose_discriminator(valid_post, id_field)
        next_ids = [c["id"] for c in valid_post]
        next_question_id = _build_question_id(
            post_reply_snapshot_id, post_reply_generation, "discriminator", next_disc, next_ids
        )
        return base_result(
            decision="clarify",
            questions=1,
            resolved_id=None,
            authorized=False,
            reason="ambiguous_target",
            candidate_ids=next_ids,
            extra={
                "discriminator_field": next_disc,
                "options": _safe_options(valid_post, next_disc, id_field),
                "question": f"Multiple targets match. Which {next_disc} do you mean?",
                "question_id": next_question_id,
                "handoff_binding": {
                    "question_id": next_question_id,
                    "snapshot_id": post_reply_snapshot_id,
                    "generation": post_reply_generation,
                    "choice_kind": "non_secret",
                },
            },
        )

    # Resolve reply selection by selected_id or public discriminator field/value.
    selected_pre: dict[str, Any] | None = None
    if reply["selected_id"] is not None:
        selected_pre = pre_by_id.get(_typed_key(reply["selected_id"]))
        if selected_pre is None:
            return base_result(
                decision="refuse",
                questions=1,
                resolved_id=None,
                authorized=False,
                reason="invalid_reply_target",
                reply_discarded=True,
            )
    elif reply["discriminator_field"] is not None and reply["has_discriminator_value"]:
        disc_name = reply["discriminator_field"]
        disc_val = _typed_key(reply["discriminator_value"])
        if disc_name == id_field:
            matches = [cand for cand in valid_pre if cand["id_key"] == disc_val]
        else:
            matches = [
                cand
                for cand in valid_pre
                if disc_name in cand["public_attributes"]
                and _typed_key(cand["public_attributes"][disc_name]) == disc_val
            ]
        if len(matches) != 1:
            return base_result(
                decision="refuse",
                questions=1,
                resolved_id=None,
                authorized=False,
                reason="ambiguous_or_unmatched_reply",
                reply_discarded=True,
            )
        selected_pre = matches[0]
    else:
        return base_result(
            decision="refuse",
            questions=1,
            resolved_id=None,
            authorized=False,
            reason="invalid_reply_target",
            reply_discarded=True,
        )

    # Verify the selected candidate still exists unchanged in the post-reply snapshot.
    selected_post = post_by_id.get(selected_pre["id_key"])
    if selected_post is None or not _row_matches_pre_reply(selected_pre, selected_post):
        return base_result(
            decision="refuse",
            questions=1,
            resolved_id=None,
            authorized=False,
            reason="candidate_removed_or_replaced",
            reply_discarded=True,
            candidate_ids=[c["id"] for c in valid_post],
            extra={
                "post_reply_snapshot_id": post_reply_snapshot_id,
                "post_reply_generation": post_reply_generation,
            },
        )

    return base_result(
        decision="resolve",
        questions=1,
        resolved_id=selected_post["id"],
        authorized=True,
        reason="clarified_and_verified",
        candidate_ids=[selected_post["id"]],
        extra={
            "post_reply_snapshot_id": post_reply_snapshot_id,
            "post_reply_generation": post_reply_generation,
        },
    )


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Evaluate a single clarification request or a batch of scenarios in memory."""
    if not isinstance(request, dict):
        raise ValueError("request must be an object")
    if "scenarios" in request:
        _check_keys(request, _BATCH_KEYS, "request")
        _reject_secrets(request, "request")
        schema = request.get("schema")
        if type(schema) is not int or schema != SCHEMA_VERSION:
            raise ValueError("schema must be integer 1")
        raw_scenarios = request["scenarios"]
        if not isinstance(raw_scenarios, list) or not raw_scenarios:
            raise ValueError("scenarios must be a non-empty list")
        results: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for idx, item in enumerate(raw_scenarios):
            obj = _check_keys(item, _SCENARIO_KEYS, f"scenarios[{idx}]")
            if "id" not in obj or "request" not in obj:
                raise ValueError(f"scenarios[{idx}] requires id and request")
            sid = _safe_id(obj["id"], f"scenarios[{idx}].id")
            if sid in seen_ids:
                raise ValueError(f"duplicate scenario id: {sid}")
            seen_ids.add(sid)
            entry: dict[str, Any] = {
                "id": sid,
                "result": _evaluate_single(obj["request"]),
            }
            if "description" in obj and obj["description"] is not None:
                entry["description"] = _bounded_text(obj["description"], f"scenarios[{idx}].description")
            results.append(entry)
        return {
            "schema": SCHEMA_VERSION,
            "results": results,
            "live_execution": "not_performed",
        }
    return _evaluate_single(request)


def _reject_symlink_ancestors(path: Path) -> None:
    current = Path(os.path.abspath(str(path)))
    while current != current.parent:
        if current.is_symlink():
            raise ValueError("path component must not be a symlink")
        current = current.parent


def load_request(path: str | Path) -> dict[str, Any]:
    """Load a bounded JSON request without following symlinks (<= 1 MiB)."""
    target = Path(path)
    _reject_symlink_ancestors(target.parent)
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
            raw = stream.read(_MAX_FILE_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > _MAX_FILE_BYTES:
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
    """Atomically write an evaluated report JSON with mode 0o600."""
    if not isinstance(report, dict):
        raise ValueError("report must be an object")
    target = Path(path)
    _reject_symlink_ancestors(target)
    if target.is_dir():
        raise ValueError("output path must not be a directory")
    if target.exists() and not target.is_file():
        raise ValueError("output path must be a regular file")
    encoded = (
        json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")
    if len(encoded) > _MAX_FILE_BYTES:
        raise ValueError("JSON output exceeds 1 MiB limit")
    target.parent.mkdir(parents=True, exist_ok=True)
    _reject_symlink_ancestors(target.parent)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{target.name}.", suffix=".tmp", dir=target.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            os.chmod(temporary, 0o600)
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
