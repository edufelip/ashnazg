"""Check what an app restores after its process dies in the background.

Process death, a cold start and ordinary foregrounding look alike on screen. This check decides
which one happened from process, task and data identities before it judges the restored content.
All device access stays behind ``ProcessRestoreAdapter``. Importing this module does no work.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
import sys
from typing import Any, Protocol

from .experience.contracts import identifier, resource_key
from .experience.replay import contains_credential_literal
from .suite_io import decode, read

DEFECTS = ("none", "wrong-owner", "lose-draft", "resubmit-on-restore", "wrong-route", "wrong-record")
ARMS = {"process_death": "process_replaced", "foreground": "process_survived", "fresh_launch": "fresh_launch"}
_KEYS = {"schema", "run_id", "allow_live_execution", "draft"}
_DRAFT = {"owner", "resource_key", "route", "marker"}
_OBSERVED = {"process", "task_id", "namespace", "route", "owner", "resource_key", "draft", "submit_count"}


class ProcessRestoreAdapter(Protocol):
    offline_only: bool

    def setup_session(self, run_id: str) -> dict[str, Any]: ...
    def open_draft(self, session: dict[str, Any], draft: dict[str, Any]) -> None: ...
    def observe(self, session: dict[str, Any]) -> dict[str, Any]: ...
    def background(self, session: dict[str, Any]) -> None: ...
    def lose_process(self, session: dict[str, Any]) -> None: ...
    def discard_task(self, session: dict[str, Any]) -> None: ...
    def return_to_app(self, session: dict[str, Any]) -> None: ...
    def cleanup_session(self, session: dict[str, Any]) -> bool: ...


class _Unproven(Exception):
    """This arm cannot support a verdict about the app."""


def _parse(request: Any) -> dict[str, Any]:
    if not isinstance(request, dict) or request.keys() != _KEYS:
        raise ValueError("expected a schema-1 process-restore request")
    if type(request["schema"]) is not int or request["schema"] != 1:
        raise ValueError("schema must be integer 1")
    if type(request["allow_live_execution"]) is not bool:
        raise ValueError("allow_live_execution must be boolean")
    draft = request["draft"]
    if not isinstance(draft, dict) or draft.keys() != _DRAFT:
        raise ValueError("draft requires owner, resource_key, route and marker")
    for value in (request["run_id"], draft["owner"], draft["route"], draft["marker"]):
        identifier(value)
    resource_key(draft["resource_key"])
    if contains_credential_literal(request):
        raise ValueError("credential-like request value")
    return copy.deepcopy(request)


def _observe(adapter: ProcessRestoreAdapter, session: dict[str, Any], marker: str) -> dict[str, Any]:
    raw = adapter.observe(session)
    try:
        if not isinstance(raw, dict) or raw.keys() != _OBSERVED:
            raise ValueError
        process = raw["process"]
        if not isinstance(process, dict) or process.keys() != {"pid", "start_time"}:
            raise ValueError
        for number, minimum in ((process["pid"], 1), (process["start_time"], 0), (raw["task_id"], 1),
                                (raw["submit_count"], 0)):
            if type(number) is not int or number < minimum:
                raise ValueError
        for value in (raw["namespace"], raw["route"], raw["owner"]):
            identifier(value)
        resource_key(raw["resource_key"])
        if not isinstance(raw["draft"], str):
            raise ValueError
    except ValueError as exc:
        raise _Unproven("invalid_observation") from exc
    observed = copy.deepcopy(raw)
    draft = observed.pop("draft")
    return {**observed, "draft_matches": draft == marker, "draft_empty": draft == "",
            "draft_sha256": hashlib.sha256(draft.encode()).hexdigest()}


def _lifecycle(before: dict[str, Any], after: dict[str, Any]) -> str:
    if before["namespace"] != after["namespace"]:
        return "data_cleared"
    if before["process"] == after["process"]:
        return "process_survived"
    return "process_replaced" if before["task_id"] == after["task_id"] else "fresh_launch"


def _content(observed: dict[str, Any], draft: dict[str, Any]) -> list[str]:
    key = observed["resource_key"]
    checks = (("wrong_owner", observed["owner"] == draft["owner"]),
              ("wrong_record", type(key) is type(draft["resource_key"]) and key == draft["resource_key"]),
              ("wrong_route", observed["route"] == draft["route"]),
              ("lost_draft", observed["draft_matches"]),
              ("unexpected_submission", observed["submit_count"] == 0))
    return [name for name, matches in checks if not matches]


def _arm(name: str, adapter: ProcessRestoreAdapter, session: dict[str, Any], draft: dict[str, Any],
         record: dict[str, Any]) -> list[str]:
    adapter.open_draft(session, copy.deepcopy(draft))
    record["before"] = before = _observe(adapter, session, draft["marker"])
    if _content(before, draft):
        raise _Unproven("draft_not_prepared")
    adapter.background(session)
    if name == "process_death":
        adapter.lose_process(session)
    elif name == "fresh_launch":
        adapter.discard_task(session)
    adapter.return_to_app(session)
    record["after"] = after = _observe(adapter, session, draft["marker"])
    record["lifecycle"] = lifecycle = _lifecycle(before, after)
    if lifecycle != ARMS[name]:
        raise _Unproven(lifecycle)
    if name != "fresh_launch":
        return _content(after, draft)
    # A new task starts empty. A draft here would mean its presence says nothing about restoration.
    if not after["draft_empty"]:
        raise _Unproven("draft_present")
    return ["unexpected_submission"] if after["submit_count"] else []


def run(request: dict[str, Any], adapter: ProcessRestoreAdapter, *, live: bool = False) -> dict[str, Any]:
    if type(live) is not bool:
        raise ValueError("live must be boolean")
    if (getattr(adapter, "offline_only", False) is True) is live:
        raise ValueError("live runs need a live adapter and offline runs an offline one")
    spec = _parse(request)
    if live and not spec["allow_live_execution"]:
        raise ValueError("live execution requires allow_live_execution")
    report = {"schema": 1, "run_id": spec["run_id"], "arms": {}, "cleanup_verified": None,
              "live_execution": "performed" if live else "not_performed"}
    outcome, reasons, session, name = "passed", [], None, "setup"
    try:
        session = adapter.setup_session(spec["run_id"])
        if not isinstance(session, dict) or session.get("run_id") != spec["run_id"]:
            raise _Unproven("invalid_session")
        for name in ARMS:
            record = report["arms"][name] = {"lifecycle": None, "before": None, "after": None}
            failures = _arm(name, adapter, session, spec["draft"], record)
            if failures:
                outcome = "failed"
                reasons = failures if name == "process_death" else [f"{name}:{item}" for item in failures]
                break
    except _Unproven as exc:
        outcome, reasons = "inconclusive", [f"{name}:{exc}"]
    except Exception as exc:  # The adapter is a trust boundary: its failure is never a verdict on the app.
        outcome, reasons = "inconclusive", [f"{name}:adapter_error:{type(exc).__name__}"]
    except BaseException:  # Ctrl-C must not leave the session behind either.
        if session is not None:
            adapter.cleanup_session(session)
        raise
    if session is not None:
        try:
            report["cleanup_verified"] = adapter.cleanup_session(session) is True
        except Exception:
            report["cleanup_verified"] = False
        if not report["cleanup_verified"]:
            reasons = reasons + ["cleanup_unverified"]
            outcome = "failed" if outcome == "failed" else "inconclusive"
    return {**report, "outcome": outcome, "reasons": reasons}


class SyntheticApp:
    """An in-memory app with the same lifecycle states a device can report."""

    offline_only = True

    def __init__(self, *, defect: str = "none", survives_kill: bool = False, reuse_pid: bool = False,
                 clears_data: bool = False, loses_task: bool = False, draft_everywhere: bool = False):
        if defect not in DEFECTS:
            raise ValueError("unknown restore defect")
        self._defect = defect
        self._survives_kill, self._reuse_pid = survives_kill, reuse_pid
        self._clears_data, self._loses_task, self._draft_everywhere = clears_data, loses_task, draft_everywhere
        self._tick = 0
        self._launches = 0
        self.calls: list[str] = []

    def _process(self) -> dict[str, int]:
        self._tick += 1
        return {"pid": 100 if self._reuse_pid else 100 + self._tick, "start_time": self._tick}

    def _launch(self, draft: str) -> None:
        self._launches += 1
        self._state = {"process": self._process(), "task_id": self._launches, "namespace": self._namespace,
                       "route": self._draft["route"], "owner": self._draft["owner"],
                       "resource_key": self._draft["resource_key"], "draft": draft, "submit_count": 0}

    def setup_session(self, run_id: str) -> dict[str, Any]:
        self.calls.append("setup_session")
        return {"run_id": run_id}

    def open_draft(self, session: dict[str, Any], draft: dict[str, Any]) -> None:
        self.calls.append("open_draft")
        self._draft = draft
        self._namespace = f"install-{self._launches}"
        self._launch(draft["marker"])
        self._alive = self._task = True

    def observe(self, session: dict[str, Any]) -> dict[str, Any]:
        self.calls.append("observe")
        return copy.deepcopy(self._state)

    def background(self, session: dict[str, Any]) -> None:
        self.calls.append("background")

    def lose_process(self, session: dict[str, Any]) -> None:
        self.calls.append("lose_process")
        self._alive = self._survives_kill
        self._task = not self._loses_task
        if self._clears_data:
            self._namespace += "-new"

    def discard_task(self, session: dict[str, Any]) -> None:
        self.calls.append("discard_task")
        self._alive = self._task = False

    def return_to_app(self, session: dict[str, Any]) -> None:
        self.calls.append("return_to_app")
        if not self._task:
            self._launch(self._draft["marker"] if self._draft_everywhere else "")
        elif not self._alive:
            changes = {"wrong-owner": {"owner": "other-owner"}, "lose-draft": {"draft": ""},
                       "resubmit-on-restore": {"submit_count": 1}, "wrong-route": {"route": "Home"},
                       "wrong-record": {"resource_key": "other-record"}}.get(self._defect, {})
            self._state.update(process=self._process(), namespace=self._namespace, **changes)
        self._alive = self._task = True

    def cleanup_session(self, session: dict[str, Any]) -> bool:
        self.calls.append("cleanup_session")
        return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a draft across process death, foregrounding and a fresh "
                                                 "launch. Uses a synthetic in-memory app.")
    parser.add_argument("request", type=Path)
    parser.add_argument("--defect", choices=DEFECTS, default="none", help="a synthetic defect to see being caught")
    args = parser.parse_args(argv)
    try:
        report = run(decode(read(args.request)), SyntheticApp(defect=args.defect))
    except (OSError, ValueError) as exc:
        print(f"process-restore: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["outcome"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
