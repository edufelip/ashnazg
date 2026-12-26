"""Review-gated zero-configuration developer workflows.

The module is intentionally stdlib-only. ``init_project`` reads a checkout and
emits proposals; it never starts a package manager, device, test runner, or
network process. ``test_project`` and ``watch_project`` accept only a config
with ``reviewed: true`` and execute argv arrays without a shell. Watch mode
delegates edit selection and source-staleness checks to the existing edit
runner, then records an explicit Fast Refresh/full-fallback decision.
"""

from __future__ import annotations

import argparse
from collections import deque
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from .output import require_new_path, write_json_new
import threading
import time
from typing import Any, Iterable

from scripts import edit_runner
from scripts.ci_emulator import process_group_exists, terminate_process_group
from scripts.experience import project_profile
from scripts.experience.credential_text import withhold_lines
from scripts.experience.replay import contains_credential_literal


SCHEMA_VERSION = 1
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_ENTRIES = 2_000
MAX_OUTPUT_TAIL = 2_000
MAX_CAPTURE_BYTES = MAX_OUTPUT_TAIL * 4
MAX_TIMEOUT_SECONDS = 600
SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "build", "dist", "target", "out", ".gradle", "Pods",
             ".venv", "venv", ".cache", ".pytest_cache", "__pycache__", ".next", "artifacts"}
FORBIDDEN_EXECUTABLES = {"sh", "bash", "zsh", "fish", "dash", "ksh", "cmd", "powershell", "pwsh"}
PACKAGE_MANAGERS = (("package-lock.json", "npm"), ("yarn.lock", "yarn"),
                    ("pnpm-lock.yaml", "pnpm"), ("bun.lock", "bun"))
CONFIG_KEYS = {"schema", "root", "reviewed", "project_profile", "discovery", "runtime_suggestions",
               "commands", "watch"}
CONFIG_REQUIRED = {"schema", "root", "reviewed", "commands", "watch"}
COMMAND_KEYS = {"test", "build"}
WATCH_KEYS = {"workspace_id", "run_id", "source_roots", "ignore_paths", "ignore_names", "layout",
              "first_generation", "build_covers", "refresh", "build", "full", "test", "poll_ms", "quiet_ms",
              "max_seconds", "stop_when_settled", "simulation"}


class DeveloperWorkflowError(ValueError):
    """The user-provided workflow request is invalid or not approved."""


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _sha(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _regular(path: Path, *, label: str) -> Path:
    if path.is_symlink() or not path.is_file():
        raise DeveloperWorkflowError(f"{label} must be a regular file: {path}")
    return path


def _root(path: str | Path) -> Path:
    if not isinstance(path, (str, Path)) or not str(path) or "\0" in str(path):
        raise DeveloperWorkflowError("root must be a non-empty path without NUL")
    value = Path(path).expanduser()
    if value.is_symlink() or not value.is_dir():
        raise DeveloperWorkflowError(f"root must be a real directory: {value}")
    return value.resolve()


def _bounded_files(root: Path) -> Iterable[Path]:
    count = 0
    for current, directories, names in os.walk(root, topdown=True, followlinks=False):
        directories[:] = sorted(name for name in directories
                                if name not in SKIP_DIRS and not name.startswith("."))
        for name in sorted(names):
            path = Path(current) / name
            if path.is_symlink() or not path.is_file():
                continue
            count += 1
            if count > MAX_ENTRIES:
                raise DeveloperWorkflowError(f"project has more than {MAX_ENTRIES} files")
            try:
                if path.stat().st_size <= MAX_FILE_BYTES:
                    yield path
            except OSError:
                continue


def _relative(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _contains_credentials(value: Any) -> bool:
    if isinstance(value, str):
        return contains_credential_literal(value)
    if isinstance(value, dict):
        return any(_contains_credentials(key) or _contains_credentials(item)
                   for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return any(_contains_credentials(item) for item in value)
    return False


def _command(raw: Any, name: str) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) - {"argv", "timeout_seconds"} or "argv" not in raw:
        raise DeveloperWorkflowError(f"{name} must contain argv and optional timeout_seconds")
    argv = raw["argv"]
    if (not isinstance(argv, list) or not argv or
            not all(isinstance(item, str) and item and "\0" not in item for item in argv)):
        raise DeveloperWorkflowError(f"{name}.argv must be a non-empty list of strings")
    executable = Path(argv[0]).name.lower()
    if executable in FORBIDDEN_EXECUTABLES:
        raise DeveloperWorkflowError(f"{name}.argv must not invoke a shell")
    timeout = raw.get("timeout_seconds", 300)
    if type(timeout) is not int or not 1 <= timeout <= MAX_TIMEOUT_SECONDS:
        raise DeveloperWorkflowError(f"{name}.timeout_seconds must be an integer from 1 to {MAX_TIMEOUT_SECONDS}")
    return {"argv": list(argv), "timeout_seconds": timeout}


def _package(root: Path) -> tuple[dict[str, Any], str | None]:
    path = root / "package.json"
    if not path.exists():
        return {}, None
    try:
        value = json.loads(_regular(path, label="package.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {"review": "package_json_unreadable"}, None
    if not isinstance(value, dict):
        return {"review": "package_json_not_object"}, None
    manager = next((name for filename, name in PACKAGE_MANAGERS if (root / filename).is_file()), None)
    return value, manager


def _discover_runners(root: Path, package: dict[str, Any]) -> list[dict[str, Any]]:
    found: dict[str, set[str]] = {"maestro": set(), "detox": set(), "agent-device": set()}
    for path in _bounded_files(root):
        rel = _relative(path, root)
        lower = rel.lower()
        name = path.name.lower()
        if (name.endswith((".yaml", ".yml")) and
                ("maestro" in lower.split("/") or lower.startswith("flows/") or lower.startswith(".maestro/"))):
            found["maestro"].add(rel)
        if (name in {"detoxrc.js", "detoxrc.json", ".detoxrc.js"} or name.endswith(".detox.js") or
                ("detox" in lower.split("/") and name.endswith((".js", ".ts")))):
            found["detox"].add(rel)
        if name.endswith(".ad") or "agent-device" in lower:
            found["agent-device"].add(rel)
    dependencies: dict[str, Any] = {}
    for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        value = package.get(key)
        if isinstance(value, dict):
            dependencies.update(value)
    if "detox" in dependencies:
        found["detox"].add("package.json")
    if any(key in dependencies for key in ("agent-device", "@callstack/agent-device")):
        found["agent-device"].add("package.json")
    rows = []
    for name in sorted(found):
        entries = sorted(found[name])
        if entries:
            rows.append({"name": name, "entries": entries,
                         "command": _runner_command(name, entries),
                         "requires_review": True})
    return rows


def _runner_command(name: str, entries: list[str]) -> list[str]:
    if name == "maestro":
        return ["maestro", "test", entries[0]]
    if name == "detox":
        return ["detox", "test"]
    return ["agent-device", "replay", entries[0]]


def _profile_summary(report: dict[str, Any]) -> dict[str, Any]:
    return {
        "outcome": report.get("outcome"),
        "selection": report.get("selection"),
        "profile": report.get("profile"),
        "application_ids": report.get("application_ids", []),
        "candidates": [{key: row.get(key) for key in ("build", "module", "variant", "application_id",
                                                        "build_args", "test_args", "status", "review")}
                       for row in report.get("candidates", [])],
        "review": report.get("review", []),
        "live_execution": "not_performed",
    }


def _suggestions(root: Path, package: dict[str, Any], manager: str | None,
                 profile: dict[str, Any], runners: list[dict[str, Any]],
                 variant: str | None, module: str | None) -> list[dict[str, Any]]:
    suggestions: list[dict[str, Any]] = []
    if profile.get("profile") is not None:
        selected = profile["profile"]
        if selected.get("test_args"):
            suggestions.append({"kind": "project_test", "argv": selected["test_args"], "requires_review": True})
    else:
        argv = ["python3", "-m", "scripts.experience", "project-profile", str(root)]
        if variant:
            argv += ["--variant", variant]
        if module:
            argv += ["--module", module]
        suggestions.append({"kind": "project_profile_review", "argv": argv, "requires_review": True,
                            "reason": profile.get("selection", {}).get("status", "not_selected")})
    scripts = package.get("scripts") if isinstance(package.get("scripts"), dict) else {}
    for name in sorted(scripts):
        if re.search(r"(?:test|e2e|android|ios)", name, re.IGNORECASE) and isinstance(scripts[name], str):
            suggestions.append({"kind": "package_script", "name": name,
                                "argv": [manager or "npm", "run", name], "requires_review": True})
    suggestions.extend({"kind": f"runner:{row['name']}", "argv": row["command"], "requires_review": True}
                       for row in runners)
    return suggestions


def init_project(root: str | Path, *, variant: str | None = None, module: str | None = None) -> dict[str, Any]:
    """Inspect a checkout and return a reviewable configuration proposal."""
    project_root = _root(root)
    package, manager = _package(project_root)
    profile_report = project_profile.evaluate(project_profile.load_request(project_root, variant=variant, module=module))
    summary = _profile_summary(profile_report)
    runners = _discover_runners(project_root, package)
    discovery = {"package_manager": manager, "runners": runners,
                 "package_scripts": sorted((package.get("scripts") or {}).keys())
                 if isinstance(package.get("scripts"), dict) else []}
    config = {
        "schema": SCHEMA_VERSION,
        "root": str(project_root),
        "reviewed": False,
        "project_profile": summary,
        "discovery": discovery,
        "runtime_suggestions": _suggestions(project_root, package, manager, summary, runners, variant, module),
        "commands": {},
        "watch": {},
    }
    return {"schema": SCHEMA_VERSION, "operation": "init", "config": config,
            "project_profile": summary, "discovery": discovery,
            "runtime_suggestions": config["runtime_suggestions"], "live_execution": "not_performed",
            "external_calls": 0}


def write_receipt(path: str | Path, receipt: dict[str, Any]) -> None:
    write_json_new(path, receipt)


def _blocked(reason: str, config: dict[str, Any]) -> dict[str, Any]:
    return {"schema": SCHEMA_VERSION, "status": "blocked", "reason": reason,
            "operation": "test", "live_execution": "not_performed", "config_sha256": _sha(config)}


def _validate_config(config: Any) -> dict[str, Any]:
    if not isinstance(config, dict):
        raise DeveloperWorkflowError("config must be an object")
    if not all(isinstance(key, str) for key in config):
        raise DeveloperWorkflowError("config keys must be strings")
    unknown = set(config) - CONFIG_KEYS
    missing = CONFIG_REQUIRED - set(config)
    if unknown:
        raise DeveloperWorkflowError(f"config contains unknown keys: {', '.join(sorted(unknown))}")
    if missing:
        raise DeveloperWorkflowError(f"config is missing: {', '.join(sorted(missing))}")
    if type(config.get("schema")) is not int or config.get("schema") != SCHEMA_VERSION:
        raise DeveloperWorkflowError("config schema must be integer 1")
    if _contains_credentials(config):
        raise DeveloperWorkflowError("credential-like text is not allowed in a developer config")
    if not isinstance(config.get("reviewed"), bool):
        raise DeveloperWorkflowError("config.reviewed must be boolean")
    root = _root(config.get("root", ""))
    commands, watch = config.get("commands"), config.get("watch")
    if not isinstance(commands, dict) or set(commands) - COMMAND_KEYS:
        raise DeveloperWorkflowError("config.commands contains an unknown command")
    if not isinstance(watch, dict) or set(watch) - WATCH_KEYS:
        raise DeveloperWorkflowError("config.commands and config.watch must be objects")
    return {**config, "root": str(root)}


class _BoundedCapture:
    """Drain a child pipe while retaining only a small tail."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream
        self._chunks: deque[bytes] = deque()
        self._size = 0
        self.thread = threading.Thread(target=self._read, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def _read(self) -> None:
        try:
            while True:
                chunk = self._stream.read(65536)
                if not chunk:
                    return
                self._chunks.append(chunk)
                self._size += len(chunk)
                while self._size > MAX_CAPTURE_BYTES and self._chunks:
                    removed = self._chunks.popleft()
                    self._size -= len(removed)
        except (OSError, ValueError):
            return

    def text(self) -> str:
        return b"".join(self._chunks).decode("utf-8", "replace")


def _execute(argv: list[str], root: Path, timeout: int) -> dict[str, Any]:
    started = time.monotonic()
    process: subprocess.Popen[bytes] | None = None
    capture: _BoundedCapture | None = None
    timed_out = False
    cleanup_verified = False
    try:
        process = subprocess.Popen(argv, cwd=str(root), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        assert process.stdout is not None
        capture = _BoundedCapture(process.stdout)
        capture.start()
        try:
            returncode = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            terminate_process_group(process, grace_seconds=min(5.0, max(1.0, timeout)))
            returncode = process.returncode
        else:
            # A command that exits while leaving a child in its new process
            # group is not clean; stop only that group before reporting.
            if process_group_exists(process.pid):
                terminate_process_group(process, grace_seconds=1.0)
        cleanup_verified = not process_group_exists(process.pid)
        status = "failed" if timed_out or returncode != 0 or not cleanup_verified else "passed"
        reason = ("timed_out" if timed_out else "process_group_survived" if not cleanup_verified
                  else None if status == "passed" else "command_failed")
        capture.thread.join(2.0)
        output = capture.text() if not capture.thread.is_alive() else ""
    except (OSError, subprocess.SubprocessError) as error:
        output, status, reason, returncode = "", "failed", type(error).__name__, None
        cleanup_verified = process is None or not process_group_exists(process.pid)
    finally:
        if process is not None:
            if process.poll() is None or process_group_exists(process.pid):
                terminate_process_group(process, grace_seconds=1.0)
            if process.stdout is not None and (capture is None or not capture.thread.is_alive()):
                process.stdout.close()
    return {"status": status, "reason": reason, "returncode": returncode,
            "duration_ms": round((time.monotonic() - started) * 1000),
            "output_tail": withhold_lines(output)[-MAX_OUTPUT_TAIL:],
            "process_group_stopped": cleanup_verified}


def _command_metadata(argv: list[str]) -> dict[str, Any]:
    """Expose only non-sensitive command metadata in a receipt/result."""
    return {"executable": Path(argv[0]).name, "argument_count": len(argv),
            "argv_sha256": hashlib.sha256(_canonical(argv)).hexdigest()}


def test_project(config: dict[str, Any], *, receipt_path: str | Path | None = None,
                 dry_run: bool = False, execute: bool = False) -> dict[str, Any]:
    """Run the reviewed first-test command or return a safe plan."""
    if receipt_path is not None:
        require_new_path(Path(receipt_path).expanduser())
    try:
        config = _validate_config(config)
    except DeveloperWorkflowError as error:
        result = {"schema": SCHEMA_VERSION, "status": "blocked", "reason": str(error),
                  "live_execution": "not_performed"}
        if receipt_path is not None:
            write_receipt(receipt_path, result)
        return result
    if config["reviewed"] is not True:
        result = _blocked("review_required", config)
    else:
        raw = config.get("commands", {}).get("test")
        if raw is None:
            result = _blocked("test_command_missing", config)
        else:
            try:
                command = _command(raw, "commands.test")
            except DeveloperWorkflowError as error:
                result = _blocked("unsafe_command" if "shell" in str(error) else str(error), config)
            else:
                result = {"schema": SCHEMA_VERSION, "operation": "test", "command": _command_metadata(command["argv"]),
                          "config_sha256": _sha(config), "root": config["root"],
                          "live_execution": "not_performed" if dry_run or not execute else "performed"}
                if dry_run or not execute:
                    if not dry_run:
                        result.update(status="blocked", reason="execution_approval_required", duration_ms=0,
                                      output_tail="", returncode=None)
                    else:
                        result.update(status="planned", reason="dry_run", duration_ms=0,
                                      output_tail="", returncode=None)
                else:
                    result.update(_execute(command["argv"], Path(config["root"]), command["timeout_seconds"]))
    if receipt_path is not None:
        write_receipt(receipt_path, result)
    return result


def _watch_request(config: dict[str, Any], *, live: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    watch = config.get("watch")
    if not isinstance(watch, dict) or not watch:
        raise DeveloperWorkflowError("watch configuration is missing")
    workspace_id = watch.get("workspace_id", "app")
    source_roots = watch.get("source_roots", ["."])
    if not isinstance(workspace_id, str) or not workspace_id or not isinstance(source_roots, list) or not source_roots:
        raise DeveloperWorkflowError("watch workspace_id and source_roots are required")
    refresh = watch.get("refresh") or watch.get("build")
    test = watch.get("test")
    if refresh is None or test is None:
        raise DeveloperWorkflowError("watch.refresh and watch.test commands are required")
    refresh = _command(refresh, "watch.refresh")
    test = _command(test, "watch.test")
    full = None if watch.get("full") is None else _command(watch["full"], "watch.full")
    spec = {
        "workspace_id": workspace_id,
        "root": config["root"],
        "source_roots": source_roots,
        "ignore_paths": watch.get("ignore_paths", []),
        "ignore_names": watch.get("ignore_names", []),
        "layout": watch.get("layout"),
        "first_generation": watch.get("first_generation", 1),
        "build_covers": watch.get("build_covers", "restart"),
        "build": refresh,
        "test": test,
    }
    request = {"schema": 1, "run_id": watch.get("run_id", "developer-watch"),
               "allow_live_execution": live, "stop_when_settled": bool(watch.get("stop_when_settled", True)),
               "poll_ms": watch.get("poll_ms", 100), "quiet_ms": watch.get("quiet_ms", 200),
               "max_seconds": watch.get("max_seconds", 60), "workspaces": [spec]}
    return request, {**watch, "full_command": full, "test_command": test}


def _source_snapshot(request: dict[str, Any]) -> tuple[str | None, str | None]:
    """Read the same source set as the live edit runner, without starting work."""
    adapter = edit_runner.LocalAdapter()
    try:
        adapter.open(request["workspaces"])
        scan = adapter.scan(request["workspaces"][0]["workspace_id"], fresh=True)
        return edit_runner.sha(edit_runner.encode(scan["files"])), None
    except Exception as error:
        return None, type(error).__name__
    finally:
        try:
            adapter.close()
        except Exception:
            pass


def watch_project(config: dict[str, Any], *, dry_run: bool = False, live: bool = False,
                  receipt_path: str | Path | None = None, execute: bool = False) -> dict[str, Any]:
    """Run the existing edit runner against an approved simulation or checkout."""
    if receipt_path is not None:
        require_new_path(Path(receipt_path).expanduser())
    try:
        config = _validate_config(config)
        if not config["reviewed"]:
            result = {"schema": SCHEMA_VERSION, "operation": "watch", "status": "blocked",
                      "reason": "review_required", "live_execution": "not_performed"}
            if receipt_path is not None:
                write_receipt(receipt_path, result)
            return result
        if live and not dry_run and not execute:
            result = {"schema": SCHEMA_VERSION, "operation": "watch", "status": "blocked",
                      "reason": "execution_approval_required", "live_execution": "not_performed"}
            if receipt_path is not None:
                write_receipt(receipt_path, result)
            return result
        effective_live = live and not dry_run
        request, watch = _watch_request(config, live=effective_live)
        simulation = watch.get("simulation")
        if effective_live:
            adapter = edit_runner.LocalAdapter()
        else:
            if not isinstance(simulation, dict):
                raise DeveloperWorkflowError("watch simulation is required unless --live is explicit")
            adapter = edit_runner.ScriptedAdapter(simulation)
        report = edit_runner.run(request, adapter, live=effective_live)
        histories = [history for row in report["workspaces"] for history in row["history"]]
        notes = [row["annotation"] for row in report["workspaces"]]
        stale = [history for history in histories if history.get("status") == "stale" or
                 any(step.get("sources_matched") is False for step in history.get("steps", []))]
        stale.extend({"status": "stale", "reason": note.get("reason", "sources_stale"),
                      "steps": note.get("steps", [])}
                     for note in notes
                     if note.get("status") == "stale" or
                     any(step.get("sources_matched") is False for step in note.get("steps", [])))
        modes = [note.get("edit_mode") for note in notes if note.get("edit_mode")]
        for history in histories:
            if history.get("edit_mode"):
                modes.append(history["edit_mode"])
        edit_mode = ("native_rebuild" if "native_rebuild" in modes else "restart" if "restart" in modes
                     else "refresh" if modes else None)
        fallback_failed = False
        if stale:
            full_command = watch.get("full_command")
            fallback = {"mode": "full", "status": "performed" if effective_live else "planned",
                        "reason": stale[0].get("reason", "fast_refresh_stale"),
                        "command": _command_metadata(full_command["argv"]) if full_command else None}
            if effective_live and execute:
                if full_command is None:
                    fallback.update(status="failed", reason="full_command_missing")
                    fallback_failed = True
                else:
                    build_result = _execute(full_command["argv"], Path(config["root"]), full_command["timeout_seconds"])
                    fallback["build"] = build_result
                    expected_sources = [row["annotation"].get("source_sha256")
                                        for row in report["workspaces"] if row["annotation"].get("source_sha256")]
                    expected_source = expected_sources[-1] if expected_sources else None
                    after_build, build_scan_error = _source_snapshot(request)
                    fallback["source_after_build"] = {"sha256": after_build, "error": build_scan_error}
                    recheck_command = watch["test_command"]
                    recheck_result = _execute(recheck_command["argv"], Path(config["root"]),
                                              recheck_command["timeout_seconds"])
                    fallback["recheck"] = {"command": _command_metadata(recheck_command["argv"]),
                                           **recheck_result}
                    after_recheck, recheck_scan_error = _source_snapshot(request)
                    fallback["source_after_recheck"] = {"sha256": after_recheck, "error": recheck_scan_error}
                    proof = (build_result["status"] == "passed" and recheck_result["status"] == "passed"
                             and expected_source is not None and after_build == expected_source
                             and after_recheck == expected_source)
                    fallback["status"] = "passed" if proof else "failed"
                    fallback["reason"] = None if proof else "full_fallback_recheck_failed"
                    fallback_failed = not proof
            fast_refresh = "stale"
        elif edit_mode == "refresh":
            steps = [step for row in report["workspaces"] for step in row["annotation"].get("steps", [])]
            proven = (report["outcome"] == "passed" and bool(steps)
                      and all(step.get("status") == "passed" and step.get("sources_matched") is True
                              for step in steps))
            fallback, fast_refresh = {"mode": "none", "status": "not_needed"}, "passed" if proven else "unknown"
        else:
            fallback, fast_refresh = {"mode": "none", "status": "not_attempted"}, "not_attempted"
        status = "failed" if fallback_failed else "passed" if report["outcome"] == "passed" else "inconclusive"
        result = {"schema": SCHEMA_VERSION, "operation": "watch", "status": status,
                  "reason": "full_fallback_failed" if fallback_failed else report.get("reason"),
                  "edit_mode": edit_mode, "fast_refresh": fast_refresh,
                  "fallback": fallback, "report": report,
                  "config_sha256": _sha(config), "live_execution": report["live_execution"]}
    except DeveloperWorkflowError as error:
        result = {"schema": SCHEMA_VERSION, "operation": "watch", "status": "blocked",
                  "reason": str(error), "live_execution": "not_performed"}
    if receipt_path is not None:
        write_receipt(receipt_path, result)
    return result


def _load(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(_regular(path, label="config").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DeveloperWorkflowError(f"could not read config: {exc}") from exc
    if not isinstance(value, dict):
        raise DeveloperWorkflowError("config must be a JSON object")
    return value


def _print(result: dict[str, Any]) -> None:
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m scripts.workflows",
                                     description="review-gated zero-configuration developer workflows")
    sub = parser.add_subparsers(dest="verb", required=True)
    init = sub.add_parser("init", help="inspect a checkout and create a reviewable proposal")
    init.add_argument("root", type=Path)
    init.add_argument("--variant")
    init.add_argument("--module")
    init.add_argument("--out", type=Path)
    test = sub.add_parser("test", help="run the reviewed first-test command")
    test.add_argument("config", type=Path)
    test.add_argument("--receipt", type=Path)
    test.add_argument("--dry-run", action="store_true")
    test.add_argument("--execute", action="store_true", help="approve execution of the reviewed argv")
    watch = sub.add_parser("watch", help="watch approved edits with Fast Refresh fallback evidence")
    watch.add_argument("config", type=Path)
    watch.add_argument("--receipt", type=Path)
    watch.add_argument("--dry-run", action="store_true")
    watch.add_argument("--live", action="store_true", help="run the reviewed LocalAdapter commands")
    watch.add_argument("--execute", action="store_true", help="approve live execution of the reviewed argv")
    args = parser.parse_args(argv)
    try:
        if args.verb == "init":
            result = init_project(args.root, variant=args.variant, module=args.module)
            if args.out is not None:
                write_json_new(args.out, result["config"])
            _print(result)
            return 0
        config = _load(args.config)
        if args.verb == "test":
            result = test_project(config, receipt_path=args.receipt, dry_run=args.dry_run, execute=args.execute)
        else:
            result = watch_project(config, receipt_path=args.receipt, dry_run=args.dry_run, live=args.live,
                                   execute=args.execute)
        _print(result)
        return 0 if result.get("status") in {"passed", "planned"} else 1 if result.get("status") == "failed" else 2
    except (DeveloperWorkflowError, OSError, ValueError, TypeError, KeyError) as error:
        print(json.dumps({"schema": SCHEMA_VERSION, "error": str(error)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
