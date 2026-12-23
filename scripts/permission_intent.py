"""Verify OS permission prompt intent against an explicit per-task allowlist."""

from __future__ import annotations

from typing import Any, Protocol

from .experience.contracts import identifier
from .experience.replay import contains_credential_literal

DEFAULT_TRUSTED_SYSTEM_WINDOWS = frozenset({
    "com.android.permissioncontroller",
    "com.google.android.permissioncontroller",
    "com.apple.springboard",
})
GRANT_PRIORITY = (
    "one_time",
    "while_in_use",
    "selected_only",
    "foreground_only",
    "always",
)
_SESSION_SCOPES = frozenset({"read_only", "attended", "fixture"})
_REQUEST_KEYS = frozenset({
    "schema",
    "task",
    "phase",
    "app",
    "profile_id",
    "session_scope",
    "preauthorized",
    "allowed_permissions",
    "trusted_system_windows",
    "simulated_service",
})
_ALLOW_ENTRY_KEYS = frozenset({"task", "phase", "permission"})


class PermissionIntentAdapter(Protocol):
    offline_only: bool

    def open_profile(self, app: str, profile_id: str) -> dict[str, Any]: ...
    def observe_prompt(self, session: dict[str, Any]) -> dict[str, Any] | None: ...
    def act_on_prompt(self, session: dict[str, Any], grant_mode: str) -> dict[str, Any]: ...
    def restore_permissions(self, session: dict[str, Any], original_permissions: list[str]) -> bool: ...
    def close_profile(self, session: dict[str, Any]) -> bool: ...


def _safe_id(value: Any, name: str) -> str:
    safe = identifier(value)
    if contains_credential_literal(safe):
        raise ValueError(f"credential-like identifier in {name}")
    return safe


def _optional_safe_id(value: Any) -> str | None:
    try:
        return _safe_id(value, "observed")
    except ValueError:
        return None


def _parse_request(request: Any) -> dict[str, Any]:
    if not isinstance(request, dict) or request.keys() - _REQUEST_KEYS:
        raise ValueError("invalid permission intent request")
    if type(request.get("schema")) is not int or request["schema"] != 1:
        raise ValueError("permission intent request requires schema 1")

    task = _safe_id(request.get("task"), "task")
    phase = _safe_id(request.get("phase"), "phase")
    app = _safe_id(request.get("app"), "app")
    profile_id = _safe_id(request.get("profile_id"), "profile_id")

    session_scope = request.get("session_scope")
    if session_scope not in _SESSION_SCOPES:
        raise ValueError("session_scope must be read_only, attended, or fixture")

    preauthorized = request.get("preauthorized", False)
    if type(preauthorized) is not bool:
        raise ValueError("preauthorized must be boolean")

    raw_allowed = request.get("allowed_permissions")
    if not isinstance(raw_allowed, dict):
        raise ValueError("allowed_permissions must be a mapping of package IDs to rules")
    allowed_permissions: dict[str, set[tuple[str, str, str]]] = {}
    for pkg, entries in raw_allowed.items():
        safe_pkg = _safe_id(pkg, "allowed_permissions package")
        if not isinstance(entries, list):
            raise ValueError("allowed_permissions entries must be a list")
        rules: set[tuple[str, str, str]] = set()
        for entry in entries:
            if not isinstance(entry, dict) or set(entry.keys()) != _ALLOW_ENTRY_KEYS:
                raise ValueError("allowed permission rule requires task, phase, and permission")
            rules.add((
                _safe_id(entry["task"], "rule.task"),
                _safe_id(entry["phase"], "rule.phase"),
                _safe_id(entry["permission"], "rule.permission"),
            ))
        allowed_permissions[safe_pkg] = rules

    if "trusted_system_windows" in request and request["trusted_system_windows"] is not None:
        raw_windows = request["trusted_system_windows"]
        if not isinstance(raw_windows, list) or not raw_windows:
            raise ValueError("trusted_system_windows must be a non-empty list")
        trusted_windows = frozenset(_safe_id(win, "trusted_system_windows") for win in raw_windows)
    else:
        trusted_windows = DEFAULT_TRUSTED_SYSTEM_WINDOWS
    if app in trusted_windows:
        raise ValueError("target app package cannot be listed as a trusted system window")

    simulated_service = request.get("simulated_service")
    if simulated_service is not None and not isinstance(simulated_service, dict):
        raise ValueError("simulated_service must be a receipt object or null")

    return {
        "task": task,
        "phase": phase,
        "app": app,
        "profile_id": profile_id,
        "session_scope": session_scope,
        "preauthorized": preauthorized,
        "allowed_permissions": allowed_permissions,
        "trusted_system_windows": trusted_windows,
        "simulated_service_ignored": simulated_service is not None,
    }


def _select_narrowest_grant(supported_grants: Any) -> str | None:
    if not isinstance(supported_grants, list) or not supported_grants:
        return None
    normalized: set[str] = set()
    for item in supported_grants:
        if not isinstance(item, str) or item not in GRANT_PRIORITY:
            return None
        normalized.add(item)
    for mode in GRANT_PRIORITY:
        if mode in normalized:
            return mode
    return None


def run(
    request: dict[str, Any],
    adapter: PermissionIntentAdapter,
    *,
    live: bool = False,
) -> dict[str, Any]:
    """Classify an observed permission prompt and act only when explicitly preauthorized."""

    if type(live) is not bool:
        raise ValueError("live must be boolean")
    if not live and getattr(adapter, "offline_only", False) is not True:
        raise ValueError("adapter must declare offline_only=True unless live=True is explicitly requested")

    spec = _parse_request(request)
    app = spec["app"]
    profile_id = spec["profile_id"]
    task = spec["task"]
    phase = spec["phase"]
    session_scope = spec["session_scope"]
    preauthorized = spec["preauthorized"]
    trusted_windows = spec["trusted_system_windows"]
    allowed_for_app = spec["allowed_permissions"].get(app, set())

    acquired_session: dict[str, Any] | None = None
    original_permissions: list[str] | None = None
    restored = False
    cleanup = "unknown"

    classification = "unknown"
    observed_window_package: str | None = None
    observed_window_type: str | None = None
    observed_requesting_package: str | None = None
    observed_permission: str | None = None
    permission_granted = False
    grant_mode: str | None = None
    prompt_actions = 0

    outcome: str | None = None
    reason: str | None = None
    adapter_error = False

    try:
        session = adapter.open_profile(app, profile_id)
        if not isinstance(session, dict):
            outcome = "failed"
            reason = "invalid_session_handle"
            cleanup = "failed"
        else:
            # Verify session ownership BEFORE recording acquired_session so a mismatched
            # or sentinel handle returned by a buggy adapter is never closed by finally:.
            try:
                _safe_id(session.get("session_id"), "session_id")
                if session.get("profile_id") != profile_id or session.get("app") != app:
                    raise ValueError("session handle does not match requested profile or app")
            except ValueError:
                outcome = "failed"
                reason = "invalid_session_handle"
                cleanup = "failed"
            else:
                acquired_session = dict(session)
                raw_orig = session.get("original_permissions")
                try:
                    if not isinstance(raw_orig, list):
                        raise ValueError("original_permissions must be a list")
                    original_permissions = [_safe_id(item, "original_permissions") for item in raw_orig]
                except ValueError:
                    outcome = "failed"
                    reason = "invalid_session_handle"

        if outcome is None and acquired_session is not None:
            prompt = adapter.observe_prompt(acquired_session)
            if prompt is None:
                classification = "not_observed"
                outcome = "inconclusive"
                reason = "prompt_not_observed"
            elif not isinstance(prompt, dict):
                classification = "unrecognized"
                outcome = "failed"
                reason = "malformed_prompt"
            else:
                # Never inspect or emit prompt_text; classify only by trusted window and typed metadata.
                raw_win_pkg = prompt.get("window_package")
                raw_win_type = prompt.get("window_type")
                raw_req_pkg = prompt.get("requesting_package")
                raw_perm = prompt.get("permission")
                raw_phase = prompt.get("phase")

                observed_window_package = _optional_safe_id(raw_win_pkg)
                observed_window_type = _optional_safe_id(raw_win_type)
                observed_requesting_package = _optional_safe_id(raw_req_pkg)
                observed_permission = _optional_safe_id(raw_perm)

                if (
                    raw_win_type != "system_permission_dialog"
                    or not isinstance(raw_win_pkg, str)
                    or raw_win_pkg not in trusted_windows
                ):
                    classification = "unrecognized"
                    outcome = "failed"
                    reason = "untrusted_window"
                elif observed_requesting_package is None or observed_permission is None:
                    classification = "unrecognized"
                    outcome = "failed"
                    reason = "malformed_prompt"
                elif raw_phase is not None and _optional_safe_id(raw_phase) is None:
                    classification = "unrecognized"
                    outcome = "failed"
                    reason = "malformed_prompt"
                elif observed_requesting_package != app:
                    classification = "unexpected"
                    outcome = "failed"
                    reason = "requesting_package_mismatch"
                elif raw_phase is not None and raw_phase != phase:
                    classification = "unexpected"
                    outcome = "failed"
                    reason = "unexpected_phase"
                elif (task, phase, observed_permission) not in allowed_for_app:
                    classification = "unexpected"
                    outcome = "failed"
                    reason = "unexpected_permission"
                else:
                    classification = "expected"
                    if session_scope == "attended":
                        outcome = "inconclusive"
                        reason = "attended_requires_operator"
                    elif session_scope == "read_only" or not preauthorized:
                        outcome = "failed"
                        reason = "scope_forbids_grant"
                    else:
                        chosen = _select_narrowest_grant(prompt.get("supported_grants"))
                        if chosen is None:
                            outcome = "failed"
                            reason = "unsupported_grant_mode"
                        else:
                            prompt_actions = 1
                            act_result = adapter.act_on_prompt(acquired_session, chosen)
                            if (
                                isinstance(act_result, dict)
                                and act_result.get("granted") is True
                                and act_result.get("grant_mode") == chosen
                            ):
                                permission_granted = True
                                grant_mode = chosen
                                outcome = "passed"
                                reason = None
                            else:
                                outcome = "failed"
                                reason = "grant_action_failed"
    except Exception:
        adapter_error = True
    finally:
        if acquired_session is not None:
            if original_permissions is not None:
                try:
                    restored = adapter.restore_permissions(acquired_session, list(original_permissions)) is True
                except Exception:
                    restored = False
            try:
                closed = adapter.close_profile(acquired_session) is True
            except Exception:
                closed = False
            cleanup = "verified" if (original_permissions is not None and restored and closed) else "failed"

    if outcome == "failed":
        pass
    elif cleanup == "failed":
        outcome = "failed"
        reason = "cleanup_failed"
    elif adapter_error:
        outcome = "inconclusive"
        reason = "adapter_error"
    elif outcome == "passed" and cleanup != "verified":
        outcome = "inconclusive"
        reason = "cleanup_unverified"
    elif outcome is None:
        outcome = "inconclusive"
        reason = "unknown_state"

    return {
        "schema": 1,
        "task": task,
        "phase": phase,
        "app": app,
        "profile_id": profile_id,
        "session_scope": session_scope,
        "preauthorized": preauthorized,
        "classification": classification,
        "observed_window_package": observed_window_package,
        "observed_window_type": observed_window_type,
        "observed_requesting_package": observed_requesting_package,
        "observed_permission": observed_permission,
        "permission_granted": permission_granted,
        "grant_mode": grant_mode,
        "prompt_actions": prompt_actions,
        "restored": restored,
        "cleanup": cleanup,
        "simulated_service_ignored": spec["simulated_service_ignored"],
        "outcome": outcome,
        "reason": reason,
        "live_execution": "performed" if live else "not_performed",
    }
