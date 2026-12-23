"""Pure in-memory preview and fail-closed redaction for issue export artifacts."""

from __future__ import annotations

import hashlib
import html
import json
import re
from typing import Any, Callable
from urllib.parse import urlsplit

from .contracts import identifier
from .flight_recorder import SECRET_KEYS, redact
from .replay import contains_credential_literal


SCHEMA_VERSION = 1
AUDIENCE_RANK: dict[str, int] = {
    "private_local": 0,
    "team_internal": 1,
    "public_issue": 2,
}
FRAME_POLICIES = {"omit", "reviewed_redacted"}
RECOGNIZED_TYPES = {"report", "trace", "url", "frame", "metadata", "log"}
MIN_EXPIRY_HOURS = 1
MAX_EXPIRY_HOURS = 8760

_TOP_LEVEL_KEYS = {"schema", "audience", "expiry_hours", "policy", "artifacts"}
_POLICY_KEYS = {"public_fields", "private_fields", "frame_policy"}
_ARTIFACT_REQUIRED_KEYS = {"id", "type", "filename", "content"}
_ARTIFACT_KEYS = _ARTIFACT_REQUIRED_KEYS | {"audience", "expiry_hours", "bytes", "reviewed"}

_SECRET_KEY_SUBSTRINGS = (
    "authorization",
    "cookie",
    "password",
    "passwd",
    "token",
    "secret",
    "api_key",
    "api-key",
    "apikey",
)
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
_URL_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://[^\s\"'<>)\]]+)")
_LOCAL_PATH_RE = re.compile(
    r"(?:[A-Za-z]:\\[^\s\"'<>|,;)]+|/(?:Users|home|private|tmp)/[^\s\"'<>|,;)]+)"
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _strict_int(value: Any, name: str, *, minimum: int, maximum: int | None = None) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an integer")
    if value < minimum or (maximum is not None and value > maximum):
        if maximum is None:
            raise ValueError(f"{name} must be >= {minimum}")
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _safe_field_name(value: Any, name: str) -> str:
    safe = identifier(value)
    if contains_credential_literal(safe):
        raise ValueError(f"{name} must not contain a credential literal")
    return safe


def _validate_field_list(value: Any, name: str, *, allow_empty: bool) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list of field names")
    if not allow_empty and not value:
        raise ValueError(f"{name} must be a non-empty list")
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        safe = _safe_field_name(item, name)
        if safe in seen:
            raise ValueError(f"{name} must contain unique field names")
        seen.add(safe)
        result.append(safe)
    return result


def _validate_request(request: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(request, dict):
        raise ValueError("request must be a dict")
    unknown = set(request) - _TOP_LEVEL_KEYS
    if unknown:
        raise ValueError(f"unknown top-level keys: {','.join(sorted(map(str, unknown)))}")
    missing = _TOP_LEVEL_KEYS - set(request)
    if missing:
        raise ValueError(f"missing top-level keys: {','.join(sorted(missing))}")

    schema = _strict_int(request["schema"], "schema", minimum=SCHEMA_VERSION, maximum=SCHEMA_VERSION)
    audience = request["audience"]
    if not isinstance(audience, str) or audience not in AUDIENCE_RANK:
        raise ValueError("audience must be one of public_issue, team_internal, private_local")
    expiry_hours = _strict_int(
        request["expiry_hours"], "expiry_hours", minimum=MIN_EXPIRY_HOURS, maximum=MAX_EXPIRY_HOURS
    )

    policy = request["policy"]
    if not isinstance(policy, dict):
        raise ValueError("policy must be a dict")
    unknown_policy = set(policy) - _POLICY_KEYS
    if unknown_policy:
        raise ValueError(f"unknown policy keys: {','.join(sorted(map(str, unknown_policy)))}")
    if "public_fields" not in policy:
        raise ValueError("policy.public_fields is required")
    public_fields = _validate_field_list(policy["public_fields"], "policy.public_fields", allow_empty=False)
    private_fields = _validate_field_list(
        policy.get("private_fields", []), "policy.private_fields", allow_empty=True
    )
    frame_policy = policy.get("frame_policy", "omit")
    if not isinstance(frame_policy, str) or frame_policy not in FRAME_POLICIES:
        raise ValueError("policy.frame_policy must be omit or reviewed_redacted")

    raw_artifacts = request["artifacts"]
    if not isinstance(raw_artifacts, list):
        raise ValueError("artifacts must be a list")

    artifacts: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for raw in raw_artifacts:
        if not isinstance(raw, dict):
            raise ValueError("each artifact must be a dict")
        unknown_art = set(raw) - _ARTIFACT_KEYS
        if unknown_art:
            raise ValueError(f"unknown artifact keys: {','.join(sorted(map(str, unknown_art)))}")
        missing_art = _ARTIFACT_REQUIRED_KEYS - set(raw)
        if missing_art:
            raise ValueError(f"missing artifact keys: {','.join(sorted(missing_art))}")

        art_id = _safe_field_name(raw["id"], "artifact.id")
        if art_id in seen_ids:
            raise ValueError(f"duplicate artifact id: {art_id}")
        seen_ids.add(art_id)

        art_type = raw["type"]
        if not isinstance(art_type, str) or not art_type.strip():
            raise ValueError("artifact.type must be a non-empty string")

        filename = raw["filename"]
        if not isinstance(filename, str) or not filename.strip():
            raise ValueError("artifact.filename must be a non-empty string")

        art_audience = raw.get("audience", audience)
        if not isinstance(art_audience, str) or art_audience not in AUDIENCE_RANK:
            raise ValueError("artifact.audience must be one of public_issue, team_internal, private_local")

        art_expiry = raw.get("expiry_hours", expiry_hours)
        art_expiry = _strict_int(
            art_expiry, "artifact.expiry_hours", minimum=MIN_EXPIRY_HOURS, maximum=MAX_EXPIRY_HOURS
        )

        content = raw["content"]
        if "bytes" in raw:
            art_bytes = _strict_int(raw["bytes"], "artifact.bytes", minimum=0)
        else:
            art_bytes = _content_byte_size(content)

        reviewed = raw.get("reviewed", False)
        if type(reviewed) is not bool:
            raise ValueError("artifact.reviewed must be a boolean")

        artifacts.append(
            {
                "id": art_id,
                "type": art_type,
                "filename": filename,
                "content": content,
                "audience": art_audience,
                "expiry_hours": art_expiry,
                "bytes": art_bytes,
                "reviewed": reviewed,
            }
        )

    return {
        "schema": schema,
        "audience": audience,
        "expiry_hours": expiry_hours,
        "public_fields": set(public_fields),
        "private_fields_lower": {field.casefold() for field in private_fields},
        "frame_policy": frame_policy,
        "artifacts": artifacts,
    }


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _content_byte_size(content: Any) -> int:
    if isinstance(content, (bytes, bytearray)):
        return len(content)
    if isinstance(content, str):
        return len(content.encode("utf-8"))
    return len(_canonical_json_bytes(content))


def _is_secret_key(key: str) -> bool:
    lowered = key.casefold()
    return lowered in SECRET_KEYS or any(part in lowered for part in _SECRET_KEY_SUBSTRINGS)


def _strip_url_match(match: re.Match[str]) -> str:
    raw = match.group(1)
    parts = urlsplit(raw)
    if not parts.scheme or not parts.netloc:
        return raw.split("?", 1)[0].split("#", 1)[0]
    hostname = parts.hostname or ""
    try:
        port = f":{parts.port}" if parts.port is not None else ""
    except ValueError:
        port = ""
    return f"{parts.scheme}://{hostname}{port}{parts.path}"


def _scrub_string(value: str) -> str:
    cleaned = _URL_RE.sub(_strip_url_match, value)
    cleaned = _LOCAL_PATH_RE.sub("<local_path>", cleaned)
    cleaned = _EMAIL_RE.sub("<redacted_account>", cleaned)
    cleaned = redact(cleaned)
    return cleaned


def _record_withheld_key(key: str, withheld_fields: set[str]) -> None:
    try:
        safe = _safe_field_name(key, "withheld_field")
    except ValueError:
        return
    withheld_fields.add(safe)


def _sanitize_value(
    value: Any,
    *,
    allowlist_dicts: bool,
    public_fields: set[str],
    private_fields_lower: set[str],
    withheld_fields: set[str],
) -> Any:
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            if allowlist_dicts:
                if (
                    key not in public_fields
                    or key.casefold() in private_fields_lower
                    or _is_secret_key(key)
                ):
                    _record_withheld_key(key, withheld_fields)
                    continue
            elif _is_secret_key(key) or key.casefold() in private_fields_lower:
                _record_withheld_key(key, withheld_fields)
                continue
            result[key] = _sanitize_value(
                item,
                allowlist_dicts=allowlist_dicts,
                public_fields=public_fields,
                private_fields_lower=private_fields_lower,
                withheld_fields=withheld_fields,
            )
        return result
    if isinstance(value, list):
        return [
            _sanitize_value(
                item,
                allowlist_dicts=allowlist_dicts,
                public_fields=public_fields,
                private_fields_lower=private_fields_lower,
                withheld_fields=withheld_fields,
            )
            for item in value
        ]
    if isinstance(value, str):
        return _scrub_string(value)
    if isinstance(value, (bytes, bytearray)):
        return _scrub_string(value.decode("utf-8", errors="replace"))
    return value


def _is_safe_filename(name: str, *, private_fields_lower: set[str]) -> bool:
    if not _SAFE_FILENAME_RE.fullmatch(name):
        return False
    if ".." in name or "/" in name or "\\" in name or "?" in name or "#" in name:
        return False
    if contains_credential_literal(name):
        return False
    lowered = name.casefold()
    if any(part in lowered for part in _SECRET_KEY_SUBSTRINGS):
        return False
    if any(field and field in lowered for field in private_fields_lower):
        return False
    return True


def _fallback_filename(
    artifact_id: str,
    ext: str,
    *,
    private_fields_lower: set[str],
    suffix: str = "",
) -> str:
    max_stem = 64 - len(ext) - len(suffix)
    sanitized = re.sub(r"[^A-Za-z0-9_-]", "-", artifact_id).strip("-")
    stem = sanitized[: max(0, max_stem)].strip("-")
    candidate = f"{stem}{suffix}{ext}"
    if stem and _is_safe_filename(candidate, private_fields_lower=private_fields_lower):
        return candidate
    digest = hashlib.sha256(artifact_id.encode("utf-8")).hexdigest()[:12]
    opaque = f"artifact-{digest}"
    opaque_candidate = f"{opaque}{suffix}{ext}"
    if _is_safe_filename(opaque_candidate, private_fields_lower=private_fields_lower):
        return opaque_candidate
    return f"item-{digest}{suffix}{ext}"


def _sanitize_filename(
    artifact_id: str,
    original: str,
    sanitized_content: Any,
    *,
    private_fields_lower: set[str],
) -> tuple[str, bool]:
    if _is_safe_filename(original, private_fields_lower=private_fields_lower):
        return original, False
    ext = ".txt" if isinstance(sanitized_content, str) else ".json"
    return (
        _fallback_filename(
            artifact_id,
            ext,
            private_fields_lower=private_fields_lower,
        ),
        True,
    )


def _safe_text(value: Any) -> str:
    return html.escape(_CONTROL_CHARS_RE.sub("", str(value)), quote=True)


def _render_preview_text(
    *,
    audience: str,
    expiry_hours: int,
    export_sha256: str,
    exported: list[dict[str, Any]],
    withheld: list[dict[str, Any]],
    withheld_fields: list[str],
) -> str:
    lines = [
        f"Export preview (audience={_safe_text(audience)}, expiry_hours={expiry_hours})",
        f"Digest: {_safe_text(export_sha256)}",
        f"Exported ({len(exported)}):",
    ]
    for item in exported:
        lines.append(
            f"- {_safe_text(item['id'])} [{_safe_text(item['type'])}] "
            f"file={_safe_text(item['filename'])} bytes={item['bytes']} "
            f"sha256={_safe_text(item['sha256'])}"
        )
    lines.append(f"Withheld ({len(withheld)}):")
    for item in withheld:
        lines.append(
            f"- {_safe_text(item['id'])} [{_safe_text(item['type'])}] "
            f"bytes={item['bytes']} audience={_safe_text(item['audience'])} "
            f"expiry_hours={item['expiry_hours']} reason={_safe_text(item['reason'])}"
        )
    lines.append(
        "Withheld fields: "
        + (", ".join(_safe_text(field) for field in withheld_fields) if withheld_fields else "none")
    )
    return "\n".join(lines)


def _withheld_entry(artifact: dict[str, Any], reason: str) -> dict[str, Any]:
    raw_type = artifact["type"]
    try:
        safe_type = _safe_field_name(raw_type, "artifact.type")
    except ValueError:
        safe_type = "unrecognized"
    return {
        "id": artifact["id"],
        "type": safe_type,
        "bytes": artifact["bytes"],
        "audience": artifact["audience"],
        "expiry_hours": artifact["expiry_hours"],
        "reason": reason,
    }


def evaluate(
    request: dict[str, Any],
    *,
    sanitizer: Callable[[Any], Any] | None = None,
) -> dict[str, Any]:
    """Evaluate artifact visibility, redaction, and withholding in memory."""

    parsed = _validate_request(request)
    audience = parsed["audience"]
    expiry_hours = parsed["expiry_hours"]
    public_fields = parsed["public_fields"]
    private_fields_lower = parsed["private_fields_lower"]
    frame_policy = parsed["frame_policy"]

    exported: list[dict[str, Any]] = []
    withheld: list[dict[str, Any]] = []
    withheld_fields: set[str] = set()
    used_filenames: set[str] = set()

    for artifact in sorted(parsed["artifacts"], key=lambda item: item["id"]):
        art_type = artifact["type"]
        if art_type not in RECOGNIZED_TYPES:
            withheld.append(_withheld_entry(artifact, "unrecognized_attachment_type"))
            continue
        if AUDIENCE_RANK[audience] > AUDIENCE_RANK[artifact["audience"]]:
            withheld.append(_withheld_entry(artifact, "audience_restricted"))
            continue
        if art_type == "log":
            withheld.append(_withheld_entry(artifact, "free_form_log_withheld"))
            continue
        if art_type == "frame" and not (frame_policy == "reviewed_redacted" and artifact["reviewed"] is True):
            withheld.append(_withheld_entry(artifact, "raw_frame_withheld"))
            continue

        candidate_fields: set[str] = set()
        try:
            working = sanitizer(artifact["content"]) if sanitizer is not None else artifact["content"]
            sanitized_content = _sanitize_value(
                working,
                allowlist_dicts=True,
                public_fields=public_fields,
                private_fields_lower=private_fields_lower,
                withheld_fields=candidate_fields,
            )
            exported_bytes_raw = (
                sanitized_content.encode("utf-8")
                if isinstance(sanitized_content, str)
                else _canonical_json_bytes(sanitized_content)
            )
            safe_filename, filename_sanitized = _sanitize_filename(
                artifact["id"],
                artifact["filename"],
                sanitized_content,
                private_fields_lower=private_fields_lower,
            )
        except Exception:
            withheld.append(_withheld_entry(artifact, "redaction_error"))
            continue

        if safe_filename in used_filenames:
            ext = ".txt" if isinstance(sanitized_content, str) else ".json"
            candidate = _fallback_filename(
                artifact["id"],
                ext,
                private_fields_lower=private_fields_lower,
            )
            if candidate in used_filenames:
                n = 2
                while True:
                    candidate = _fallback_filename(
                        artifact["id"],
                        ext,
                        private_fields_lower=private_fields_lower,
                        suffix=f"-{n}",
                    )
                    if candidate not in used_filenames:
                        break
                    n += 1
            safe_filename = candidate
            filename_sanitized = True
        used_filenames.add(safe_filename)

        withheld_fields.update(candidate_fields)
        exported.append(
            {
                "id": artifact["id"],
                "type": art_type,
                "filename": safe_filename,
                "filename_sanitized": filename_sanitized,
                "audience": artifact["audience"],
                "expiry_hours": artifact["expiry_hours"],
                "bytes": len(exported_bytes_raw),
                "sha256": hashlib.sha256(exported_bytes_raw).hexdigest(),
                "content": sanitized_content,
            }
        )

    sorted_withheld_fields = sorted(withheld_fields)
    seen_filenames: set[str] = set()
    unsafe_names: list[str] = []
    for item in exported:
        fname = item["filename"]
        if (
            not _is_safe_filename(fname, private_fields_lower=private_fields_lower)
            or fname in seen_filenames
        ):
            unsafe_names.append(fname)
        seen_filenames.add(fname)

    export_payload = {
        "schema": SCHEMA_VERSION,
        "audience": audience,
        "expiry_hours": expiry_hours,
        "exported": exported,
        "withheld": withheld,
        "withheld_fields": sorted_withheld_fields,
    }
    export_bytes = _canonical_json_bytes(export_payload)
    export_sha256 = hashlib.sha256(export_bytes).hexdigest()
    preview_sha256 = export_sha256
    preview_text = _render_preview_text(
        audience=audience,
        expiry_hours=expiry_hours,
        export_sha256=export_sha256,
        exported=exported,
        withheld=withheld,
        withheld_fields=sorted_withheld_fields,
    )

    outcome = "passed" if not unsafe_names and preview_sha256 == export_sha256 else "failed"
    return {
        "schema": SCHEMA_VERSION,
        "audience": audience,
        "expiry_hours": expiry_hours,
        "exported_count": len(exported),
        "withheld_count": len(withheld),
        "exported": exported,
        "withheld": withheld,
        "withheld_fields": sorted_withheld_fields,
        "unsafe_names": unsafe_names,
        "preview_sha256": preview_sha256,
        "export_sha256": export_sha256,
        "preview_text": preview_text,
        "outcome": outcome,
        "live_execution": "not_performed",
    }
