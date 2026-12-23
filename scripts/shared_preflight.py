"""Shared CI runner preflight across repositories without host side effects.

All OS, network, and host interactions stay behind ``SharedPreflightAdapter``.
Importing this module performs no filesystem, subprocess, or network work.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Set as AbstractSet
import copy
import json
import os
from pathlib import Path
import stat
import sys
from typing import Any, Mapping, Protocol

from .experience.contracts import identifier
from .experience.replay import contains_credential_literal

SCHEMA_VERSION = 1
MAX_CONFIG_BYTES = 1024 * 1024

_SECRET_KEY_SUBSTRINGS = (
    "token",
    "secret",
    "password",
    "passwd",
    "key",
    "auth",
    "cookie",
    "credential",
)

_REQUEST_KEYS = frozenset({
    "schema",
    "run_id",
    "dry_run",
    "profiles",
    "triggers",
    "allow_live_execution",
})

_PROFILE_KEYS = frozenset({
    "architecture",
    "compiler",
    "private_ports",
    "supervisor_revision",
    "requires_binder",
    "requires_docker",
})

_FACTS_KEYS = frozenset({
    "architecture",
    "compiler",
    "ports_in_use",
    "supervisor_revision",
    "binder",
    "docker",
})


class SharedPreflightAdapter(Protocol):
    offline_only: bool

    def setup_workspace(self, run_id: str) -> dict[str, Any]: ...
    def probe_runner(
        self,
        profile_id: str,
        requirements: dict[str, Any],
        workspace: dict[str, Any],
    ) -> dict[str, Any]: ...
    def run_build(
        self,
        profile_id: str,
        workspace: dict[str, Any],
    ) -> dict[str, Any]: ...
    def close_workspace(self, workspace: dict[str, Any]) -> bool: ...


class StaticPreflightAdapter:
    """Offline adapter serving pre-recorded runner facts with zero side effects."""

    offline_only: bool = True

    def __init__(self, runner_facts: dict[str, Any] | None = None) -> None:
        self._runner_facts = copy.deepcopy(runner_facts if runner_facts is not None else {})
        self.calls: list[tuple[str, ...]] = []
        self.build_calls: int = 0
        self.host_mutations: int = 0
        self.closed_workspaces: list[str] = []

    def setup_workspace(self, run_id: str) -> dict[str, Any]:
        self.calls.append(("setup_workspace", run_id))
        return {"workspace_id": f"static-{run_id}", "run_id": run_id}

    def probe_runner(
        self,
        profile_id: str,
        requirements: dict[str, Any],
        workspace: dict[str, Any],
    ) -> dict[str, Any]:
        self.calls.append(("probe_runner", profile_id, str(workspace.get("workspace_id", ""))))
        return copy.deepcopy(self._runner_facts)

    def run_build(
        self,
        profile_id: str,
        workspace: dict[str, Any],
    ) -> dict[str, Any]:
        self.calls.append(("run_build", profile_id, str(workspace.get("workspace_id", ""))))
        self.build_calls += 1
        return {"profile_id": profile_id, "status": "ok"}

    def close_workspace(self, workspace: dict[str, Any]) -> bool:
        ws_id = str(workspace.get("workspace_id", ""))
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


def _reject_secrets(value: Any, name: str) -> None:
    if _has_secret_key(value):
        raise ValueError(f"secret-like key rejected in {name}")
    if contains_credential_literal(value):
        raise ValueError(f"credential-like value rejected in {name}")


def _reject_unknown_keys(obj: Any, allowed: frozenset[str], name: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError(f"{name} must be an object")
    extra = set(obj.keys()) - allowed
    if extra:
        raise ValueError(f"{name} contains unknown keys: {', '.join(sorted(str(k) for k in extra))}")
    return obj


def _strict_bool(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be boolean")
    return value


def _strict_port(value: Any, name: str) -> int:
    if type(value) is not int or not (1 <= value <= 65535):
        raise ValueError(f"{name} must be an integer port in 1..65535")
    return value


def _safe_id(value: Any, name: str) -> str:
    try:
        safe = identifier(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a bounded semantic identifier") from exc
    if contains_credential_literal(safe):
        raise ValueError(f"credential-like value rejected in {name}")
    return safe


def _optional_safe_id(value: Any, name: str) -> str | None:
    if value is None:
        return None
    return _safe_id(value, name)


def _parse_ports(value: Any, name: str) -> list[int]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list of integers")
    return [_strict_port(item, name) for item in value]


def _parse_profile(profile_id: str, raw: Any) -> dict[str, Any]:
    name = f"profiles.{profile_id}"
    obj = _reject_unknown_keys(raw, _PROFILE_KEYS, name)
    _reject_secrets(obj, name)
    return {
        "architecture": _optional_safe_id(obj.get("architecture"), f"{name}.architecture"),
        "compiler": _optional_safe_id(obj.get("compiler"), f"{name}.compiler"),
        "private_ports": _parse_ports(obj.get("private_ports"), f"{name}.private_ports"),
        "supervisor_revision": _optional_safe_id(
            obj.get("supervisor_revision"), f"{name}.supervisor_revision"
        ),
        "requires_binder": _strict_bool(obj.get("requires_binder", False), f"{name}.requires_binder"),
        "requires_docker": _strict_bool(obj.get("requires_docker", False), f"{name}.requires_docker"),
    }


def _parse_request(request: Any) -> dict[str, Any]:
    if not isinstance(request, dict):
        raise ValueError("request must be an object")
    _reject_secrets(request, "request")
    obj = _reject_unknown_keys(request, _REQUEST_KEYS, "request")
    if type(obj.get("schema")) is not int or obj["schema"] != SCHEMA_VERSION:
        raise ValueError("request.schema must be integer 1")
    run_id = _safe_id(obj.get("run_id"), "request.run_id")
    if "dry_run" not in obj:
        raise ValueError("request.dry_run is required")
    dry_run = _strict_bool(obj["dry_run"], "request.dry_run")
    allow_live = _strict_bool(obj.get("allow_live_execution", False), "request.allow_live_execution")
    raw_profiles = obj.get("profiles")
    if not isinstance(raw_profiles, dict) or not raw_profiles:
        raise ValueError("request.profiles must be a non-empty object")
    profiles: dict[str, dict[str, Any]] = {}
    for raw_id in sorted(raw_profiles):
        safe_id = _safe_id(raw_id, "request.profiles key")
        profiles[safe_id] = _parse_profile(safe_id, raw_profiles[raw_id])
    triggers = copy.deepcopy(obj.get("triggers"))
    if triggers is not None:
        _reject_secrets(triggers, "request.triggers")
    return {
        "schema": SCHEMA_VERSION,
        "run_id": run_id,
        "dry_run": dry_run,
        "allow_live_execution": allow_live,
        "profiles": profiles,
        "triggers": triggers,
    }


def _validate_workspace(raw: Any, run_id: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("workspace handle must be an object")
    if raw.get("run_id") != run_id:
        raise ValueError("workspace handle run_id does not match request")
    return copy.deepcopy(raw)


def _validate_facts(raw: Any) -> dict[str, Any]:
    _reject_secrets(raw, "runner_facts")
    obj = _reject_unknown_keys(raw, _FACTS_KEYS, "runner_facts")
    parsed: dict[str, Any] = {}
    if "architecture" in obj and obj["architecture"] is not None:
        parsed["architecture"] = _safe_id(obj["architecture"], "runner_facts.architecture")
    else:
        parsed["architecture"] = None
    if "compiler" in obj and obj["compiler"] is not None:
        parsed["compiler"] = _safe_id(obj["compiler"], "runner_facts.compiler")
    else:
        parsed["compiler"] = None
    if "supervisor_revision" in obj and obj["supervisor_revision"] is not None:
        parsed["supervisor_revision"] = _safe_id(
            obj["supervisor_revision"], "runner_facts.supervisor_revision"
        )
    else:
        parsed["supervisor_revision"] = None
    if "binder" in obj and obj["binder"] is not None:
        parsed["binder"] = _strict_bool(obj["binder"], "runner_facts.binder")
    else:
        parsed["binder"] = None
    if "docker" in obj and obj["docker"] is not None:
        parsed["docker"] = _strict_bool(obj["docker"], "runner_facts.docker")
    else:
        parsed["docker"] = None
    if "ports_in_use" in obj and obj["ports_in_use"] is not None:
        parsed["ports_in_use"] = _parse_ports(obj["ports_in_use"], "runner_facts.ports_in_use")
    else:
        parsed["ports_in_use"] = None
    return parsed


def _evaluate_profile(
    requirements: dict[str, Any],
    facts: dict[str, Any],
    shared_ports: AbstractSet[int] = frozenset(),
) -> dict[str, Any]:
    blocked_reasons: set[str] = set()
    unknown_reasons: set[str] = set()

    for field in ("architecture", "compiler", "supervisor_revision"):
        expected = requirements[field]
        if expected is not None:
            actual = facts[field]
            if actual is None:
                unknown_reasons.add(f"{field}_unknown")
            elif actual != expected:
                blocked_reasons.add(f"{field}_mismatch")

    if requirements["requires_binder"]:
        binder = facts["binder"]
        if binder is None:
            unknown_reasons.add("binder_unknown")
        elif binder is False:
            blocked_reasons.add("binder_unavailable")

    if requirements["requires_docker"]:
        docker = facts["docker"]
        if docker is None:
            unknown_reasons.add("docker_unknown")
        elif docker is False:
            blocked_reasons.add("docker_unavailable")

    private_ports = requirements["private_ports"]
    if private_ports:
        has_duplicate = len(private_ports) != len(set(private_ports))
        has_shared = bool(set(private_ports) & shared_ports)
        ports_in_use = facts["ports_in_use"]
        if has_duplicate or has_shared:
            blocked_reasons.add("port_conflict")
        if ports_in_use is None:
            if not (has_duplicate or has_shared):
                unknown_reasons.add("port_probe_unavailable")
        elif set(private_ports) & set(ports_in_use):
            blocked_reasons.add("port_conflict")

    if blocked_reasons:
        status = "blocked"
    elif unknown_reasons:
        status = "unknown"
    else:
        status = "ready"

    return {
        "status": status,
        "reasons": sorted(blocked_reasons | unknown_reasons),
        "built": False,
    }


def _check_live_guardrails(request: Any, adapter: SharedPreflightAdapter, live: bool) -> None:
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


def run(
    request: dict[str, Any],
    adapter: SharedPreflightAdapter,
    *,
    live: bool = False,
) -> dict[str, Any]:
    """Evaluate runner prerequisites for each profile before any build call."""

    _check_live_guardrails(request, adapter, live)
    spec = _parse_request(request)
    run_id = spec["run_id"]
    dry_run = spec["dry_run"]
    profiles = spec["profiles"]
    triggers_snapshot = copy.deepcopy(spec["triggers"])

    workspace: dict[str, Any] | None = None
    profile_results: dict[str, dict[str, Any]] = {}
    ready: list[str] = []
    blocked: list[str] = []
    unknown: list[str] = []
    build_calls = 0
    failure_reason: str | None = None
    cleanup_status = "skipped"

    try:
        try:
            raw_workspace = adapter.setup_workspace(run_id)
            workspace = _validate_workspace(raw_workspace, run_id)
        except Exception:
            failure_reason = "adapter_error"
            workspace = None

        if failure_reason is None and workspace is not None:
            port_counts = Counter(
                port
                for req in profiles.values()
                for port in set(req["private_ports"])
            )
            shared_ports = frozenset(port for port, count in port_counts.items() if count > 1)
            for profile_id in sorted(profiles):
                req = profiles[profile_id]
                try:
                    raw_facts = adapter.probe_runner(
                        profile_id,
                        copy.deepcopy(req),
                        copy.deepcopy(workspace),
                    )
                    facts = _validate_facts(raw_facts)
                except Exception:
                    failure_reason = "adapter_error"
                    break

                verdict = _evaluate_profile(req, facts, shared_ports=shared_ports)
                profile_results[profile_id] = verdict
                if verdict["status"] == "ready":
                    ready.append(profile_id)
                elif verdict["status"] == "blocked":
                    blocked.append(profile_id)
                else:
                    unknown.append(profile_id)

                if verdict["status"] == "ready" and not dry_run:
                    try:
                        adapter.run_build(profile_id, copy.deepcopy(workspace))
                    except Exception:
                        failure_reason = "adapter_error"
                        break
                    build_calls += 1
                    verdict["built"] = True
    finally:
        if workspace is not None:
            try:
                closed = adapter.close_workspace(copy.deepcopy(workspace))
                cleanup_status = "ok" if (type(closed) is bool and closed is True) else "failed"
            except Exception:
                cleanup_status = "failed"

    triggers_unchanged = spec["triggers"] == triggers_snapshot

    if failure_reason is not None:
        outcome = "failed"
        reason: str | None = failure_reason
    elif cleanup_status == "failed":
        outcome = "failed"
        reason = "cleanup_failed"
    elif blocked:
        outcome = "blocked"
        reason = "prerequisites_blocked"
    elif unknown:
        outcome = "unknown"
        reason = "prerequisites_unknown"
    else:
        outcome = "ready"
        reason = None

    return {
        "schema": SCHEMA_VERSION,
        "run_id": run_id,
        "dry_run": dry_run,
        "live_execution": "performed" if live else "not_performed",
        "outcome": outcome,
        "reason": reason,
        "exit_code": 0 if outcome == "ready" else 1,
        "ready": ready,
        "blocked": blocked,
        "unknown": unknown,
        "profiles": profile_results,
        "build_calls": build_calls,
        "host_mutations": 0,
        "triggers_unchanged": triggers_unchanged,
        "cleanup": cleanup_status,
    }


def _load_json_file(path: Path) -> Any:
    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key rejected")
            result[key] = value
        return result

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


def _merge_config_files(paths: list[str], *, force_dry_run: bool) -> dict[str, Any]:
    merged_profiles: dict[str, Any] = {}
    run_id: str | None = None
    dry_run: bool | None = None
    triggers: Any = None
    for raw_path in paths:
        payload = _load_json_file(Path(raw_path))
        spec = _parse_request(payload)
        if run_id is None:
            run_id = spec["run_id"]
        if dry_run is None:
            dry_run = spec["dry_run"]
        if triggers is None and spec["triggers"] is not None:
            triggers = spec["triggers"]
        for profile_id, req in spec["profiles"].items():
            if profile_id in merged_profiles:
                raise ValueError(f"duplicate profile_id across config files: {profile_id}")
            merged_profiles[profile_id] = req
    if not merged_profiles or run_id is None:
        raise ValueError("at least one profile is required")
    request: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "run_id": run_id,
        "dry_run": True if force_dry_run else (dry_run if dry_run is not None else True),
        "profiles": merged_profiles,
    }
    if triggers is not None:
        request["triggers"] = triggers
    return request


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="shared_preflight",
        description="Run shared CI runner preflight checks offline with StaticPreflightAdapter.",
    )
    parser.add_argument("configs", nargs="+", help="One or more schema=1 preflight JSON config files.")
    parser.add_argument("--facts", help="Optional JSON file containing runner facts.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Force dry-run mode (never invoke builds).",
    )
    try:
        args = parser.parse_args(argv)
        request = _merge_config_files(args.configs, force_dry_run=args.dry_run)
        facts: dict[str, Any] = {}
        if args.facts is not None:
            raw_facts = _load_json_file(Path(args.facts))
            facts = _validate_facts(raw_facts)
        adapter = StaticPreflightAdapter(facts)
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
