"""Run one small check for the newest saved edit and keep late results apart (D08).

``run`` holds the rules. Reading files, starting commands and waiting stay behind
``EditRunnerAdapter``, so importing this module does no work. ``LocalAdapter`` is
the real one and needs both ``live=True`` and ``allow_live_execution``.
"""

from __future__ import annotations

import argparse
from collections import deque
import contextlib
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import select
import signal
import stat
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Protocol

from .ci_emulator import process_group_exists, terminate_process_group
from .experience import edit_plan
from .experience.contracts import identifier, is_relative_path, write_json_atomic
from .experience.credential_text import withhold_lines
from .experience.replay import contains_credential_literal
from .suite_io import MIB, decode, encode, read, sha

SCHEMA_VERSION = 1
MAX_WORKSPACES = 16
MAX_ENTRIES = 20_000
MAX_FILE_BYTES = 16 * MIB
MAX_TOTAL_BYTES = 512 * MIB
MAX_HISTORY = 200
MAX_LISTED = 50
MAX_OUTPUT_TAIL = 2_000
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)  # SIGHUP: the terminal was closed.
MAX_DISTURBED_RUNS = 4  # Commands in a row whose sources changed. One more is tried after a pause.
STEPS = ("build", "test")

_REQUEST_KEYS = {"schema", "run_id", "allow_live_execution", "poll_ms", "quiet_ms", "max_seconds",
                 "stop_when_settled", "workspaces"}
_WORKSPACE_KEYS = {"workspace_id", "root", "source_roots", "ignore_paths", "ignore_names", "layout",
                   "first_generation", "build_covers", "build", "test"}
_SETTLED = ("passed", "failed", "inconclusive")


class ScanError(Exception):
    """The sources cannot be read completely, so nothing about them is known."""

    def __init__(self, reason: str, path: str | None = None) -> None:
        super().__init__(reason)
        self.reason, self.path = reason, path


class StartError(Exception):
    """The supplied command could not be started."""


class EditRunnerAdapter(Protocol):
    offline_only: bool

    def open(self, workspaces: list[dict[str, Any]]) -> None: ...
    def now(self) -> float: ...
    def scan(self, workspace_id: str, *, fresh: bool = False) -> dict[str, Any]: ...
    def start(self, workspace_id: str, generation: int, step: str, argv: list[str]) -> None: ...
    def collect(self) -> list[dict[str, Any]]: ...
    def stop(self, workspace_id: str, generation: int, step: str) -> dict[str, Any]: ...
    def publish(self, annotation: dict[str, Any]) -> None: ...
    def wait(self, seconds: float) -> bool: ...
    def close(self) -> dict[str, Any]: ...


# Request ---------------------------------------------------------------------

def check_object(value: Any, allowed: set[str], required: set[str], name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object")
    if value.keys() - allowed:
        raise ValueError(f"{name} contains unknown keys: {', '.join(sorted(map(str, value.keys() - allowed)))}")
    if required - value.keys():
        raise ValueError(f"{name} is missing: {', '.join(sorted(required - value.keys()))}")
    return value


def check_integer(value: Any, name: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer from {low} to {high}")
    return value


def check_boolean(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be boolean")
    return value


def _paths(value: Any, name: str, *, required: bool = False) -> list[str]:
    if not isinstance(value, list) or len(value) > 64 or (required and not value):
        raise ValueError(f"{name} must be a list of up to 64 relative paths")
    if not all(is_relative_path(item) and "\0" not in item for item in value):
        raise ValueError(f"{name} must contain relative paths inside the workspace")
    return sorted({str(PurePosixPath(item)) for item in value})


def _inside(path: str, root: str) -> bool:
    return root == "." or path == root or path.startswith(root.rstrip("/") + "/")


def check_argv(value: Any, name: str) -> list[str]:
    if (not isinstance(value, list) or not 1 <= len(value) <= 128
            or not all(isinstance(item, str) and len(item) <= 4096 and "\0" not in item for item in value)
            or not value[0]):
        raise ValueError(f"{name} must be a list of arguments, not a shell string")
    return list(value)


def _command(value: Any, name: str) -> dict[str, Any]:
    value = check_object(value, {"argv", "timeout_seconds"}, {"argv"}, name)
    return {"argv": check_argv(value["argv"], f"{name}.argv"),
            "timeout_seconds": check_integer(value.get("timeout_seconds", 600), f"{name}.timeout_seconds", 1, 86_400)}


def _parse_workspace(raw: Any, name: str) -> dict[str, Any]:
    raw = check_object(raw, _WORKSPACE_KEYS, {"workspace_id", "root", "source_roots", "build_covers", *STEPS}, name)
    root = raw["root"]
    if not isinstance(root, str) or "\0" in root or not os.path.isabs(root) or os.path.normpath(root) != root:
        raise ValueError(f"{name}.root must be a normal absolute path")
    if raw["build_covers"] not in edit_plan.MODES:
        raise ValueError(f"{name}.build_covers must be one of: {', '.join(edit_plan.MODES)}")
    names = raw.get("ignore_names", [])
    if not isinstance(names, list) or len(names) > 64 or not all(
            isinstance(item, str) and item not in ("", ".", "..") and not set(item) & set("/\0") for item in names):
        raise ValueError(f"{name}.ignore_names must be a list of up to 64 plain file or directory names")
    spec = {
        "workspace_id": identifier(raw["workspace_id"]), "root": root,
        "source_roots": _paths(raw["source_roots"], f"{name}.source_roots", required=True),
        "ignore_paths": _paths(raw.get("ignore_paths", []), f"{name}.ignore_paths"),
        "ignore_names": sorted(set(names)),
        "layout": raw.get("layout"),
        "first_generation": check_integer(raw.get("first_generation", 1), f"{name}.first_generation", 1, 10**9),
        "build_covers": raw["build_covers"],
        **{step: _command(raw[step], f"{name}.{step}") for step in STEPS},
    }
    if any(_inside(source, ignored) for source in spec["source_roots"] for ignored in spec["ignore_paths"]):
        raise ValueError(f"{name}.ignore_paths hides a whole source root")
    edit_plan.evaluate(_plan_request([], spec["layout"]))  # Reject a bad layout before any work.
    return spec


def _parse_request(request: Any) -> dict[str, Any]:
    if contains_credential_literal(request):
        raise ValueError("credential-like text is not allowed in an edit-runner request")
    raw = check_object(request, _REQUEST_KEYS, {"schema", "run_id", "workspaces"}, "request")
    if type(raw["schema"]) is not int or raw["schema"] != SCHEMA_VERSION:
        raise ValueError("request schema must be integer 1")
    rows = raw["workspaces"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_WORKSPACES:
        raise ValueError(f"workspaces must list 1 to {MAX_WORKSPACES} entries")
    workspaces = [_parse_workspace(row, f"workspaces[{index}]") for index, row in enumerate(rows)]
    if len({row["workspace_id"] for row in workspaces}) != len(workspaces):
        raise ValueError("workspace_id values must be unique")
    watched = [(index, os.path.normpath(os.path.join(row["root"], source)))
               for index, row in enumerate(workspaces) for source in row["source_roots"]]
    if any(a != b and _inside(left, right) for a, left in watched for b, right in watched):
        raise ValueError("two workspaces may not watch the same sources")
    return {
        "run_id": identifier(raw["run_id"]),
        "allow_live_execution": check_boolean(raw.get("allow_live_execution", False), "allow_live_execution"),
        "stop_when_settled": check_boolean(raw.get("stop_when_settled", False), "stop_when_settled"),
        "poll": check_integer(raw.get("poll_ms", 250), "poll_ms", 10, 10_000) / 1000,
        "quiet": check_integer(raw.get("quiet_ms", 300), "quiet_ms", 0, 60_000) / 1000,
        "max_seconds": check_integer(raw.get("max_seconds", 28_800), "max_seconds", 1, 86_400),
        "workspaces": workspaces,
    }


# State -----------------------------------------------------------------------

def _plan_request(changed: list[dict[str, str]], layout: Any) -> dict[str, Any]:
    return {"schema": 1, "changed": changed, **({} if layout is None else {"layout": layout})}


def _diff(old: dict[str, str], new: dict[str, str]) -> dict[str, str]:
    return {path: "deleted" if path not in new else "added" if path not in old else "modified"
            for path in sorted(old.keys() | new.keys()) if old.get(path) != new.get(path)}


@dataclass(eq=False)
class _Generation:
    number: int
    trigger: str
    files: dict[str, str]
    changed: dict[str, str]
    edit_mode: str | None = None
    edit_reasons: list[str] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)
    status: str | None = None
    reason: str | None = None

    def settle(self, status: str, reason: str | None) -> None:
        self.status, self.reason = status, reason

    def describe(self) -> dict[str, Any]:
        rows = [{"path": path, "change_type": kind} for path, kind in self.changed.items()]
        return {"trigger": self.trigger, "source_sha256": sha(encode(self.files)), "edit_mode": self.edit_mode,
                "edit_reasons": list(self.edit_reasons), "changed_count": len(rows), "changed": rows[:MAX_LISTED],
                "steps": [dict(step) for step in self.steps]}


@dataclass(eq=False)
class _Flight:
    generation: _Generation
    step: str
    stamp: str
    started: float
    deadline: float
    disturbed: bool = False  # The sources were seen to differ, or could not be read, at least once.


class _Workspace:
    """The state of one workspace. Its annotation is always derived, never patched by a result."""

    def __init__(self, spec: dict[str, Any], quiet: float) -> None:
        self.spec, self.quiet, self.id = spec, quiet, spec["workspace_id"]
        self.built: dict[str, str] = {}       # Sources of the last verified build. Assumed at the start.
        self.unproven: dict[str, str] = {}    # Edits given to a build that was never verified.
        self.seen: dict[str, str] | None = None
        self.stamp = ""
        self.unwatched: list[str] = []
        self.moved_at: float | None = None    # Set while a burst of saves is still settling.
        self.blind: ScanError | None = None
        self.current: _Generation | None = None
        self.next_number = spec["first_generation"]
        self.flight: _Flight | None = None
        self.disturbed_runs = 0
        self.changed_at = self.last_run = 0.0  # When the sources last moved, and how long the last command took.
        self.history: deque[dict[str, Any]] = deque(maxlen=MAX_HISTORY)
        self.archived = 0
        self.published: dict[str, Any] | None = None

    def archive(self, generation: _Generation) -> None:
        self.archived += 1
        self.history.append({"generation": generation.number, "status": generation.status,
                             "reason": generation.reason, **generation.describe()})

    def observe(self, adapter: EditRunnerAdapter, *, fresh: bool = False) -> bool:
        now, flight = adapter.now(), self.flight
        try:
            scan = _checked_scan(adapter.scan(self.id, fresh=fresh))
        except ScanError as error:
            self.blind = error
            if flight is not None:
                flight.disturbed = True
            return False
        if flight is not None and (scan["stamp"], scan["files"]) != (flight.stamp, flight.generation.files):
            flight.disturbed = True  # Stays set when the content comes back, because the command may have read it.
        if scan["stamp"] != self.stamp or scan["files"] != self.seen:
            self.changed_at = now
        self.blind, self.stamp, self.unwatched = None, scan["stamp"], scan["unwatched"]
        if self.seen is None:
            self.built = self.seen = scan["files"]
        if scan["files"] != self.seen:
            self.seen, self.moved_at = scan["files"], now
        if self.moved_at is not None and now - self.moved_at >= self.quiet:
            self.moved_at = None
            self._capture()
        return True

    def _capture(self) -> None:
        """End a burst. The newest content becomes the only generation that can still be current."""
        old = self.current
        stale = old is not None and old.status == "stale"
        if self.seen == (old.files if old else self.built) and not stale:
            return
        if old is not None and (self.flight is None or self.flight.generation is not old):
            if old.status is None:
                old.settle("superseded", "newer_save")
            self.archive(old)
        if old is None or old.status in _SETTLED:
            self.disturbed_runs = 0  # This save came after a result, so no command of ours caused it.
        files = dict(self.seen or {})
        changed = {**self.unproven, **_diff(self.built, files)}
        self.current = new = _Generation(self.next_number, "rewritten_sources" if stale and files == old.files
                                         else "save", files, dict(sorted(changed.items())))
        self.next_number += 1
        try:
            plan = edit_plan.evaluate(_plan_request(
                [{"path": path, "change_type": kind} for path, kind in new.changed.items()], self.spec["layout"]))
        except ValueError:
            new.settle("inconclusive", "edit_plan_rejected")
            return
        new.edit_mode, new.edit_reasons = plan["mode"], plan["invalidation_reasons"]
        if edit_plan.MODES.index(plan["mode"]) > edit_plan.MODES.index(self.spec["build_covers"]):
            new.settle("inconclusive", f"edit_needs_{plan['mode']}")

    def start_next(self, adapter: EditRunnerAdapter) -> None:
        new, now = self.current, adapter.now()
        if self.flight or self.blind or self.moved_at is not None or new is None or new.status is not None:
            return
        if not new.steps and self.disturbed_runs > MAX_DISTURBED_RUNS:
            new.settle("inconclusive", "sources_changed_during_every_run")
            return
        if not new.steps and self.disturbed_runs == MAX_DISTURBED_RUNS and now - self.changed_at < self.last_run:
            return  # Someone who keeps saving gets a pause. A command that changes its own sources does not need one.
        step = STEPS[len(new.steps)]
        command = self.spec[step]
        self.flight = _Flight(new, step, self.stamp, now, now + command["timeout_seconds"])
        try:
            adapter.start(self.id, new.number, step, list(command["argv"]))
        except StartError:
            self.flight = None
            new.settle("inconclusive", f"{step}_not_started")

    def receive(self, receipt: dict[str, Any], adapter: EditRunnerAdapter, polled: float,
                *, timed_out: bool = False) -> None:
        """Attach one command result. *polled* is when the command was found to have ended."""
        flight, step = self.flight, receipt["step"]
        status, reason = _verdict(receipt, timed_out)
        if flight is None or (flight.generation.number, flight.step) != (receipt["generation"], step):
            if not self.spec["first_generation"] <= receipt["generation"] < self.next_number:
                raise ValueError("receipt for a generation that never existed")
            self.archived += 1
            self.history.append({"generation": receipt["generation"], "status": "late", "step": step,
                                 "late_outcome": status, "reason": "receipt_after_run_ended"})
            return
        run_ = flight.generation
        # The marker: what was built or tested must be on disk now, and must have been there the whole time.
        readable = self.observe(adapter, fresh=True)
        matched = not flight.disturbed
        self.flight, self.last_run = None, polled - flight.started
        self.disturbed_runs += not matched
        run_.steps.append({
            "step": step, "status": status, "reason": reason, "exit_code": receipt["exit_code"],
            "duration_ms": round(self.last_run * 1000), "sources_matched": matched if readable else None,
            "leftover_processes_stopped": receipt["leftovers"],
            **({} if status == "passed" else {"output_tail": receipt["output_tail"]}),
        })
        superseded = self.current is not run_
        if step == "build":
            if matched and status == "passed" and not superseded:
                self.built, self.unproven = run_.files, {}
            else:
                self.unproven.update(run_.changed)
        if superseded:
            run_.settle("superseded", "newer_save")
            self.archive(run_)
        elif not matched:
            cause = "unreadable_after" if not readable else "changed_during" if self.seen != run_.files else "rewritten_during"
            run_.settle("stale", f"sources_{cause}_{step}")
            if self.moved_at is None:
                self.moved_at = adapter.now()  # Nothing new to wait for, so plan the next run here.
        elif status != "passed" or step == STEPS[-1]:
            run_.settle(status, reason)

    def tick(self, adapter: EditRunnerAdapter, polled: float, receipts: list[dict[str, Any]]) -> None:
        """Handle one poll. Stopping leftovers can take seconds, so only limits and durations use *polled*."""
        self.observe(adapter)
        for receipt in receipts:
            self.receive(receipt, adapter, polled)
        flight = self.flight
        if flight is not None and polled >= flight.deadline:
            receipt = _checked_receipt(adapter.stop(self.id, flight.generation.number, flight.step))
            self.receive(receipt, adapter, polled, timed_out=True)
        self.start_next(adapter)

    def cancel(self) -> None:
        if self.flight is not None:
            run_, self.flight = self.flight.generation, None
            run_.steps.append({"step": STEPS[len(run_.steps)], "status": "canceled", "reason": "runner_stopped"})
            if run_ is not self.current:
                run_.settle("superseded", "newer_save")
                self.archive(run_)

    @property
    def settled(self) -> bool:
        return self.annotation(True)["status"] in _SETTLED and self.flight is None and self.blind is None

    def annotation(self, watching: bool) -> dict[str, Any]:
        new = self.current
        number, phase, status, reason = new.number if new else None, "watching", "idle", None
        if self.blind is not None:
            status, reason = "inconclusive", self.blind.reason
        elif self.moved_at is not None:
            number, status, phase, new = self.next_number, "pending", "settling", None
        elif new is not None and new.status is None:
            status = "pending"
            phase = self.flight.step if self.flight and self.flight.generation is new else "queued"
        elif new is not None:
            status, reason, phase = str(new.status), new.reason, "done"
        return {"schema": SCHEMA_VERSION, "workspace_id": self.id, "generation": number, "status": status,
                "phase": phase, "reason": reason, "watching": watching,
                **({"unreadable_path": self.blind.path} if self.blind else {}),
                "unwatched_count": len(self.unwatched), "unwatched": self.unwatched[:MAX_LISTED],
                **(new.describe() if new else {})}


def _verdict(receipt: dict[str, Any], timed_out: bool) -> tuple[str, str | None]:
    step, code = receipt["step"], receipt["exit_code"]
    if timed_out:
        return "failed", f"{step}_timed_out"
    if not receipt["stopped"]:
        return "inconclusive", f"{step}_processes_survived"
    if code is None or code < 0:
        return "inconclusive", f"{step}_killed_by_signal"
    return ("passed", None) if code == 0 else ("failed", f"{step}_failed")


def _checked_scan(raw: Any) -> dict[str, Any]:
    if (not isinstance(raw, dict) or raw.keys() != {"files", "stamp", "unwatched"} or not isinstance(raw["files"], dict)
            or not isinstance(raw["stamp"], str) or not isinstance(raw["unwatched"], list)):
        raise ValueError("adapter returned an invalid scan")
    return raw


def _checked_receipt(raw: Any) -> dict[str, Any]:
    keys = {"workspace_id", "generation", "step", "exit_code", "leftovers", "stopped", "output_tail"}
    if (not isinstance(raw, dict) or raw.keys() != keys or type(raw["generation"]) is not int
            or raw["step"] not in STEPS or type(raw["exit_code"]) not in (int, type(None))
            or type(raw["leftovers"]) is not bool or type(raw["stopped"]) is not bool):
        raise ValueError("adapter returned an invalid receipt")
    return raw


def run(request: dict[str, Any], adapter: EditRunnerAdapter, *, live: bool = False) -> dict[str, Any]:
    """Watch until told to stop and return the final annotation and history of every workspace."""

    if type(live) is not bool:
        raise ValueError("live must be boolean")
    offline = getattr(adapter, "offline_only", False) is True
    if live is offline:
        raise ValueError("offline adapter rejected when live=True" if live else "live adapter rejected when live=False")
    spec = _parse_request(request)
    if live and not spec["allow_live_execution"]:
        raise ValueError("live execution requires allow_live_execution=true in the request")

    workspaces = {row["workspace_id"]: _Workspace(row, spec["quiet"]) for row in spec["workspaces"]}
    stop_reason, error_type, started = "adapter_error", None, False
    cleanup: dict[str, Any] = {"verified": False, "detached_children": "not_checked"}

    def publish(watching: bool) -> None:
        for row in workspaces.values():
            note = row.annotation(watching)
            if note != row.published:
                adapter.publish(note)
                row.published = note

    try:
        adapter.open([dict(row) for row in spec["workspaces"]])
        deadline = adapter.now() + spec["max_seconds"]
        while True:
            polled = adapter.now()
            receipts = [_checked_receipt(row) for row in adapter.collect()]
            if any(row["workspace_id"] not in workspaces for row in receipts):
                raise ValueError("receipt for an unknown workspace")
            for name, row in workspaces.items():
                row.tick(adapter, polled, [item for item in receipts if item["workspace_id"] == name])
            started = started or any(row.flight is not None for row in workspaces.values())
            publish(True)
            if spec["stop_when_settled"] and all(row.settled for row in workspaces.values()):
                stop_reason = "settled"
            elif polled >= deadline:
                stop_reason = "max_seconds"
            elif not adapter.wait(spec["poll"]):
                stop_reason = "stop_requested"
            else:
                continue
            break
        for row in workspaces.values():
            row.observe(adapter)  # A save since the last poll must not leave an older pass standing.
    except Exception as error:
        error_type = type(error).__name__
    finally:
        for row in workspaces.values():
            row.cancel()
        try:
            cleanup = dict(adapter.close())
            publish(False)
        except Exception as error:
            error_type = error_type or type(error).__name__

    rows = []
    for row in workspaces.values():
        note = row.annotation(False)
        rows.append({"workspace_id": row.id, "current": note["generation"], "status": note["status"],
                     "annotation": note, "history": list(row.history),
                     "history_dropped": row.archived - len(row.history)})
    outcome, reason = _outcome([row["annotation"] for row in rows], error_type, cleanup.get("verified") is True)
    return {
        "schema": SCHEMA_VERSION, "run_id": spec["run_id"], "outcome": outcome, "reason": reason,
        "stop_reason": stop_reason, **({"error_type": error_type} if error_type else {}),
        "live_execution": "performed" if live and started else "not_performed",
        "execution_mode": "live_adapter" if live else "synthetic_adapter",
        "baseline": "sources_at_start_assumed_built",
        "cleanup_verified": cleanup.get("verified") is True, "cleanup": cleanup, "workspaces": rows,
    }


def _outcome(notes: list[dict[str, Any]], error_type: str | None, clean: bool) -> tuple[str, str | None]:
    failed = next((note for note in notes if note["status"] == "failed"), None)
    if failed is not None:
        return "failed", failed["reason"]
    if error_type is not None:
        return "inconclusive", "adapter_error"
    if not clean:
        return "inconclusive", "cleanup_failed"
    for note in notes:
        if note["status"] != "passed":
            return "inconclusive", {"pending": "pending_at_exit", "idle": "no_save_observed"}.get(
                note["status"], note["reason"])
    return "passed", None


# Offline adapter ---------------------------------------------------------------

class ScriptedAdapter:
    """Replays saves and command results on a virtual clock and records every call."""

    offline_only = True

    def __init__(self, simulation: dict[str, Any]) -> None:
        raw = check_object(simulation, {"files", "events", "commands", "end_ms"}, {"files", "events", "end_ms"}, "simulation")
        self._files = {name: dict(files) for name, files in raw["files"].items()}
        self._events = deque(sorted(raw["events"], key=lambda event: event["at_ms"]))
        self._commands = {(row["workspace_id"], row["generation"], row["step"]): row for row in raw.get("commands", [])}
        self._end = check_integer(raw["end_ms"], "simulation.end_ms", 0, 86_400_000)
        self._clock = 0
        self._running: dict[tuple[str, int, str], int | None] = {}
        self._touches = dict.fromkeys(self._files, 0)
        self._late: list[dict[str, Any]] = []
        self.calls: list[tuple[Any, ...]] = []
        self.annotations: list[dict[str, Any]] = []

    @staticmethod
    def _receipt(key: tuple[str, int, str], exit_code: int | None) -> dict[str, Any]:
        return {"workspace_id": key[0], "generation": key[1], "step": key[2], "exit_code": exit_code,
                "leftovers": False, "stopped": True, "output_tail": ""}

    def _advance(self) -> None:
        while self._events and self._events[0]["at_ms"] <= self._clock:
            event = self._events.popleft()
            name = event["workspace_id"]
            if "receipt" in event:
                row = event["receipt"]
                self._late.append(self._receipt((name, row["generation"], row["step"]), row["exit_code"]))
                continue
            self.touch(name)
            for path, content in event["save"].items():
                if content is None:
                    self._files[name].pop(path, None)
                else:
                    self._files[name][path] = content

    def touch(self, workspace_id: str) -> None:
        self._touches[workspace_id] += 1

    def open(self, workspaces: list[dict[str, Any]]) -> None:
        self.calls.append(("open", tuple(row["workspace_id"] for row in workspaces)))

    def now(self) -> float:
        return self._clock / 1000

    def scan(self, workspace_id: str, *, fresh: bool = False) -> dict[str, Any]:
        self._advance()
        return {"files": {path: sha(text.encode()) for path, text in self._files[workspace_id].items()},
                "stamp": str(self._touches[workspace_id]), "unwatched": []}

    def start(self, workspace_id: str, generation: int, step: str, argv: list[str]) -> None:
        self.calls.append(("start", workspace_id, generation, step, tuple(argv)))
        key = (workspace_id, generation, step)
        row = self._commands.get(key)
        self._running[key] = None if row is None else self._clock + row["duration_ms"]

    def collect(self) -> list[dict[str, Any]]:
        self._advance()
        done = [key for key, end in self._running.items() if end is not None and end <= self._clock]
        for key in done:
            del self._running[key]
        late, self._late = self._late, []
        return [self._receipt(key, self._commands[key]["exit_code"]) for key in done] + late

    def stop(self, workspace_id: str, generation: int, step: str) -> dict[str, Any]:
        self.calls.append(("stop", workspace_id, generation, step))
        self._running.pop((workspace_id, generation, step), None)
        return self._receipt((workspace_id, generation, step), None)

    def publish(self, annotation: dict[str, Any]) -> None:
        self.annotations.append(annotation)

    def wait(self, seconds: float) -> bool:
        self._clock += round(seconds * 1000)
        return self._clock <= self._end

    def close(self) -> dict[str, Any]:
        self.calls.append(("close",))
        self._running.clear()
        return {"verified": True, "detached_children": "none"}


# Real adapter ------------------------------------------------------------------

_TAG = "ASHNAZG_RUN_TAG"
_PROC = Path("/proc")
# Control characters and terminal commands, such as a reset of the colors or a new window title. They show nothing.
_INVISIBLE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\](?:R|[^\x07\x1b]*(?:\x07|\x1b\\))|[()][ -~]|[ -~])|[\x00-\x1f\x7f]")


class _Child:
    def __init__(self, argv: list[str], root: str, extra: dict[str, str]) -> None:
        self.process = subprocess.Popen(argv, cwd=root, env={**os.environ, **extra}, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        self.tail = b""
        self.reader = threading.Thread(target=self._drain, daemon=True)
        self.reader.start()

    def _drain(self) -> None:
        assert self.process.stdout is not None
        with self.process.stdout as stream:
            while data := stream.read1(65536):
                self.tail = (self.tail + data)[-4 * MAX_OUTPUT_TAIL:]

    def output(self) -> str:
        self.reader.join(0.2)
        text = self.tail.decode("utf-8", "replace")
        if len(self.tail) >= 4 * MAX_OUTPUT_TAIL:  # The first line may be the end of one that names a password.
            text = text.partition("\n")[2]
            blank = not _INVISIBLE.sub("", text).strip()
            text = "[withheld: one line that is too long to check]" if blank else text
        return withhold_lines(text)[-MAX_OUTPUT_TAIL:]


def group_alive(pgid: int) -> bool:
    """Whether a group still has a running member. Dead ones waiting for init do not count."""
    if not process_group_exists(pgid) or not _PROC.is_dir():
        return process_group_exists(pgid)
    for entry in _PROC.iterdir():
        if entry.name.isdigit():
            try:
                state, _, group = (entry / "stat").read_text(errors="replace").rpartition(")")[2].split()[:3]
            except (OSError, ValueError):
                continue
            if int(group) == pgid and state not in "ZX":
                return True
    return False


def poll_until(done: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not done():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


class DetachedChildren:
    """Finds children that left their process group by a tag in their environment. Linux only."""

    supported = (_PROC / "self/environ").exists() and hasattr(os, "pidfd_open")

    def __init__(self) -> None:
        self._tag = secrets.token_hex(16)
        self.environment = {_TAG: self._tag}

    def _tagged(self, pid: int) -> bool:
        try:
            return f"{_TAG}={self._tag}".encode() in (_PROC / str(pid) / "environ").read_bytes().split(b"\0")
        except OSError:
            return False

    def _found(self) -> list[int]:
        return [int(entry.name) for entry in _PROC.iterdir() if entry.name.isdigit() and self._tagged(int(entry.name))]

    def stop(self, grace: float) -> str:
        if not self.supported:
            return "not_checked"
        if not self._found():
            return "none"
        for number in (signal.SIGTERM, signal.SIGKILL):
            for pid in self._found():
                try:
                    handle = os.pidfd_open(pid)  # Pins the process, so the ID cannot be reused under us.
                except OSError:
                    continue
                try:
                    if self._tagged(pid):
                        signal.pidfd_send_signal(handle, number)
                except ProcessLookupError:
                    pass
                finally:
                    os.close(handle)
            if poll_until(lambda: not self._found(), grace):
                return "stopped"
        return "survived"


class LocalAdapter:
    """Polls local files and runs the supplied commands, each in its own process group."""

    offline_only = False

    def __init__(self, *, annotations: Path | None = None, grace_seconds: float = 3.0,
                 on_publish: Callable[[dict[str, Any]], None] | None = None) -> None:
        self._annotations, self._grace, self._on_publish = annotations, grace_seconds, on_publish
        self._workspaces: dict[str, dict[str, Any]] = {}
        self._children: dict[tuple[str, int, str], _Child] = {}
        self._survivors: list[_Child] = []
        self._hashes: dict[str, tuple[tuple[int, ...], str]] = {}
        self._detached = DetachedChildren()
        self._stopping = False
        self._wake: tuple[int, int] | None = None

    def open(self, workspaces: list[dict[str, Any]]) -> None:
        self._wake = os.pipe()
        self._workspaces = {row["workspace_id"]: row for row in workspaces}

    def request_stop(self, *_: Any) -> None:
        """End the run at the next wait. Safe to call from a signal handler or another thread."""
        self._stopping = True
        if self._wake is not None:
            os.write(self._wake[1], b"x")

    def now(self) -> float:
        return time.monotonic()

    def wait(self, seconds: float) -> bool:
        assert self._wake is not None
        if not self._stopping:
            select.select([self._wake[0]], [], [], seconds)
        return not self._stopping

    def scan(self, workspace_id: str, *, fresh: bool = False) -> dict[str, Any]:
        spec = self._workspaces[workspace_id]
        files: dict[str, str] = {}
        stamps: list[tuple[Any, ...]] = []
        unwatched: list[str] = []
        pending = list(spec["source_roots"])
        for source in pending:
            path = os.path.normpath(os.path.join(spec["root"], source))
            if not os.path.lexists(path):
                raise ScanError("source_root_missing", source)
            if os.path.realpath(path) != path:
                raise ScanError("source_root_is_a_link", source)
        total = entries = 0
        try:
            while pending:
                relative = pending.pop()
                relative.encode()
                entries += 1
                if entries > MAX_ENTRIES:
                    raise ScanError("too_many_source_entries")
                path = os.path.join(spec["root"], relative)
                try:
                    info = os.lstat(path)
                    if stat.S_ISDIR(info.st_mode):
                        if not self._may_hold_ignored(relative, spec):
                            stamps.append((relative, info.st_ino, info.st_mtime_ns, info.st_ctime_ns))
                        pending += [str(PurePosixPath(relative, name)) for name in os.listdir(path)
                                    if not self._ignored(str(PurePosixPath(relative, name)), spec)]
                        continue
                    # The change time cannot be set back, so it also shows an edit that was undone.
                    stamps.append((relative, info.st_ino, info.st_mtime_ns, info.st_ctime_ns))
                    if not stat.S_ISREG(info.st_mode):
                        unwatched.append(relative)
                        # The target is not read, but pointing the link elsewhere is still an edit.
                        files[relative] = "link:" + os.readlink(path) if stat.S_ISLNK(info.st_mode) else "special"
                        continue
                    total += info.st_size
                    if info.st_size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
                        raise ScanError("sources_too_large", relative)
                    files[relative] = self._digest(path, info, fresh)
                except FileNotFoundError:
                    continue  # Replaced or deleted between listing and reading. The next poll settles it.
        except UnicodeEncodeError as error:
            raise ScanError("source_name_is_not_utf8") from error
        except OSError as error:
            raise ScanError("source_unreadable") from error
        return {"files": files, "stamp": hashlib.sha256(repr(sorted(stamps)).encode()).hexdigest(),
                "unwatched": sorted(unwatched)}

    @staticmethod
    def _ignored(relative: str, spec: dict[str, Any]) -> bool:
        return (PurePosixPath(relative).name in spec["ignore_names"]
                or any(_inside(relative, ignored) for ignored in spec["ignore_paths"]))

    @staticmethod
    def _may_hold_ignored(relative: str, spec: dict[str, Any]) -> bool:
        """Whether ignored output can appear directly in this folder. Then the folder's own times say nothing."""
        return bool(spec["ignore_names"]) or any(
            str(PurePosixPath(ignored).parent) == relative for ignored in spec["ignore_paths"])

    def _digest(self, path: str, info: os.stat_result, fresh: bool) -> str:
        key = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        known = self._hashes.get(path)
        if known is not None and known[0] == key and not fresh:
            return known[1]
        try:
            digest = sha(read(path, MAX_FILE_BYTES))
        except ValueError:
            return f"changing:{info.st_mtime_ns}"  # Written while being read, so it matches nothing yet.
        # A second write in the same clock tick can leave the metadata equal. Trust only older files.
        if time.time_ns() - max(info.st_mtime_ns, info.st_ctime_ns) > 2 * 10**9:
            self._hashes[path] = (key, digest)
        else:
            self._hashes.pop(path, None)
        return digest

    def start(self, workspace_id: str, generation: int, step: str, argv: list[str]) -> None:
        try:
            child = _Child(argv, self._workspaces[workspace_id]["root"], self._detached.environment)
        except OSError as error:
            raise StartError(type(error).__name__) from error
        self._children[workspace_id, generation, step] = child

    def _finish(self, key: tuple[str, int, str]) -> dict[str, Any]:
        """Stop whatever is left of one command's process group and report how it ended."""
        child = self._children[key]
        leftovers = child.process.poll() is not None and group_alive(child.process.pid)
        if child.process.returncode is None or leftovers:
            terminate_process_group(child.process, grace_seconds=self._grace)
        stopped = poll_until(lambda: not group_alive(child.process.pid), 2)
        del self._children[key]
        if not stopped:
            self._survivors.append(child)  # Reported once here, and checked again when the runner closes.
        return {"workspace_id": key[0], "generation": key[1], "step": key[2], "exit_code": child.process.returncode,
                "leftovers": leftovers, "stopped": stopped, "output_tail": child.output()}

    def collect(self) -> list[dict[str, Any]]:
        ended = [key for key, child in self._children.items() if child.process.poll() is not None]
        return [self._finish(key) for key in ended]

    def stop(self, workspace_id: str, generation: int, step: str) -> dict[str, Any]:
        return self._finish((workspace_id, generation, step))

    def publish(self, annotation: dict[str, Any]) -> None:
        if self._annotations is not None:
            write_json_atomic(self._annotations / f"{annotation['workspace_id']}.json", annotation)
        if self._on_publish is not None:
            self._on_publish(annotation)

    def close(self) -> dict[str, Any]:
        verified = True
        for child in self._children.values():
            with contextlib.suppress(OSError):  # Let every group shut down at the same time.
                if child.process.poll() is None:
                    os.killpg(child.process.pid, signal.SIGTERM)
        for key in list(self._children):
            try:
                verified = self._finish(key)["stopped"] and verified
            except OSError:
                verified = False  # Keep going: the other groups still have to stop.
        verified = verified and not any(group_alive(child.process.pid) for child in self._survivors)
        detached = self._detached.stop(self._grace)
        wake, self._wake = self._wake, None
        for handle in wake or ():
            os.close(handle)
        return {"verified": verified and detached != "survived", "detached_children": detached}


# Command line ------------------------------------------------------------------

def _describe(note: dict[str, Any]) -> None:
    generation = "-" if note["generation"] is None else note["generation"]
    detail = f" ({note['reason']})" if note["reason"] else f" ({note['phase']})" if note["status"] == "pending" else ""
    print(f"{note['workspace_id']} · save {generation} · {note['status']}{detail}", file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="edit_runner", description=__doc__.splitlines()[0])
    parser.add_argument("request", type=Path, help="JSON request. Relative workspace roots start at the current directory.")
    parser.add_argument("--live", action="store_true", help="watch real files and run the supplied commands")
    parser.add_argument("--annotations", type=Path, help="with --live, keep <workspace>.json here for an editor")
    parser.add_argument("--grace-seconds", type=float, default=3.0,
                        help="time between SIGTERM and SIGKILL when a command is stopped (default 3)")
    args = parser.parse_args(argv)
    try:
        if not 0 <= args.grace_seconds <= 60:
            raise ValueError("--grace-seconds must be from 0 to 60")
        payload = decode(read(args.request))
        if not isinstance(payload, dict):
            raise ValueError("request must be an object")
        simulation = payload.pop("simulation", None)
        for row in payload.get("workspaces") or ():
            if isinstance(row, dict) and isinstance(row.get("root"), str):
                row["root"] = os.path.abspath(row["root"])
        spec = _parse_request(payload)
        if not args.live:
            if simulation is None:
                raise ValueError("add --live to run real commands, or a simulation to replay")
            if args.annotations is not None:
                raise ValueError("--annotations needs --live")
            print(json.dumps(report := run(payload, ScriptedAdapter(simulation)), sort_keys=True, indent=2))
            return 0 if report["outcome"] == "passed" else 1
        folder = None if args.annotations is None else args.annotations.resolve()
        if folder is not None and any(_inside(str(folder), os.path.normpath(os.path.join(row["root"], source)))
                                      for row in spec["workspaces"] for source in row["source_roots"]):
            raise ValueError("annotations must stay outside every watched source root")
        if not spec["allow_live_execution"]:
            raise ValueError("live execution requires allow_live_execution=true in the request")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
        print(json.dumps({"schema": SCHEMA_VERSION, "error": f"invalid edit-runner request: {error}"}), file=sys.stderr)
        return 2
    adapter = LocalAdapter(annotations=folder, on_publish=_describe, grace_seconds=args.grace_seconds)
    previous = {number: signal.signal(number, adapter.request_stop) for number in STOP_SIGNALS
                if signal.getsignal(number) is not signal.SIG_IGN}
    try:
        report = run(payload, adapter, live=True)
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0 if report["outcome"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
