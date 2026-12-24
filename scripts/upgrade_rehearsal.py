"""Rehearse an Ashnazg upgrade and rollback offline with strict adapter isolation.

All OS, storage, staging, pointer, and restart interactions stay behind
``UpgradeRehearsalAdapter``. Importing this module performs no filesystem,
subprocess, or network work.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
import copy
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from typing import Any, Protocol

from .experience.contracts import identifier
from .experience.replay import contains_credential_literal

SCHEMA_VERSION = 1
MAX_CONFIG_BYTES = 1024 * 1024

MANIFEST_COMPONENTS = ("host", "helper", "protocol", "guest_catalog", "session_schema")
_MANIFEST_KEYS = frozenset(MANIFEST_COMPONENTS)
_LEASE_COMPONENT_ALIASES = {
    "guest": "guest_catalog",
    "session": "session_schema",
}
_ALLOWED_LEASE_COMPONENTS = frozenset(MANIFEST_COMPONENTS) | frozenset({"guest", "session", "agent"})
_VALID_FAULTS = frozenset({
    "none",
    "before_validation",
    "after_staging",
    "after_validation",
    "after_switch",
})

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

_REQUEST_KEYS = frozenset({
    "schema",
    "run_id",
    "allow_live",
    "prefix",
    "home",
    "installed",
    "candidate",
    "previous_manifest",
    "active_leases",
    "migration_rules",
    "fault",
    "rollback_after_switch",
})
_LEASE_KEYS = frozenset({"id", "component", "affected"})
_MIGRATION_RULE_KEYS = frozenset({"from_schema", "to_schema", "reversible"})


class UpgradeRehearsalAdapter(Protocol):
    offline_only: bool

    def acquire_workspace(self, prefix: str, home: str) -> dict[str, Any]: ...

    def stage_candidate(
        self, handle: dict[str, Any], candidate_manifest: dict[str, Any]
    ) -> dict[str, Any]: ...

    def validate_candidate(
        self, handle: dict[str, Any], candidate_manifest: dict[str, Any]
    ) -> dict[str, Any]: ...

    def migrate_schema(
        self, handle: dict[str, Any], from_schema: int, to_schema: int
    ) -> dict[str, Any]: ...

    def switch_pointer(
        self, handle: dict[str, Any], target_version: str, target_schema: int
    ) -> dict[str, Any]: ...

    def read_active_state(self, handle: dict[str, Any]) -> dict[str, Any]: ...

    def rollback_pointer(
        self, handle: dict[str, Any], previous_manifest: dict[str, Any]
    ) -> dict[str, Any]: ...

    def release_workspace(self, handle: dict[str, Any]) -> bool: ...


def _default_manifest() -> dict[str, int]:
    return {
        "host": 1,
        "helper": 1,
        "protocol": 1,
        "guest_catalog": 1,
        "session_schema": 1,
    }


def _atomic_write_json_0600(path: Path, payload: dict[str, Any]) -> None:
    encoded = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".upgrade-rehearsal-", suffix=".tmp", dir=str(parent))
    fd_open = True
    try:
        with os.fdopen(fd, "wb") as handle:
            fd_open = False
            os.fchmod(handle.fileno(), 0o600)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        if fd_open:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class InMemoryUpgradeRehearsalAdapter:
    """Offline synthetic adapter for unit tests, fixtures, and CLI rehearsals."""

    offline_only: bool = True

    def __init__(
        self,
        *,
        installed: Mapping[str, int] | None = None,
        previous_manifest: Mapping[str, int] | None = None,
    ) -> None:
        base = dict(installed) if installed is not None else _default_manifest()
        self._installed = copy.deepcopy(base)
        self._previous_manifest = (
            copy.deepcopy(dict(previous_manifest)) if previous_manifest is not None else None
        )
        self._active_host = int(base["host"])
        self._active_schema = int(base["session_schema"])
        self._staged: dict[str, dict[str, Any]] = {}
        self._state_dirs: dict[int, dict[str, Any]] = {
            self._active_schema: {"schema": self._active_schema, "host": self._active_host}
        }
        self._last_verified_pointer = {
            "host": self._active_host,
            "schema": self._active_schema,
        }
        self.calls: list[tuple[Any, ...]] = []
        self.released_handles: list[dict[str, Any]] = []

    def acquire_workspace(self, prefix: str, home: str) -> dict[str, Any]:
        self.calls.append(("acquire_workspace", prefix, home))
        return {"prefix": prefix, "home": home, "workspace_id": "in-memory-ws"}

    def stage_candidate(
        self, handle: dict[str, Any], candidate_manifest: dict[str, Any]
    ) -> dict[str, Any]:
        host = int(candidate_manifest["host"])
        schema = int(candidate_manifest["session_schema"])
        self.calls.append(("stage_candidate", host, schema))
        key = f"v{host}-s{schema}"
        self._staged[key] = copy.deepcopy(dict(candidate_manifest))
        return {"staged": True, "host": host, "schema": schema, "staging_dir": key}

    def validate_candidate(
        self, handle: dict[str, Any], candidate_manifest: dict[str, Any]
    ) -> dict[str, Any]:
        host = int(candidate_manifest["host"])
        schema = int(candidate_manifest["session_schema"])
        self.calls.append(("validate_candidate", host, schema))
        key = f"v{host}-s{schema}"
        if key not in self._staged:
            raise ValueError("candidate must be staged before validation")
        return {"valid": True, "host": host, "schema": schema}

    def migrate_schema(
        self, handle: dict[str, Any], from_schema: int, to_schema: int
    ) -> dict[str, Any]:
        self.calls.append(("migrate_schema", from_schema, to_schema))
        # Preserve previous schema state untouched; create an isolated dir for target schema.
        self._state_dirs[to_schema] = {"schema": to_schema, "migrated_from": from_schema}
        return {
            "migrated": True,
            "from_schema": from_schema,
            "to_schema": to_schema,
            "isolated": True,
        }

    def switch_pointer(
        self, handle: dict[str, Any], target_version: str, target_schema: int
    ) -> dict[str, Any]:
        self.calls.append(("switch_pointer", target_version, target_schema))
        host = int(target_version.lstrip("v"))
        self._active_host = host
        self._active_schema = int(target_schema)
        self._last_verified_pointer = {"host": host, "schema": int(target_schema)}
        return {"switched": True, "target_version": target_version, "target_schema": target_schema}

    def read_active_state(self, handle: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("read_active_state",))
        return {
            "active_host": self._active_host,
            "active_schema": self._active_schema,
            "state_isolated": True,
            "newer_state_consumed": False,
            "last_verified_pointer": copy.deepcopy(self._last_verified_pointer),
        }

    def rollback_pointer(
        self, handle: dict[str, Any], previous_manifest: dict[str, Any]
    ) -> dict[str, Any]:
        host = int(previous_manifest["host"])
        schema = int(previous_manifest["session_schema"])
        self.calls.append(("rollback_pointer", host, schema))
        self._active_host = host
        self._active_schema = schema
        self._last_verified_pointer = {"host": host, "schema": schema}
        return {"rolled_back": True, "host": host, "schema": schema}

    def release_workspace(self, handle: dict[str, Any]) -> bool:
        self.calls.append(("release_workspace", handle.get("workspace_id")))
        self.released_handles.append(copy.deepcopy(handle))
        return True


class LocalDisposableRehearsalAdapter:
    """Offline file-backed adapter restricted to a caller-supplied disposable root."""

    offline_only: bool = True

    def __init__(
        self,
        disposable_root: Path,
        *,
        installed: Mapping[str, int] | None = None,
        previous_manifest: Mapping[str, int] | None = None,
    ) -> None:
        root = Path(disposable_root)
        info = os.lstat(root)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("disposable_root must be a real non-symlink directory")
        self._root = root.resolve(strict=True)
        self._installed = copy.deepcopy(
            dict(installed) if installed is not None else _default_manifest()
        )
        self._previous_manifest = (
            copy.deepcopy(dict(previous_manifest)) if previous_manifest is not None else None
        )
        self._owned_markers: set[Path] = set()
        self.calls: list[tuple[Any, ...]] = []
        self.released_handles: list[dict[str, Any]] = []

    def _resolve_inside(self, relative_path: str) -> Path:
        if not isinstance(relative_path, str) or not relative_path or "\x00" in relative_path:
            raise ValueError("relative path must be a non-empty string")
        candidate = Path(relative_path)
        if candidate.is_absolute() or ".." in candidate.parts:
            raise ValueError("adapter path must stay relative inside disposable_root")
        target = self._root / candidate
        current = target
        while current != self._root and current != current.parent:
            if current.is_symlink():
                raise ValueError("symlink inside disposable_root rejected")
            current = current.parent
        resolved = target.resolve(strict=False)
        if resolved != self._root and self._root not in resolved.parents:
            raise ValueError("resolved path escapes disposable_root")
        return resolved

    def acquire_workspace(self, prefix: str, home: str) -> dict[str, Any]:
        self.calls.append(("acquire_workspace", prefix, home))
        install_dir = self._resolve_inside(prefix)
        home_dir = self._resolve_inside(home)
        staging_dir = install_dir / "staging"
        state_dir = home_dir / "state" / f"schema-{int(self._installed['session_schema'])}"
        staging_dir.mkdir(parents=True, exist_ok=True)
        state_dir.mkdir(parents=True, exist_ok=True)

        state_file = state_dir / "state.json"
        if not state_file.exists():
            _atomic_write_json_0600(
                state_file,
                {"schema": int(self._installed["session_schema"]), "host": int(self._installed["host"])},
            )

        pointer_path = install_dir / "active_pointer.json"
        if not pointer_path.exists():
            _atomic_write_json_0600(
                pointer_path,
                {
                    "host": int(self._installed["host"]),
                    "schema": int(self._installed["session_schema"]),
                },
            )

        if self._previous_manifest is not None:
            prev_path = install_dir / "previous_manifest.json"
            if not prev_path.exists():
                _atomic_write_json_0600(prev_path, dict(self._previous_manifest))

        marker = install_dir / ".rehearsal-lock"
        marker.write_text("acquired\n", encoding="utf-8")
        self._owned_markers.add(marker)
        return {
            "prefix": prefix,
            "home": home,
            "workspace_id": f"local-{prefix}",
        }

    def stage_candidate(
        self, handle: dict[str, Any], candidate_manifest: dict[str, Any]
    ) -> dict[str, Any]:
        host = int(candidate_manifest["host"])
        schema = int(candidate_manifest["session_schema"])
        self.calls.append(("stage_candidate", host, schema))
        install_dir = self._resolve_inside(str(handle["prefix"]))
        stage_path = install_dir / "staging" / f"v{host}-s{schema}" / "manifest.json"
        _atomic_write_json_0600(stage_path, dict(candidate_manifest))
        return {"staged": True, "host": host, "schema": schema, "staging_dir": f"v{host}-s{schema}"}

    def validate_candidate(
        self, handle: dict[str, Any], candidate_manifest: dict[str, Any]
    ) -> dict[str, Any]:
        host = int(candidate_manifest["host"])
        schema = int(candidate_manifest["session_schema"])
        self.calls.append(("validate_candidate", host, schema))
        install_dir = self._resolve_inside(str(handle["prefix"]))
        stage_path = install_dir / "staging" / f"v{host}-s{schema}" / "manifest.json"
        staged = json.loads(stage_path.read_text(encoding="utf-8"))
        if staged != dict(candidate_manifest):
            raise ValueError("staged manifest mismatch")
        return {"valid": True, "host": host, "schema": schema}

    def migrate_schema(
        self, handle: dict[str, Any], from_schema: int, to_schema: int
    ) -> dict[str, Any]:
        self.calls.append(("migrate_schema", from_schema, to_schema))
        home_dir = self._resolve_inside(str(handle["home"]))
        target_state = home_dir / "state" / f"schema-{to_schema}" / "state.json"
        _atomic_write_json_0600(
            target_state,
            {"schema": to_schema, "migrated_from": from_schema},
        )
        return {
            "migrated": True,
            "from_schema": from_schema,
            "to_schema": to_schema,
            "isolated": True,
        }

    def switch_pointer(
        self, handle: dict[str, Any], target_version: str, target_schema: int
    ) -> dict[str, Any]:
        self.calls.append(("switch_pointer", target_version, target_schema))
        install_dir = self._resolve_inside(str(handle["prefix"]))
        host = int(target_version.lstrip("v"))
        _atomic_write_json_0600(
            install_dir / "active_pointer.json",
            {"host": host, "schema": int(target_schema)},
        )
        return {"switched": True, "target_version": target_version, "target_schema": target_schema}

    def read_active_state(self, handle: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("read_active_state",))
        install_dir = self._resolve_inside(str(handle["prefix"]))
        home_dir = self._resolve_inside(str(handle["home"]))
        pointer = json.loads((install_dir / "active_pointer.json").read_text(encoding="utf-8"))
        active_host = int(pointer["host"])
        active_schema = int(pointer["schema"])
        state_file = home_dir / "state" / f"schema-{active_schema}" / "state.json"
        state_doc = json.loads(state_file.read_text(encoding="utf-8"))
        isolated = int(state_doc.get("schema", -1)) == active_schema
        return {
            "active_host": active_host,
            "active_schema": active_schema,
            "state_isolated": isolated,
            "newer_state_consumed": not isolated,
            "last_verified_pointer": {"host": active_host, "schema": active_schema},
        }

    def rollback_pointer(
        self, handle: dict[str, Any], previous_manifest: dict[str, Any]
    ) -> dict[str, Any]:
        host = int(previous_manifest["host"])
        schema = int(previous_manifest["session_schema"])
        self.calls.append(("rollback_pointer", host, schema))
        install_dir = self._resolve_inside(str(handle["prefix"]))
        _atomic_write_json_0600(
            install_dir / "active_pointer.json",
            {"host": host, "schema": schema},
        )
        return {"rolled_back": True, "host": host, "schema": schema}

    def release_workspace(self, handle: dict[str, Any]) -> bool:
        self.calls.append(("release_workspace", handle.get("workspace_id")))
        self.released_handles.append(copy.deepcopy(handle))
        install_dir = self._resolve_inside(str(handle["prefix"]))
        marker = install_dir / ".rehearsal-lock"
        if marker in self._owned_markers:
            try:
                marker.unlink()
            except FileNotFoundError:
                pass
            self._owned_markers.discard(marker)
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


def _strict_int(value: Any, name: str, *, minimum: int = 1) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _safe_id(value: Any, name: str) -> str:
    try:
        safe = identifier(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a bounded semantic identifier") from exc
    _reject_secrets(safe, name)
    return safe


def _safe_path_label(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 256 or "\x00" in value:
        raise ValueError(f"{name} must be a bounded non-empty string")
    if ".." in Path(value).parts:
        raise ValueError(f"{name} must not contain path traversal")
    _reject_secrets(value, name)
    return value


def _parse_manifest(raw: Any, name: str) -> dict[str, int]:
    obj = _reject_unknown_keys(raw, _MANIFEST_KEYS, name)
    missing = _MANIFEST_KEYS - set(obj.keys())
    if missing:
        raise ValueError(f"{name} missing required keys: {', '.join(sorted(missing))}")
    return {comp: _strict_int(obj[comp], f"{name}.{comp}", minimum=1) for comp in MANIFEST_COMPONENTS}


def _parse_leases(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("request.active_leases must be a list")
    leases: list[dict[str, Any]] = []
    for index, entry in enumerate(raw):
        name = f"request.active_leases[{index}]"
        obj = _reject_unknown_keys(entry, _LEASE_KEYS, name)
        lease_id = _safe_id(obj.get("id"), f"{name}.id")
        component = obj.get("component")
        if not isinstance(component, str) or component not in _ALLOWED_LEASE_COMPONENTS:
            raise ValueError(f"{name}.component is invalid")
        affected = (
            _strict_bool(obj["affected"], f"{name}.affected")
            if "affected" in obj
            else None
        )
        leases.append({"id": lease_id, "component": component, "affected": affected})
    return leases


def _parse_migration_rules(raw: Any) -> list[dict[str, Any]] | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ValueError("request.migration_rules must be a list")
    rules: list[dict[str, Any]] = []
    for index, entry in enumerate(raw):
        name = f"request.migration_rules[{index}]"
        obj = _reject_unknown_keys(entry, _MIGRATION_RULE_KEYS, name)
        from_schema = _strict_int(obj.get("from_schema"), f"{name}.from_schema", minimum=1)
        to_schema = _strict_int(obj.get("to_schema"), f"{name}.to_schema", minimum=1)
        reversible = _strict_bool(obj.get("reversible", True), f"{name}.reversible")
        rules.append({
            "from_schema": from_schema,
            "to_schema": to_schema,
            "reversible": reversible,
        })
    return rules


def _parse_request(request: Any) -> dict[str, Any]:
    if not isinstance(request, dict):
        raise ValueError("request must be an object")
    _reject_secrets(request, "request")
    obj = _reject_unknown_keys(request, _REQUEST_KEYS, "request")
    if type(obj.get("schema")) is not int or obj["schema"] != SCHEMA_VERSION:
        raise ValueError("request.schema must be integer 1")
    run_id = _safe_id(obj.get("run_id"), "request.run_id")
    allow_live = _strict_bool(obj.get("allow_live", False), "request.allow_live")
    prefix = _safe_path_label(obj.get("prefix"), "request.prefix")
    home = _safe_path_label(obj.get("home"), "request.home")
    installed = _parse_manifest(obj.get("installed"), "request.installed")
    candidate = _parse_manifest(obj.get("candidate"), "request.candidate")
    raw_previous = obj.get("previous_manifest")
    previous_manifest = (
        _parse_manifest(raw_previous, "request.previous_manifest")
        if raw_previous is not None
        else None
    )
    active_leases = _parse_leases(obj.get("active_leases"))
    migration_rules = _parse_migration_rules(obj.get("migration_rules"))
    raw_fault = obj.get("fault")
    if raw_fault is None:
        fault: str | None = None
    elif isinstance(raw_fault, str) and raw_fault in _VALID_FAULTS:
        fault = None if raw_fault == "none" else raw_fault
    else:
        raise ValueError("request.fault is invalid")
    rollback_after_switch = _strict_bool(
        obj.get("rollback_after_switch", False), "request.rollback_after_switch"
    )
    return {
        "schema": SCHEMA_VERSION,
        "run_id": run_id,
        "allow_live": allow_live,
        "prefix": prefix,
        "home": home,
        "installed": installed,
        "candidate": candidate,
        "previous_manifest": previous_manifest,
        "active_leases": active_leases,
        "migration_rules": migration_rules,
        "fault": fault,
        "rollback_after_switch": rollback_after_switch,
    }


def _check_live_guardrails(
    request: Any, adapter: UpgradeRehearsalAdapter, live: bool
) -> None:
    if type(live) is not bool:
        raise ValueError("live must be boolean")
    adapter_offline = getattr(adapter, "offline_only", None)
    if live is True:
        if adapter_offline is not False:
            raise ValueError("live=True requires an adapter with offline_only=False")
        if not isinstance(request, dict) or request.get("allow_live") is not True:
            raise ValueError("live=True requires allow_live=True")
    else:
        if adapter_offline is not True:
            raise ValueError("live=False requires an adapter with offline_only=True")


def _evaluate_compatibility(spec: dict[str, Any]) -> dict[str, Any]:
    installed = spec["installed"]
    candidate = spec["candidate"]
    changed_components = sorted(
        comp for comp in MANIFEST_COMPONENTS if installed[comp] != candidate[comp]
    )

    affected_leases: list[str] = []
    for lease in spec["active_leases"]:
        comp = _LEASE_COMPONENT_ALIASES.get(lease["component"], lease["component"])
        if lease["affected"] is True or (
            lease["affected"] is None and comp in changed_components
        ):
            affected_leases.append(lease["id"])

    from_schema = installed["session_schema"]
    to_schema = candidate["session_schema"]
    rules = spec["migration_rules"]

    if from_schema == to_schema:
        migration_direction = "none"
        migration_allowed = True
    elif rules is not None:
        matched = any(
            r["from_schema"] == from_schema and r["to_schema"] == to_schema
            for r in rules
        )
        migration_direction = "forward" if to_schema > from_schema else "reverse"
        migration_allowed = matched
    else:
        if to_schema == from_schema + 1:
            migration_direction = "forward"
            migration_allowed = True
        else:
            migration_direction = "forward_jump" if to_schema > from_schema else "downgrade"
            migration_allowed = False

    compat: dict[str, Any] = {
        "changed_components": changed_components,
        "active_affected_leases": affected_leases,
        "migration_direction": migration_direction,
        "migration_allowed": migration_allowed,
    }
    for comp in MANIFEST_COMPONENTS:
        compat[comp] = {"from": installed[comp], "to": candidate[comp]}
    return compat


def _validate_bool_result(raw: Any, key: str, description: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"{description} must return an object")
    if type(raw.get(key)) is not bool or raw[key] is not True:
        raise ValueError(f"{description}.{key} must be True")
    return raw


def _validate_active_state(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("read_active_state must return an object")
    active_host = _strict_int(raw.get("active_host"), "read_active_state.active_host", minimum=1)
    active_schema = _strict_int(
        raw.get("active_schema"), "read_active_state.active_schema", minimum=1
    )
    state_isolated = _strict_bool(
        raw.get("state_isolated", True), "read_active_state.state_isolated"
    )
    newer_state_consumed = _strict_bool(
        raw.get("newer_state_consumed", False), "read_active_state.newer_state_consumed"
    )
    return {
        "active_host": active_host,
        "active_schema": active_schema,
        "state_isolated": state_isolated,
        "newer_state_consumed": newer_state_consumed,
    }


def _record_journal(
    journal: list[dict[str, Any]], phase: str, pointer: dict[str, int]
) -> None:
    journal.append({
        "phase": phase,
        "last_verified_pointer": copy.deepcopy(pointer),
    })


def run(
    request: dict[str, Any],
    adapter: UpgradeRehearsalAdapter,
    *,
    live: bool = False,
) -> dict[str, Any]:
    """Rehearse an upgrade and rollback using the supplied adapter."""

    _check_live_guardrails(request, adapter, live)
    spec = _parse_request(request)

    installed = spec["installed"]
    candidate = spec["candidate"]
    previous_manifest = spec["previous_manifest"]
    fault = spec["fault"]
    rollback_after_switch = spec["rollback_after_switch"]
    rollback_available = previous_manifest is not None
    rollback_disabled_reason = None if rollback_available else "missing_previous_manifest"

    compatibility = _evaluate_compatibility(spec)
    last_verified_pointer = {
        "host": installed["host"],
        "schema": installed["session_schema"],
    }
    journal: list[dict[str, Any]] = []
    _record_journal(journal, "preflight", last_verified_pointer)

    active_host = installed["host"]
    active_schema = installed["session_schema"]
    partial_activation = False
    schema_state_isolated = True
    newer_state_consumed = False
    rollback_performed = False
    recovered = False
    cleanup_status = "skipped"
    failure_reason: str | None = None
    blocked_reason: str | None = None

    if compatibility["active_affected_leases"]:
        blocked_reason = "active_affected_lease"
    elif not compatibility["migration_allowed"]:
        blocked_reason = "unknown_migration_direction"
    elif rollback_after_switch and not rollback_available:
        blocked_reason = "missing_previous_manifest"

    acquired_handle: dict[str, Any] | None = None

    if blocked_reason is None:
        try:
            try:
                raw_handle = adapter.acquire_workspace(spec["prefix"], spec["home"])
                if not isinstance(raw_handle, dict):
                    raise ValueError("acquire_workspace must return an object")
                acquired_handle = copy.deepcopy(raw_handle)
            except Exception:
                failure_reason = "adapter_error"

            if failure_reason is None and acquired_handle is not None:
                try:
                    staged = adapter.stage_candidate(
                        copy.deepcopy(acquired_handle), copy.deepcopy(candidate)
                    )
                    _validate_bool_result(staged, "staged", "stage_candidate")
                    _record_journal(journal, "staged", last_verified_pointer)

                    if fault == "before_validation":
                        state = _validate_active_state(
                            adapter.read_active_state(copy.deepcopy(acquired_handle))
                        )
                        active_host = state["active_host"]
                        active_schema = state["active_schema"]
                        schema_state_isolated = state["state_isolated"]
                        newer_state_consumed = state["newer_state_consumed"]
                        recovered = (
                            active_host == installed["host"]
                            and active_schema == installed["session_schema"]
                            and schema_state_isolated
                            and not newer_state_consumed
                        )
                        partial_activation = (
                            not recovered
                            or not schema_state_isolated
                            or newer_state_consumed
                        )
                        _record_journal(journal, "restarted", last_verified_pointer)
                    elif fault == "after_staging":
                        # Migration breaks after staging; pointer never switches.
                        state = _validate_active_state(
                            adapter.read_active_state(copy.deepcopy(acquired_handle))
                        )
                        active_host = state["active_host"]
                        active_schema = state["active_schema"]
                        schema_state_isolated = state["state_isolated"]
                        newer_state_consumed = state["newer_state_consumed"]
                        recovered = (
                            active_host == installed["host"]
                            and active_schema == installed["session_schema"]
                            and schema_state_isolated
                            and not newer_state_consumed
                        )
                        partial_activation = (
                            not recovered
                            or not schema_state_isolated
                            or newer_state_consumed
                        )
                        _record_journal(journal, "restarted", last_verified_pointer)
                    else:
                        validated = adapter.validate_candidate(
                            copy.deepcopy(acquired_handle), copy.deepcopy(candidate)
                        )
                        _validate_bool_result(validated, "valid", "validate_candidate")
                        _record_journal(journal, "validated", last_verified_pointer)

                        if fault == "after_validation":
                            state = _validate_active_state(
                                adapter.read_active_state(copy.deepcopy(acquired_handle))
                            )
                            active_host = state["active_host"]
                            active_schema = state["active_schema"]
                            schema_state_isolated = state["state_isolated"]
                            newer_state_consumed = state["newer_state_consumed"]
                            recovered = (
                                active_host == installed["host"]
                                and active_schema == installed["session_schema"]
                                and schema_state_isolated
                                and not newer_state_consumed
                            )
                            partial_activation = (
                                not recovered
                                or not schema_state_isolated
                                or newer_state_consumed
                            )
                            _record_journal(journal, "restarted", last_verified_pointer)
                        else:
                            migrated = adapter.migrate_schema(
                                copy.deepcopy(acquired_handle),
                                installed["session_schema"],
                                candidate["session_schema"],
                            )
                            _validate_bool_result(migrated, "migrated", "migrate_schema")
                            if (
                                "isolated" in migrated
                                and (type(migrated["isolated"]) is not bool or migrated["isolated"] is not True)
                            ):
                                raise ValueError("migrate_schema.isolated must be True")
                            _record_journal(journal, "migrated", last_verified_pointer)

                            target_version = f"v{candidate['host']}"
                            switched = adapter.switch_pointer(
                                copy.deepcopy(acquired_handle),
                                target_version,
                                candidate["session_schema"],
                            )
                            _validate_bool_result(switched, "switched", "switch_pointer")
                            last_verified_pointer = {
                                "host": candidate["host"],
                                "schema": candidate["session_schema"],
                            }
                            _record_journal(journal, "switched", last_verified_pointer)

                            state = _validate_active_state(
                                adapter.read_active_state(copy.deepcopy(acquired_handle))
                            )
                            active_host = state["active_host"]
                            active_schema = state["active_schema"]
                            schema_state_isolated = state["state_isolated"]
                            newer_state_consumed = state["newer_state_consumed"]
                            consistent = (
                                active_host == candidate["host"]
                                and active_schema == candidate["session_schema"]
                            )
                            partial_activation = (
                                not consistent
                                or not schema_state_isolated
                                or newer_state_consumed
                            )
                            recovered = (
                                consistent
                                and schema_state_isolated
                                and not newer_state_consumed
                            )
                            _record_journal(journal, "restarted", last_verified_pointer)

                            if rollback_after_switch:
                                if not rollback_available or previous_manifest is None:
                                    blocked_reason = "missing_previous_manifest"
                                else:
                                    rolled = adapter.rollback_pointer(
                                        copy.deepcopy(acquired_handle),
                                        copy.deepcopy(previous_manifest),
                                    )
                                    _validate_bool_result(rolled, "rolled_back", "rollback_pointer")
                                    last_verified_pointer = {
                                        "host": previous_manifest["host"],
                                        "schema": previous_manifest["session_schema"],
                                    }
                                    rollback_performed = True
                                    _record_journal(journal, "rolled_back", last_verified_pointer)

                                    rb_state = _validate_active_state(
                                        adapter.read_active_state(copy.deepcopy(acquired_handle))
                                    )
                                    active_host = rb_state["active_host"]
                                    active_schema = rb_state["active_schema"]
                                    schema_state_isolated = (
                                        schema_state_isolated and rb_state["state_isolated"]
                                    )
                                    newer_state_consumed = (
                                        newer_state_consumed or rb_state["newer_state_consumed"]
                                    )
                                    rb_consistent = (
                                        active_host == previous_manifest["host"]
                                        and active_schema == previous_manifest["session_schema"]
                                    )
                                    partial_activation = (
                                        partial_activation
                                        or not rb_consistent
                                        or not schema_state_isolated
                                        or newer_state_consumed
                                    )
                                    recovered = (
                                        rb_consistent
                                        and not partial_activation
                                        and schema_state_isolated
                                        and not newer_state_consumed
                                    )
                                    _record_journal(journal, "restarted", last_verified_pointer)
                except Exception:
                    failure_reason = "adapter_error"
        finally:
            if acquired_handle is not None:
                try:
                    closed = adapter.release_workspace(copy.deepcopy(acquired_handle))
                    cleanup_status = "ok" if (type(closed) is bool and closed is True) else "failed"
                except Exception:
                    cleanup_status = "failed"

    if failure_reason is not None:
        outcome = "failed"
        reason: str | None = failure_reason
    elif blocked_reason is not None:
        outcome = "blocked"
        reason = blocked_reason
    elif cleanup_status == "failed":
        outcome = "failed"
        reason = "cleanup_failed"
    elif partial_activation:
        outcome = "failed"
        reason = "partial_activation"
    else:
        outcome = "passed"
        reason = None

    recorded_calls = [list(call) for call in getattr(adapter, "calls", ())]

    return {
        "schema": SCHEMA_VERSION,
        "run_id": spec["run_id"],
        "live_execution": "performed" if live else "not_performed",
        "outcome": outcome,
        "reason": reason,
        "exit_code": 0 if outcome == "passed" else 1,
        "cleanup": cleanup_status,
        "prefix": spec["prefix"],
        "home": spec["home"],
        "compatibility": compatibility,
        "fault": fault,
        "recovered": recovered,
        "active_host": active_host,
        "active_schema": active_schema,
        "partial_activation": partial_activation,
        "schema_state_isolated": schema_state_isolated,
        "newer_state_consumed": newer_state_consumed,
        "rollback_available": rollback_available,
        "rollback_disabled_reason": rollback_disabled_reason,
        "rollback_performed": rollback_performed,
        "last_verified_pointer": last_verified_pointer,
        "journal": journal,
        "calls": recorded_calls,
    }


def _check_no_symlink_ancestors(path: Path) -> None:
    absolute = Path(os.path.abspath(os.fspath(path)))
    current = absolute.parent
    while current != current.parent:
        if current.is_symlink():
            raise ValueError("symlinked ancestor directory rejected")
        current = current.parent


def _reject_constant(_value: str) -> Any:
    raise ValueError("invalid JSON input")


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
        return json.loads(
            raw,
            object_pairs_hook=reject_duplicates,
            parse_constant=_reject_constant,
        )
    except json.JSONDecodeError as exc:
        raise ValueError("invalid JSON input") from exc


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    _check_no_symlink_ancestors(path)
    if path.is_symlink():
        raise ValueError("symlink output path rejected")
    if path.exists() and path.is_dir():
        raise ValueError("directory output path rejected")
    parent = path.parent
    if not parent.is_dir():
        raise ValueError("output parent directory does not exist")
    encoded = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".upgrade-rehearsal-", suffix=".tmp", dir=str(parent))
    fd_open = True
    try:
        with os.fdopen(fd, "wb") as handle:
            fd_open = False
            os.fchmod(handle.fileno(), 0o600)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        if fd_open:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="upgrade_rehearsal",
        description="Rehearse an upgrade and rollback offline with InMemoryUpgradeRehearsalAdapter.",
    )
    parser.add_argument("--request", required=True, help="Schema=1 upgrade-rehearsal JSON request file.")
    parser.add_argument("--out", help="Optional path to write the JSON report atomically (0600).")
    try:
        args = parser.parse_args(argv)
        payload = _load_json_file(Path(args.request))
        if not isinstance(payload, dict):
            raise ValueError("input must be a JSON object")
        parsed = _parse_request(payload)
        adapter = InMemoryUpgradeRehearsalAdapter(
            installed=parsed["installed"],
            previous_manifest=parsed["previous_manifest"],
        )
        report = run(payload, adapter, live=False)
        if args.out is not None:
            _write_json_atomic(Path(args.out), report)
    except (OSError, ValueError, TypeError, RecursionError):
        print(
            json.dumps(
                {
                    "schema": SCHEMA_VERSION,
                    "status": "failed",
                    "error": "invalid upgrade-rehearsal request",
                }
            ),
            file=sys.stderr,
        )
        return 2
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else 2
    print(json.dumps(report, sort_keys=True, indent=2))
    return int(report["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
