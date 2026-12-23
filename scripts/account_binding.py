"""Isolate attended social workspaces by immutable provider account alias.

All OS, browser, and provider interactions stay behind
``AccountBindingAdapter``. Importing this module performs no filesystem,
subprocess, or network work.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Mapping
import copy
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
import sys
from typing import Any, Protocol

from .experience.contracts import identifier
from .experience.replay import contains_credential_literal

SCHEMA_VERSION = 1
MAX_CONFIG_BYTES = 1024 * 1024

TRUSTED_IDENTITY_SOURCES = frozenset({"provider_integration", "controlled_double"})
IDENTITY_PHASES = frozenset({"pre_compose", "pre_sensitive_action"})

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
    r"(?:ghp_|gho_|github_pat_|sk-|xox[baprs]-|AIza|AKIA)[A-Za-z0-9_-]*"
)

_REQUEST_KEYS = frozenset({
    "schema",
    "run_id",
    "workspaces",
    "allow_live_execution",
})

_CLI_BUNDLE_KEYS = _REQUEST_KEYS | frozenset({"fixture_observations"})

_WORKSPACE_KEYS = frozenset({
    "expected_alias",
    "owner_id",
    "storage_root",
    "session_namespace",
    "credential_ref",
    "pooled",
    "action",
    "rebind_confirmation",
    "display_name",
})

_ACTION_KEYS = frozenset({
    "compose",
    "sensitive_action",
})

_REBIND_KEYS = frozenset({
    "confirmation_id",
    "owner_id",
    "workspace_id",
    "from_alias",
    "to_alias",
    "fresh",
})

_OBSERVATION_KEYS = frozenset({
    "source",
    "observed_alias",
    "display_name",
    "raw_account_id",
    "email",
})


class AccountBindingAdapter(Protocol):
    offline_only: bool

    def acquire_workspace(
        self,
        workspace_id: str,
        run_id: str,
        config: dict[str, Any],
    ) -> dict[str, Any]: ...

    def observe_identity(
        self,
        handle: dict[str, Any],
        phase: str,
    ) -> dict[str, Any]: ...

    def open_compose(
        self,
        handle: dict[str, Any],
        action: dict[str, Any],
    ) -> dict[str, Any]: ...

    def perform_sensitive_action(
        self,
        handle: dict[str, Any],
        action: dict[str, Any],
    ) -> dict[str, Any]: ...

    def close_workspace(self, handle: dict[str, Any]) -> bool: ...


class InMemoryAccountBindingAdapter:
    """Offline synthetic adapter for tests, fixtures, and CLI previews."""

    offline_only: bool = True

    def __init__(
        self,
        observations: dict[str, dict[str, dict[str, Any]]] | None = None,
        workspace_overrides: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._observations = copy.deepcopy(observations if observations is not None else {})
        self._workspace_overrides = copy.deepcopy(
            workspace_overrides if workspace_overrides is not None else {}
        )
        self.calls: list[tuple[str, ...]] = []
        self.closed_workspaces: list[str] = []

    def acquire_workspace(
        self,
        workspace_id: str,
        run_id: str,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        self.calls.append(("acquire_workspace", workspace_id, run_id))
        handle: dict[str, Any] = {
            "workspace_id": workspace_id,
            "run_id": run_id,
            "storage_root": config["storage_root"],
            "session_namespace": config["session_namespace"],
            "aliased": False,
            "pooled": bool(config.get("pooled", False)),
        }
        override = self._workspace_overrides.get(workspace_id)
        if isinstance(override, dict):
            handle.update(copy.deepcopy(override))
        return handle

    def observe_identity(
        self,
        handle: dict[str, Any],
        phase: str,
    ) -> dict[str, Any]:
        ws_id = str(handle.get("workspace_id", ""))
        self.calls.append(("observe_identity", ws_id, phase))
        ws_obs = self._observations.get(ws_id, {})
        obs = ws_obs.get(phase)
        if obs is None:
            return {"source": "missing", "observed_alias": None}
        return copy.deepcopy(obs)

    def open_compose(
        self,
        handle: dict[str, Any],
        action: dict[str, Any],
    ) -> dict[str, Any]:
        ws_id = str(handle.get("workspace_id", ""))
        self.calls.append(("open_compose", ws_id))
        return {"workspace_id": ws_id, "compose_opened": True}

    def perform_sensitive_action(
        self,
        handle: dict[str, Any],
        action: dict[str, Any],
    ) -> dict[str, Any]:
        ws_id = str(handle.get("workspace_id", ""))
        action_name = str(action.get("sensitive_action", ""))
        self.calls.append(("perform_sensitive_action", ws_id, action_name))
        return {"workspace_id": ws_id, "sensitive_action": action_name, "executed": True}

    def close_workspace(self, handle: dict[str, Any]) -> bool:
        ws_id = str(handle.get("workspace_id", ""))
        self.calls.append(("close_workspace", ws_id))
        self.closed_workspaces.append(ws_id)
        return True


def _has_secret_key(value: Any) -> bool:
    if isinstance(value, Mapping):
        for key, item in value.items():
            key_text = str(key).casefold()
            if any(sub in key_text for sub in _SECRET_KEY_SUBSTRINGS):
                return True
            if _has_secret_key(item):
                return True
        return False
    if isinstance(value, (list, tuple)):
        return any(_has_secret_key(item) for item in value)
    return False


def _has_token_prefix(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(_has_token_prefix(k) or _has_token_prefix(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_has_token_prefix(item) for item in value)
    if isinstance(value, str):
        return _TOKEN_PREFIX_RE.search(value) is not None
    return False


def _reject_secrets(value: Any, name: str) -> None:
    if _has_secret_key(value):
        raise ValueError(f"secret-like key rejected in {name}")
    if _has_token_prefix(value):
        raise ValueError(f"credential-like token prefix rejected in {name}")
    if contains_credential_literal(value):
        raise ValueError(f"credential-like value rejected in {name}")


def _reject_unknown_keys(obj: Any, allowed: frozenset[str], name: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError(f"{name} must be an object")
    extra = set(obj.keys()) - allowed
    if extra:
        raise ValueError(
            f"{name} contains unknown keys: {', '.join(sorted(str(k) for k in extra))}"
        )
    return obj


def _strict_bool(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be boolean")
    return value


def _safe_id(value: Any, name: str) -> str:
    try:
        safe = identifier(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a bounded semantic identifier") from exc
    _reject_secrets(safe, name)
    return safe


def _optional_safe_id(value: Any, name: str) -> str | None:
    if value is None:
        return None
    return _safe_id(value, name)


def _safe_display_name(value: Any, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or "\x00" in value or len(value) > 256:
        raise ValueError(f"{name} must be a bounded string")
    _reject_secrets(value, name)
    return value


def _normalize_storage_root(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a non-empty relative path")
    if "\x00" in value or "\\" in value or any(ord(ch) < 32 for ch in value):
        raise ValueError(f"{name} contains forbidden characters")
    if value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        raise ValueError(f"{name} must be a relative private path")
    posix = PurePosixPath(value)
    if posix.is_absolute() or ".." in posix.parts:
        raise ValueError(f"{name} must not escape its private root")
    normalized = posixpath.normpath(value)
    if normalized in {"", "."} or normalized.startswith("/") or ".." in normalized.split("/"):
        raise ValueError(f"{name} must resolve to a private subdirectory")
    _reject_secrets(normalized, name)
    return normalized


def _parse_action(raw: Any, name: str) -> dict[str, Any]:
    if raw is None:
        return {"compose": False, "sensitive_action": None}
    obj = _reject_unknown_keys(raw, _ACTION_KEYS, name)
    compose = _strict_bool(obj.get("compose", False), f"{name}.compose")
    sensitive_action = _optional_safe_id(obj.get("sensitive_action"), f"{name}.sensitive_action")
    return {"compose": compose, "sensitive_action": sensitive_action}


def _parse_rebind_confirmation(raw: Any, name: str) -> dict[str, Any] | None:
    if raw is None:
        return None
    obj = _reject_unknown_keys(raw, _REBIND_KEYS, name)
    required = ("confirmation_id", "owner_id", "workspace_id", "from_alias", "to_alias", "fresh")
    for field in required:
        if field not in obj:
            raise ValueError(f"{name}.{field} is required")
    return {
        "confirmation_id": _safe_id(obj["confirmation_id"], f"{name}.confirmation_id"),
        "owner_id": _safe_id(obj["owner_id"], f"{name}.owner_id"),
        "workspace_id": _safe_id(obj["workspace_id"], f"{name}.workspace_id"),
        "from_alias": _safe_id(obj["from_alias"], f"{name}.from_alias"),
        "to_alias": _safe_id(obj["to_alias"], f"{name}.to_alias"),
        "fresh": _strict_bool(obj["fresh"], f"{name}.fresh"),
    }


def _parse_workspace(ws_id: str, raw: Any) -> dict[str, Any]:
    name = f"workspaces.{ws_id}"
    obj = _reject_unknown_keys(raw, _WORKSPACE_KEYS, name)
    for field in (
        "expected_alias",
        "owner_id",
        "storage_root",
        "session_namespace",
        "credential_ref",
    ):
        if field not in obj:
            raise ValueError(f"{name}.{field} is required")
    return {
        "expected_alias": _safe_id(obj["expected_alias"], f"{name}.expected_alias"),
        "owner_id": _safe_id(obj["owner_id"], f"{name}.owner_id"),
        "storage_root": _normalize_storage_root(obj["storage_root"], f"{name}.storage_root"),
        "session_namespace": _safe_id(obj["session_namespace"], f"{name}.session_namespace"),
        "credential_ref": _safe_id(obj["credential_ref"], f"{name}.credential_ref"),
        "pooled": _strict_bool(obj.get("pooled", False), f"{name}.pooled"),
        "action": _parse_action(obj.get("action"), f"{name}.action"),
        "rebind_confirmation": _parse_rebind_confirmation(
            obj.get("rebind_confirmation"), f"{name}.rebind_confirmation"
        ),
        "display_name": _safe_display_name(obj.get("display_name"), f"{name}.display_name"),
    }


def _parse_request(request: Any) -> dict[str, Any]:
    if not isinstance(request, dict):
        raise ValueError("request must be an object")
    _reject_secrets(request, "request")
    obj = _reject_unknown_keys(request, _REQUEST_KEYS, "request")
    if type(obj.get("schema")) is not int or obj["schema"] != SCHEMA_VERSION:
        raise ValueError("request.schema must be integer 1")
    run_id = _safe_id(obj.get("run_id"), "request.run_id")
    allow_live = _strict_bool(
        obj.get("allow_live_execution", False), "request.allow_live_execution"
    )
    raw_workspaces = obj.get("workspaces")
    if not isinstance(raw_workspaces, dict) or not raw_workspaces:
        raise ValueError("request.workspaces must be a non-empty object")
    workspaces: dict[str, dict[str, Any]] = {}
    for raw_id in sorted(raw_workspaces):
        ws_id = _safe_id(raw_id, "request.workspaces key")
        workspaces[ws_id] = _parse_workspace(ws_id, raw_workspaces[raw_id])
    return {
        "schema": SCHEMA_VERSION,
        "run_id": run_id,
        "allow_live_execution": allow_live,
        "workspaces": workspaces,
    }


def _parse_fixture_observations(raw: Any) -> dict[str, dict[str, dict[str, Any]]]:
    if not isinstance(raw, dict):
        raise ValueError("fixture_observations must be an object")
    parsed: dict[str, dict[str, dict[str, Any]]] = {}
    for ws_id, phases in raw.items():
        safe_ws_id = _safe_id(ws_id, "fixture_observations key")
        if not isinstance(phases, dict):
            raise ValueError(f"fixture_observations.{safe_ws_id} must be an object")
        parsed_phases: dict[str, dict[str, Any]] = {}
        for phase, obs in phases.items():
            if phase not in IDENTITY_PHASES:
                raise ValueError(f"fixture_observations.{safe_ws_id} has unknown phase")
            obs_obj = _reject_unknown_keys(
                obs, _OBSERVATION_KEYS, f"fixture_observations.{safe_ws_id}.{phase}"
            )
            parsed_phases[phase] = copy.deepcopy(obs_obj)
        parsed[safe_ws_id] = parsed_phases
    return parsed


def _check_live_guardrails(request: Any, adapter: AccountBindingAdapter, live: bool) -> None:
    if type(live) is not bool:
        raise ValueError("live must be boolean")
    adapter_offline = getattr(adapter, "offline_only", None)
    if live is True:
        if adapter_offline is not False:
            raise ValueError("live=True requires an adapter with offline_only=False")
        if not isinstance(request, dict) or request.get("allow_live_execution") is not True:
            raise ValueError("live=True requires allow_live_execution=True")
    else:
        if adapter_offline is not True:
            raise ValueError("live=False requires an adapter with offline_only=True")


def _extract_trusted_alias(observation: Any) -> str | None:
    if not isinstance(observation, Mapping):
        return None
    source = observation.get("source")
    if source not in TRUSTED_IDENTITY_SOURCES:
        return None
    observed = observation.get("observed_alias")
    if not isinstance(observed, str) or not observed:
        return None
    try:
        safe = identifier(observed)
    except ValueError:
        return None
    if _has_token_prefix(safe) or contains_credential_literal(safe):
        return None
    return safe


def _safe_observed_alias_for_report(observation: Any) -> str | None:
    if not isinstance(observation, Mapping):
        return None
    observed = observation.get("observed_alias")
    if not isinstance(observed, str) or not observed:
        return None
    try:
        safe = identifier(observed)
    except ValueError:
        return None
    if _has_token_prefix(safe) or contains_credential_literal(safe):
        return None
    return safe


def _is_valid_rebind_confirmation(
    confirmation: dict[str, Any] | None,
    *,
    ws_id: str,
    owner_id: str,
    from_alias: str,
    to_alias: str,
    used_confirmation_ids: set[str],
) -> bool:
    if not isinstance(confirmation, dict):
        return False
    if confirmation.get("fresh") is not True:
        return False
    if confirmation.get("owner_id") != owner_id:
        return False
    if confirmation.get("workspace_id") != ws_id:
        return False
    if confirmation.get("from_alias") != from_alias:
        return False
    if confirmation.get("to_alias") != to_alias:
        return False
    conf_id = confirmation.get("confirmation_id")
    if not isinstance(conf_id, str) or conf_id in used_confirmation_ids:
        return False
    return True


def _validate_handle(raw: Any, ws_id: str, run_id: str, config: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("workspace handle must be an object")
    if raw.get("workspace_id") != ws_id or raw.get("run_id") != run_id:
        raise ValueError("workspace handle identity mismatch")
    handle = copy.deepcopy(raw)
    if "storage_root" not in handle:
        handle["storage_root"] = config["storage_root"]
    if "session_namespace" not in handle:
        handle["session_namespace"] = config["session_namespace"]
    return handle


def _lock_entry(entry: dict[str, Any], reason: str) -> None:
    entry["status"] = "locked"
    entry["locked"] = True
    entry["reason"] = reason


def run(
    request: dict[str, Any],
    adapter: AccountBindingAdapter,
    *,
    live: bool = False,
) -> dict[str, Any]:
    """Bind workspaces to expected provider aliases and fail closed on drift."""

    _check_live_guardrails(request, adapter, live)
    spec = _parse_request(request)
    run_id = spec["run_id"]
    workspaces = spec["workspaces"]

    results: dict[str, dict[str, Any]] = {}
    for ws_id, cfg in workspaces.items():
        results[ws_id] = {
            "status": "locked",
            "locked": True,
            "rebound": False,
            "compose_opened": False,
            "sensitive_actions_executed": [],
            "expected_alias": cfg["expected_alias"],
            "observed_alias": None,
            "reason": None,
        }

    # Pre-acquisition cross-workspace isolation checks.
    root_counts = Counter(cfg["storage_root"] for cfg in workspaces.values())
    ns_counts = Counter(cfg["session_namespace"] for cfg in workspaces.values())
    prelocked: dict[str, str] = {}
    for ws_id, cfg in workspaces.items():
        if cfg["pooled"] is True:
            prelocked[ws_id] = "pooled_profile_forbidden"
        elif root_counts[cfg["storage_root"]] > 1 or ns_counts[cfg["session_namespace"]] > 1:
            prelocked[ws_id] = "profile_directory_alias"

    acquired: list[dict[str, Any]] = []
    handles: dict[str, dict[str, Any]] = {}
    used_confirmation_ids: set[str] = set()
    failure_reason: str | None = None
    cleanup_status = "skipped"

    try:
        # Acquire only workspaces that passed static isolation checks.
        for ws_id, cfg in workspaces.items():
            if ws_id in prelocked:
                _lock_entry(results[ws_id], prelocked[ws_id])
                continue
            try:
                raw_handle = adapter.acquire_workspace(ws_id, run_id, copy.deepcopy(cfg))
                handle = _validate_handle(raw_handle, ws_id, run_id, cfg)
            except Exception:
                failure_reason = "adapter_error"
                break
            acquired.append(handle)
            handles[ws_id] = handle

        # Post-acquisition cross-workspace isolation checks.
        if failure_reason is None:
            handle_roots: dict[str, str] = {}
            handle_ns: dict[str, str] = {}
            for ws_id, handle in handles.items():
                if "pooled" in handle and (
                    type(handle["pooled"]) is not bool or handle["pooled"] is True
                ):
                    _lock_entry(results[ws_id], "pooled_profile_forbidden")
                    continue
                if "aliased" in handle and (
                    type(handle["aliased"]) is not bool or handle["aliased"] is True
                ):
                    _lock_entry(results[ws_id], "profile_directory_alias")
                    continue
                try:
                    norm_root = _normalize_storage_root(
                        handle.get("storage_root"), f"handle.{ws_id}.storage_root"
                    )
                    norm_ns = _safe_id(
                        handle.get("session_namespace"), f"handle.{ws_id}.session_namespace"
                    )
                except ValueError:
                    _lock_entry(results[ws_id], "profile_directory_alias")
                    continue
                handle_roots[ws_id] = norm_root
                handle_ns[ws_id] = norm_ns

            root_handle_counts = Counter(handle_roots.values())
            ns_handle_counts = Counter(handle_ns.values())
            for ws_id in list(handles):
                if results[ws_id]["reason"] is not None:
                    continue
                if (
                    root_handle_counts.get(handle_roots.get(ws_id, ""), 0) > 1
                    or ns_handle_counts.get(handle_ns.get(ws_id, ""), 0) > 1
                ):
                    _lock_entry(results[ws_id], "profile_directory_alias")

        # Pass 1: Verify pre-compose identities, reserve confirmation IDs, and
        # resolve each unlocked workspace's candidate active_alias.
        if failure_reason is None:
            active_aliases: dict[str, str] = {}
            pending_rebinds: list[tuple[str, str]] = []

            for ws_id, cfg in workspaces.items():
                conf = cfg["rebind_confirmation"]
                if results[ws_id]["reason"] is not None:
                    if conf is not None:
                        used_confirmation_ids.add(conf["confirmation_id"])
                    continue
                handle = handles[ws_id]
                entry = results[ws_id]
                expected_alias = cfg["expected_alias"]

                try:
                    obs = adapter.observe_identity(copy.deepcopy(handle), "pre_compose")
                except Exception:
                    failure_reason = "adapter_error"
                    break

                entry["observed_alias"] = _safe_observed_alias_for_report(obs)
                trusted_alias = _extract_trusted_alias(obs)
                if trusted_alias is None:
                    if conf is not None:
                        used_confirmation_ids.add(conf["confirmation_id"])
                    _lock_entry(entry, "untrusted_or_missing_identity")
                    continue

                if trusted_alias != expected_alias:
                    pending_rebinds.append((ws_id, trusted_alias))
                else:
                    if conf is not None:
                        used_confirmation_ids.add(conf["confirmation_id"])
                    active_aliases[ws_id] = expected_alias
                    entry["status"] = "bound"
                    entry["locked"] = False

            if failure_reason is None:
                for ws_id, trusted_alias in pending_rebinds:
                    cfg = workspaces[ws_id]
                    entry = results[ws_id]
                    expected_alias = cfg["expected_alias"]
                    conf = cfg["rebind_confirmation"]
                    if conf is None:
                        _lock_entry(entry, "account_mismatch")
                        continue
                    if not _is_valid_rebind_confirmation(
                        conf,
                        ws_id=ws_id,
                        owner_id=cfg["owner_id"],
                        from_alias=expected_alias,
                        to_alias=trusted_alias,
                        used_confirmation_ids=used_confirmation_ids,
                    ):
                        _lock_entry(entry, "invalid_rebind_confirmation")
                        continue
                    used_confirmation_ids.add(conf["confirmation_id"])
                    active_aliases[ws_id] = trusted_alias
                    entry["status"] = "rebound"
                    entry["rebound"] = True
                    entry["locked"] = False

                # Cross-workspace active alias collision check before any compose/action.
                alias_counts = Counter(active_aliases.values())
                for ws_id, alias in active_aliases.items():
                    if alias_counts[alias] > 1:
                        entry = results[ws_id]
                        entry["rebound"] = False
                        _lock_entry(entry, "account_alias_collision")

        # Pass 2: Execute compose and guarded sensitive actions for unlocked workspaces only.
        if failure_reason is None:
            for ws_id, cfg in workspaces.items():
                entry = results[ws_id]
                if entry["locked"]:
                    continue
                handle = handles[ws_id]
                active_alias = active_aliases[ws_id]
                action = cfg["action"]
                if action["compose"]:
                    try:
                        adapter.open_compose(copy.deepcopy(handle), copy.deepcopy(action))
                    except Exception:
                        failure_reason = "adapter_error"
                        break
                    entry["compose_opened"] = True

                sensitive_action = action["sensitive_action"]
                if sensitive_action is not None:
                    try:
                        obs2 = adapter.observe_identity(
                            copy.deepcopy(handle), "pre_sensitive_action"
                        )
                    except Exception:
                        failure_reason = "adapter_error"
                        break
                    entry["observed_alias"] = _safe_observed_alias_for_report(obs2)
                    trusted_alias_2 = _extract_trusted_alias(obs2)
                    if trusted_alias_2 is None:
                        _lock_entry(entry, "untrusted_or_missing_identity")
                        continue
                    if trusted_alias_2 != active_alias:
                        _lock_entry(entry, "account_mismatch_before_sensitive_action")
                        continue
                    try:
                        adapter.perform_sensitive_action(
                            copy.deepcopy(handle), copy.deepcopy(action)
                        )
                    except Exception:
                        failure_reason = "adapter_error"
                        break
                    entry["sensitive_actions_executed"].append(sensitive_action)
    finally:
        if acquired:
            all_closed = True
            for handle in acquired:
                try:
                    closed = adapter.close_workspace(copy.deepcopy(handle))
                    if type(closed) is not bool or closed is not True:
                        all_closed = False
                except Exception:
                    all_closed = False
            cleanup_status = "ok" if all_closed else "failed"

    locked_workspaces = sorted(ws_id for ws_id, entry in results.items() if entry["locked"])
    bound_workspaces = sorted(ws_id for ws_id, entry in results.items() if not entry["locked"])

    if failure_reason is not None:
        outcome = "failed"
        reason: str | None = failure_reason
    elif cleanup_status == "failed":
        outcome = "failed"
        reason = "cleanup_failed"
    elif locked_workspaces:
        outcome = "failed"
        reason = "workspace_locked"
    else:
        outcome = "passed"
        reason = None

    return {
        "schema": SCHEMA_VERSION,
        "run_id": run_id,
        "live_execution": "performed" if live else "not_performed",
        "outcome": outcome,
        "reason": reason,
        "exit_code": 0 if outcome == "passed" else 1,
        "locked": bool(locked_workspaces),
        "locked_workspaces": locked_workspaces,
        "bound_workspaces": bound_workspaces,
        "workspaces": results,
        "drafts_created": 0,
        "messages_sent": 0,
        "uploads_performed": 0,
        "posts_published": 0,
        "cleanup": cleanup_status,
    }


def _check_no_symlink_ancestors(path: Path) -> None:
    absolute = Path(os.path.abspath(os.fspath(path)))
    current = absolute.parent
    while current != current.parent:
        if current.is_symlink():
            raise ValueError("symlinked ancestor directory rejected")
        current = current.parent


def _load_json_file(path: Path) -> Any:
    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key rejected")
            result[key] = value
        return result

    _check_no_symlink_ancestors(path)
    try:
        lst = os.lstat(path)
    except OSError as exc:
        raise ValueError("unable to read input file") from exc
    if stat.S_ISLNK(lst.st_mode):
        raise ValueError("symlink input file rejected")
    if not stat.S_ISREG(lst.st_mode):
        raise ValueError("input file must be a regular file")
    if lst.st_size > MAX_CONFIG_BYTES:
        raise ValueError("input file exceeds size limit")

    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, open_flags)
    except OSError as exc:
        raise ValueError("unable to read input file") from exc

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("input file must be a regular file")
        if st.st_size > MAX_CONFIG_BYTES:
            raise ValueError("input file exceeds size limit")
    except ValueError:
        os.close(fd)
        raise
    except OSError as exc:
        os.close(fd)
        raise ValueError("unable to read input file") from exc

    try:
        with os.fdopen(fd, "rb") as handle:
            raw_bytes = handle.read(MAX_CONFIG_BYTES + 1)
    except OSError as exc:
        raise ValueError("unable to read input file") from exc

    if len(raw_bytes) > MAX_CONFIG_BYTES:
        raise ValueError("input file exceeds size limit")

    try:
        raw = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("invalid UTF-8 input") from exc
    try:
        return json.loads(raw, object_pairs_hook=reject_duplicates)
    except json.JSONDecodeError as exc:
        raise ValueError("invalid JSON input") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="account_binding",
        description="Validate workspace account bindings offline with InMemoryAccountBindingAdapter.",
    )
    parser.add_argument("config", help="Schema=1 account binding JSON config file.")
    try:
        args = parser.parse_args(argv)
        payload = _load_json_file(Path(args.config))
        if not isinstance(payload, dict):
            raise ValueError("input must be a JSON object")
        _reject_secrets(payload, "request")
        _reject_unknown_keys(payload, _CLI_BUNDLE_KEYS, "request")
        observations: dict[str, dict[str, dict[str, Any]]] = {}
        if "fixture_observations" in payload:
            observations = _parse_fixture_observations(payload["fixture_observations"])
        request = {k: v for k, v in payload.items() if k != "fixture_observations"}
        adapter = InMemoryAccountBindingAdapter(observations=observations)
        report = run(request, adapter, live=False)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else 2
    print(json.dumps(report, sort_keys=True, indent=2))
    return int(report["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
