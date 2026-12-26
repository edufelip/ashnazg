"""Cut a connection around one commit and check that the edit survives exactly once.

The driver submits the edit once. Recovery after the cut belongs to the app under test, reached
through ``CommitDisconnectAdapter``. Importing this module does no work.
"""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
from typing import Any, Protocol
import uuid

from .experience.contracts import identifier, resource_key
from .experience.replay import contains_credential_literal
from .notes_service import FAULTS, MAX_LINE, NotesService, TIMEOUT_SECONDS
from .suite_io import decode, read

PHASES = {"none": "none", "disconnect_after_commit": "after_commit", "disconnect_before_commit": "before_commit"}
RECOVERIES = ("reconcile", "resend-new-operation", "never-reconcile")
MAX_DEADLINE_MS = 120_000
_KEYS = {"schema", "run_id", "allow_live_execution", "edit", "fault", "reconnect", "deadline_ms"}


class CommitDisconnectAdapter(Protocol):
    offline_only: bool

    def setup_session(self, run_id: str, fault: str) -> dict[str, Any]: ...
    def submit_edit(self, session: dict[str, Any], edit: dict[str, Any]) -> dict[str, Any]: ...
    def wait_fault(self, session: dict[str, Any], deadline_ms: int) -> str: ...
    def observe(self, session: dict[str, Any]) -> dict[str, Any]: ...
    def read_commits(self, session: dict[str, Any]) -> list[dict[str, Any]]: ...
    def reconnect(self, session: dict[str, Any]) -> None: ...
    def wait_settled(self, session: dict[str, Any], deadline_ms: int) -> bool: ...
    def cleanup_session(self, session: dict[str, Any]) -> bool: ...


class _Unproven(Exception):
    """The run cannot support a verdict about the app."""


def _parse(request: Any) -> dict[str, Any]:
    if not isinstance(request, dict) or request.keys() != _KEYS:
        raise ValueError("expected a schema-1 commit-disconnect request")
    if type(request["schema"]) is not int or request["schema"] != 1:
        raise ValueError("schema must be integer 1")
    for name in ("allow_live_execution", "reconnect"):
        if type(request[name]) is not bool:
            raise ValueError(f"{name} must be boolean")
    if request["fault"] not in FAULTS:
        raise ValueError("unknown fault")
    if type(request["deadline_ms"]) is not int or not 1 <= request["deadline_ms"] <= MAX_DEADLINE_MS:
        raise ValueError(f"deadline_ms must be between 1 and {MAX_DEADLINE_MS}")
    edit = request["edit"]
    if not isinstance(edit, dict) or edit.keys() != {"id", "type", "resource_key", "value"}:
        raise ValueError("edit requires id, type, resource_key and value")
    for value in (request["run_id"], edit["id"], edit["type"], edit["value"]):
        identifier(value)
    resource_key(edit["resource_key"])
    if contains_credential_literal(request):
        raise ValueError("credential-like request value")
    return copy.deepcopy(request)


def _commits(raw: Any) -> list[tuple[Any, str]]:
    if not isinstance(raw, list):
        raise _Unproven("invalid_commit_list")
    seen, commits = set(), []
    for row in raw:
        if not isinstance(row, dict) or row.keys() != {"operation_id", "resource_key", "value"}:
            raise _Unproven("invalid_commit_list")
        try:
            operation, key = identifier(row["operation_id"]), resource_key(row["resource_key"])
        except ValueError as exc:
            raise _Unproven("invalid_commit_list") from exc
        if operation in seen or not isinstance(row["value"], str):
            raise _Unproven("invalid_commit_list")
        seen.add(operation)
        commits.append((key, row["value"]))
    return commits


def _observation(raw: Any) -> dict[str, Any]:
    if (not isinstance(raw, dict) or raw.keys() != {"pending", "outbox", "value"}
            or type(raw["pending"]) is not int or raw["pending"] < 0 or not isinstance(raw["outbox"], list)
            or not (raw["value"] is None or isinstance(raw["value"], str))):
        raise _Unproven("invalid_observation")
    if raw["pending"] != len(raw["outbox"]):
        raise _Unproven("pending_indicator_disagrees_with_outbox")
    return raw


def _same(key: Any, value: str, edit: dict[str, Any]) -> bool:
    return type(key) is type(edit["resource_key"]) and key == edit["resource_key"] and value == edit["value"]


def _execute(spec: dict[str, Any], adapter: CommitDisconnectAdapter, session: dict[str, Any],
             report: dict[str, Any]) -> tuple[str, list[str]]:
    edit, connection = spec["edit"], report["connection"]
    submitted = adapter.submit_edit(session, copy.deepcopy(edit))
    writes = submitted.get("driver_writes") if isinstance(submitted, dict) else None
    if type(writes) is not int or writes < 1:
        raise _Unproven("edit_not_submitted")
    report["driver_writes"] = writes
    if writes != 1:
        raise _Unproven("driver_repeated_the_write")

    reasons = []
    if spec["fault"] == "none":
        connection["phase"] = "none"
    else:
        phase = adapter.wait_fault(session, spec["deadline_ms"])
        connection["phase"] = phase if phase in PHASES.values() else "not_observed"
        if phase != PHASES[spec["fault"]]:
            raise _Unproven("fault_not_observed")
        at_cut = _commits(adapter.read_commits(session))
        connection["commits_at_cut"] = len(at_cut)
        if bool(at_cut) != (phase == "after_commit"):
            raise _Unproven("commit_state_contradicts_phase")
        # The app cannot know the outcome yet, so showing nothing pending is a false success.
        connection["pending_while_offline"] = _observation(adapter.observe(session))["pending"]
        if connection["pending_while_offline"] == 0:
            reasons.append("pending_not_shown")
        if not spec["reconnect"]:
            raise _Unproven("not_reconnected")
        adapter.reconnect(session)
        connection["reconnected"] = True

    settled = adapter.wait_settled(session, spec["deadline_ms"])
    final = _observation(adapter.observe(session))
    commits = _commits(adapter.read_commits(session))
    own = [edit["id"] for row in commits if _same(*row, edit)]
    report["data"] = {"committed_edits": own, "other_commits": len(commits) - len(own),
                      "pending": final["pending"], "outbox": list(final["outbox"]),
                      "value_matches": final["value"] == edit["value"]}
    if len(own) > 1:
        reasons.append("duplicate_commit")
    if not own:
        reasons.append("lost_edit")
    if len(commits) != len(own):
        reasons.append("unexpected_commit")
    if settled is not True or final["pending"]:
        reasons.append("stuck_pending")
    if final["value"] != edit["value"]:
        reasons.append("wrong_value")
    return ("failed" if reasons else "passed"), reasons


def run(request: dict[str, Any], adapter: CommitDisconnectAdapter, *, live: bool = False) -> dict[str, Any]:
    if type(live) is not bool:
        raise ValueError("live must be boolean")
    if (getattr(adapter, "offline_only", False) is True) is live:
        raise ValueError("live runs need a live adapter and offline runs an offline one")
    spec = _parse(request)
    if live and not spec["allow_live_execution"]:
        raise ValueError("live execution requires allow_live_execution")
    report = {"schema": 1, "run_id": spec["run_id"], "edit_id": spec["edit"]["id"],
              "connection": {"fault": spec["fault"], "phase": "not_observed", "commits_at_cut": None,
                             "pending_while_offline": None, "reconnected": False},
              "data": None, "driver_writes": None, "cleanup_verified": None,
              "live_execution": "performed" if live else "not_performed"}
    session = None
    try:
        session = adapter.setup_session(spec["run_id"], spec["fault"])
        if not isinstance(session, dict) or session.get("run_id") != spec["run_id"]:
            raise _Unproven("invalid_session")
        outcome, reasons = _execute(spec, adapter, session, report)
    except _Unproven as exc:
        outcome, reasons = "inconclusive", [str(exc)]
    except Exception as exc:  # The adapter is a trust boundary: its failure is never a verdict on the app.
        outcome, reasons = "inconclusive", [f"adapter_error:{type(exc).__name__}"]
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


class LoopbackAdapter:
    """A small synthetic client with an outbox, talking to the real loopback fixture service."""

    offline_only = True

    def __init__(self, directory: Path, *, recovery: str = "reconcile"):
        if recovery not in RECOVERIES:
            raise ValueError("unknown recovery behavior")
        self._directory = Path(directory)
        self._recovery = recovery
        self._outbox: dict[str, dict[str, Any]] = {}
        self._value: str | None = None
        self._wake = threading.Condition()
        self._stopped = False
        self._worker: threading.Thread | None = None

    def setup_session(self, run_id: str, fault: str) -> dict[str, Any]:
        self._service = NotesService(self._directory, fault)
        self._worker = threading.Thread(target=self._sync, daemon=True)
        self._worker.start()
        return {"run_id": run_id}

    def submit_edit(self, session: dict[str, Any], edit: dict[str, Any]) -> dict[str, Any]:
        with self._wake:
            self._value = edit["value"]
            self._outbox[str(uuid.uuid4())] = {"note": edit["resource_key"], "body": edit["value"], "uncertain": False}
            self._wake.notify_all()
        return {"driver_writes": 1}

    def wait_fault(self, session: dict[str, Any], deadline_ms: int) -> str:
        return PHASES[self._service.fault] if self._service.wait_cut(deadline_ms / 1000) else "timeout"

    def observe(self, session: dict[str, Any]) -> dict[str, Any]:
        with self._wake:
            return {"pending": len(self._outbox), "outbox": sorted(self._outbox), "value": self._value}

    def read_commits(self, session: dict[str, Any]) -> list[dict[str, Any]]:
        return [{"operation_id": row["operation"], "resource_key": row["note"], "value": row["body"]}
                for row in self._service.commits()]

    def reconnect(self, session: dict[str, Any]) -> None:
        self._service.reconnect()
        with self._wake:
            self._wake.notify_all()

    def wait_settled(self, session: dict[str, Any], deadline_ms: int) -> bool:
        with self._wake:
            return self._wake.wait_for(lambda: not self._outbox, deadline_ms / 1000)

    def cleanup_session(self, session: dict[str, Any]) -> bool:
        with self._wake:
            self._stopped = True
            self._wake.notify_all()
        self._worker.join(TIMEOUT_SECONDS)
        self._service.close()
        return not self._worker.is_alive()

    def _sync(self) -> None:
        while True:
            with self._wake:
                if self._stopped:
                    return
                if not self._outbox:
                    self._wake.wait()
                    continue
                operation, item = next(iter(self._outbox.items()))
            try:
                sent = self._send(operation, item)
            except OSError:
                sent = False
            if not sent:
                with self._wake:
                    if not self._stopped:
                        self._wake.wait(0.05)

    def _send(self, operation: str, item: dict[str, Any]) -> bool:
        if item["uncertain"]:
            if self._recovery == "never-reconcile":
                return False
            if self._recovery == "resend-new-operation":
                with self._wake:
                    self._outbox[replacement := str(uuid.uuid4())] = self._outbox.pop(operation)
                operation = replacement
            elif self._call({"op": "status", "operation": operation})["status"] == "committed":
                return self._acknowledge(operation)
        item["uncertain"] = True
        reply = self._call({"op": "put", "operation": operation, "actor": "A", "note": item["note"], "body": item["body"]})
        return reply["status"] == "committed" and self._acknowledge(operation)

    def _acknowledge(self, operation: str) -> bool:
        with self._wake:
            del self._outbox[operation]
            self._wake.notify_all()
        return True

    def _call(self, body: dict[str, Any]) -> dict[str, Any]:
        with socket.create_connection(("127.0.0.1", self._service.port), TIMEOUT_SECONDS) as connection:
            connection.sendall(json.dumps(body).encode() + b"\n")
            line = connection.makefile("rb").readline(MAX_LINE)
        if not line.endswith(b"\n"):
            raise ConnectionError("the service closed the connection without a reply")
        return decode(line)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cut one reply around a commit and check the edit survives once. "
                                                 "Uses a synthetic client and a loopback service.")
    parser.add_argument("request", type=Path)
    parser.add_argument("--recovery", choices=RECOVERIES, default="reconcile",
                        help="how the synthetic client recovers, to see a defect being caught")
    args = parser.parse_args(argv)
    try:
        request = decode(read(args.request))
        with tempfile.TemporaryDirectory(prefix="ashnazg-commit-") as directory:
            report = run(request, LoopbackAdapter(Path(directory), recovery=args.recovery))
    except (OSError, ValueError) as exc:
        print(f"commit-disconnect: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["outcome"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
