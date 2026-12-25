#!/usr/bin/env python3
"""Run the outcome checks against the real Android notes fixture.

Every check runs a healthy build of the fixture and the same journey with one deliberate defect.
A run succeeds only if the healthy case passes and each defect is caught for the expected reason.
The observer reads a copy of the app's database on the host, so it shares nothing with the screen
it is checking.

The driver taps each control once. It never retries an input.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from typing import Any

from . import commit_disconnect, process_restore
from .experience import detour_invariant, durable_result, route_coverage
from .harness import DeviceHarness
from .integration import IntegrationFailure, RpcClient, RpcFailure, act, artifact_apks
from .notes_service import NotesService
from .suite_io import encode, sha

PACKAGE = "dev.ashnazg.fixture"
ACTIVITY = f"{PACKAGE}/.NotesActivity"
SEED = 31
BLUE_COATS = [32, 37]  # what `NotesRules.catalog` holds for this seed
WAIT_SECONDS = 20.0
# Healthy and stuck apps get the same time, so "stuck" never means "slower than we allowed the others".
DEADLINE_MS = 8_000
NO_WINDOW = "no active accessibility window"
MAX_ERROR = 500
_SQLITE = b"SQLite format 3\0"
_ONLY_THE_DATABASE = b"\nnotes.db\n"
_TABLES = {"catalog": "SELECT id, word, color FROM catalog ORDER BY id",
           "notes": "SELECT actor, id, revision, body FROM notes ORDER BY actor, id",
           "submissions": "SELECT sequence, actor, id FROM submissions ORDER BY sequence",
           "outbox": "SELECT operation FROM outbox ORDER BY rowid",
           "meta": "SELECT key, value FROM meta ORDER BY key"}


class WaitTimeout(IntegrationFailure):
    """The app never showed the awaited state. Any other failure says nothing about the app."""


class NotesDevice:
    """The only code here that touches the device. It records each route it used."""

    def __init__(self, harness: DeviceHarness, client: RpcClient, directory: Path):
        self.harness = harness
        self.client = client
        self.directory = Path(directory)
        self.events: list[tuple[str, str]] = []
        self._copies = 0

    def shell(self, *command: str, check: bool = True) -> str:
        return self.harness.adb_cmd("shell", *command, check=check, timeout=60).stdout

    def reset(self) -> None:
        self.shell("am", "force-stop", PACKAGE)
        if "Success" not in self.shell("pm", "clear", PACKAGE):
            raise IntegrationFailure("the notes fixture data could not be cleared")
        self.events = []

    def start(self, **extras: str | int) -> None:
        self.harness.launched_fixtures.add(PACKAGE)
        command = ["am", "start", "-W", "-n", ACTIVITY]
        for name, value in extras.items():
            command += ["--ei" if type(value) is int else "--es", name, str(value)]
        output = self.shell(*command)
        if "Error" in output:
            raise IntegrationFailure("the notes fixture did not start")
        self.wait_for("the notes screen", lambda screen: "screen" in screen)

    def stop(self) -> None:
        self.shell("am", "force-stop", PACKAGE)
        self._until("the notes process to end", lambda: self.pid() is None)

    def screen(self, *, raw: bool = False) -> dict[str, str]:
        """Read every notes control. Labels such as "Stored: x" become "x" unless `raw` is set."""
        prefix = f"{PACKAGE}:id/notes_"
        snapshot = self.client.call("ui_snapshot")
        shown = [(node["testId"].removeprefix(prefix), node.get("text", "")) for node in snapshot["nodes"]
                 if str(node.get("testId", "")).startswith(prefix)]
        fields = dict(shown)
        if len(fields) != len(shown):
            raise IntegrationFailure("the notes screen has duplicate controls")
        return fields if raw else {name: text.split(": ", 1)[-1] for name, text in fields.items()}

    def _until(self, what: str, ready, seconds: float = WAIT_SECONDS):
        deadline = time.monotonic() + seconds
        while not (value := ready()):
            if time.monotonic() >= deadline:
                raise WaitTimeout(f"timed out waiting for {what}")
            time.sleep(0.2)
        return value

    def wait_for(self, what: str, matches, seconds: float = WAIT_SECONDS) -> dict[str, str]:
        def ready():
            try:
                screen = self.screen()
            except RpcFailure as exc:
                if exc.error.get("message") != NO_WINDOW:
                    raise
                return None  # Android has no active window for a moment while one screen replaces another.
            return screen if screen and matches(screen) else None
        return self._until(what, ready, seconds)

    def tap(self, control: str, *, expect: str) -> None:
        """Tap once and require text that this tap must bring on screen."""
        if expect in self.screen(raw=True).values():
            raise IntegrationFailure(f"{expect!r} was already visible, so it cannot prove a tap on notes_{control}")
        self.events.append(("ui", f"tap:notes_{control}"))
        try:
            act(self.client, {"action": "tap", "target": {"testId": f"{PACKAGE}:id/notes_{control}"},
                              "expect": {"visible": {"text": expect}, "timeoutMs": 5000}})
        except IntegrationFailure as exc:
            raise IntegrationFailure(f"tapping notes_{control} did not show {expect!r} once: {exc}") from exc

    def type_draft(self, text: str) -> None:
        self.events.append(("ui", "type:notes_draft"))
        act(self.client, {"action": "type", "target": {"testId": f"{PACKAGE}:id/notes_draft"}, "text": text})
        if self.screen().get("draft") != text:
            raise IntegrationFailure("the draft was not typed")

    def service_write(self, service: NotesService, actor: str, note: int, body: str) -> None:
        self.events.append(("service_write", "put:note"))
        if service.write("driver-shortcut", actor, note, body)["status"] != "committed":
            raise IntegrationFailure("the direct service write was refused")

    def pid(self) -> int | None:
        # pidof exits 1 when it finds nothing. Any other answer, such as a missing command, proves nothing.
        *pids, code = self.shell(f"pidof {PACKAGE}; echo exit=$?").split() or [""]
        if code != ("exit=0" if pids else "exit=1"):
            raise IntegrationFailure("the device did not say whether the notes process is running")
        if len(pids) > 1:
            raise IntegrationFailure("more than one notes process is running")
        return int(pids[0]) if pids else None

    def process(self) -> dict[str, int]:
        pid = self.pid()
        if pid is None:
            raise IntegrationFailure("the notes process is not running")
        # Field 22 is the start time. The command name before it can contain spaces.
        fields = self.shell("cat", f"/proc/{pid}/stat").rpartition(")")[2].split()
        return {"pid": pid, "start_time": int(fields[19])}

    def task_id(self) -> int:
        activities = self.shell("dumpsys", "activity", "activities")
        tasks = {int(task) for task in re.findall(re.escape(ACTIVITY) + r" t(\d+)", activities)}
        if len(tasks) != 1:
            raise IntegrationFailure("expected exactly one notes task")
        return tasks.pop()

    def background(self) -> None:
        self.shell("input", "keyevent", "KEYCODE_HOME")

        def left():
            front = re.findall(r"topResumedActivity=ActivityRecord\{[^}\n]*?([\w.]+)/",
                               self.shell("dumpsys", "activity", "activities"))
            return bool(front) and PACKAGE not in front
        self._until("the notes app to leave the foreground", left)

    def kill_background_process(self) -> None:
        """`am kill` ends only background processes and keeps the task and its saved state."""
        def killed():
            self.shell("am", "kill", PACKAGE)
            return self.pid() is None
        self._until("the background process to be killed", killed)

    def database(self) -> dict[str, list[tuple]]:
        """Copy the database off the device and read the copy with a new read-only connection."""
        def stable() -> bytes | None:
            # One device command reads the file twice, because the app can write again after half a second.
            # A journal in the listing between them means a write is in progress, so the copy could be torn.
            raw = self.harness.adb_cmd(
                "exec-out", f"run-as {PACKAGE} sh -c 'cat databases/notes.db; echo; ls databases; cat databases/notes.db'",
                text=False, timeout=60).stdout
            size = (len(raw) - len(_ONLY_THE_DATABASE)) // 2
            if raw.startswith(_SQLITE) and raw == raw[:size] + _ONLY_THE_DATABASE + raw[:size]:
                return raw[:size]
            if raw.startswith(b"run-as:"):  # adb reports no exit code for this command.
                raise IntegrationFailure(f"the notes database could not be read: {raw[:200].decode(errors='replace').strip()}")
            return None

        data = self._until("a stable notes database", stable)
        self._copies += 1
        path = self.directory / f"notes-{self._copies}.db"
        path.write_bytes(data)
        with closing(sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)) as db:
            return {name: db.execute(query).fetchall() for name, query in _TABLES.items()}


def _inventory(tables: dict[str, list[tuple]]) -> dict[str, Any]:
    rows = [[actor, "notes", note, "text", sha(body.encode())] for actor, note, _, body in tables["notes"]]
    return {"complete": True, "count": len(rows), "rows": rows}


def check_durable_result(device: NotesDevice) -> list[dict[str, Any]]:
    """B01 and B02: does the saved text survive a restart, and did anything else change?"""
    assignment = {"run_id": "live-notes", "manifest_sha256": sha(encode({"seed": SEED})), "case_id": "notes.save",
                  "replica": 0, "attempt": 1, "worker_id": "android-notes", "session_id": "live-notes",
                  "generation": 1, "backend": "adb", "mode": "fresh"}
    deleted = {"outcome": "failed", "forbidden": [["B", "notes", 17, "text", "delete"]], "missing": []}
    draft, results = "draft-B01", []
    for fault, observed, expected in (
            ("none", True, {"outcome": "passed", "reopened_screen": "passed"}),
            ("discard-write", True, {"outcome": "failed", "ui": "passed", "persistence": "failed", "matching_rows": 0,
                                     "reopened_screen": "failed"}),
            ("collateral-delete", True, {"outcome": "failed", "persistence": "passed", "changes": deleted,
                                         "reopened_screen": "passed"}),
            ("none", False, {"outcome": "inconclusive", "reason": "unavailable", "reopened_screen": "passed"})):
        device.reset()
        device.start(actor="A", note=17, seed=SEED, fault=fault)
        first_process = device.process()
        change = ["A", "notes", 17, "text", "insert"]
        check = durable_result.freeze({
            "assignment": assignment, "ui_assertion": "ui.saved", "ui_source": "notes-screen",
            "observer": "host-database-copy", "actor": "A", "resource_key": 17,
            "expected_revision": 2, "expected_count": 1,
            "changes": {"before": _inventory(device.database()), "allow": [change], "required": [change]}})
        device.type_draft(draft)
        device.tap("save", expect="Saved")
        shown = device.screen()
        device.stop()
        # A new process can show only what was stored, so the copy is taken after it has opened the note.
        device.start(actor="A", note=17, seed=SEED)
        reopened, reopened_text = device.process() != first_process, device.screen()["stored"]
        device.stop()
        observation = None
        if observed:
            tables = device.database()
            revision = int(dict(tables["meta"])["revision"])
            count = tables["notes"].count(("A", 17, revision, draft))
            observation = {"assignment": assignment, "source": "host-database-copy", "reopened": reopened, "actor": "A",
                           "resource_key": 17, "revision": revision, "count": count, "after": _inventory(tables)}
        decision = check(dict(assignment, status="passed", assertions=[{"id": "ui.saved", "status": "passed"}]),
                         observation)
        decision["reopened_screen"] = "passed" if reopened_text == draft else "failed"
        if reopened_text != draft:
            decision["outcome"] = "failed"
        results.append(_result(fault if observed else "observer-unavailable", expected, decision, {
            "screen_after_save": {key: shown[key] for key in ("status", "stored")},
            "screen_after_reopening": {"stored": reopened_text}}))
    return results


def _reason(exc: BaseException) -> str:
    """The error's own text and, for a failed command, what the command said."""
    said = getattr(exc, "stderr", None) or ""
    said = (said.decode(errors="replace") if isinstance(said, bytes) else said).strip()
    return f"{exc}: {said}"[:MAX_ERROR] if said else str(exc)[:MAX_ERROR]


class _Recorded:
    """Keep the text of each failed step.

    The evaluators record only an error's type, because another adapter's message could carry private
    text. The messages kept here are about the fixture alone.
    """

    offline_only = False

    def __init__(self, adapter):
        self.adapter = adapter
        self.failed_steps: list[str] = []

    def __getattr__(self, name):
        step = getattr(self.adapter, name)

        def run(*arguments):
            try:
                return step(*arguments)
            except Exception as exc:
                self.failed_steps.append(f"{name}: {_reason(exc)}")
                raise
        return run

    @property
    def observed(self) -> dict[str, Any] | None:
        return {"failed_steps": self.failed_steps} if self.failed_steps else None


class LiveDisconnect:
    """H01 on the device. The app's own outbox recovers. This driver only submits once."""

    offline_only = False

    def __init__(self, device: NotesDevice, recovery: str):
        self.device = device
        self.fault = {"reconcile": "none"}.get(recovery, recovery)
        self.socket = f"ashnazg-notes-{os.getpid()}"

    def setup_session(self, run_id, fault):
        # Every step is undone in reverse order, even if this method or another undo step fails.
        with ExitStack() as undo:
            directory = undo.enter_context(tempfile.TemporaryDirectory(prefix="ashnazg-notes-service-"))
            self.service = undo.enter_context(NotesService(Path(directory), fault))
            undo.callback(_unreverse, self.device, self.socket)
            _reverse(self.device, self.socket, self.service)
            undo.callback(self.device.stop)
            self.device.reset()
            self.device.start(actor="A", note=17, seed=SEED, fault=self.fault, service=self.socket)
            self.undo = undo.pop_all()
        return {"run_id": run_id}

    def submit_edit(self, session, edit):
        self.wanted = edit["value"]
        self.device.type_draft(edit["value"])
        self.device.tap("save", expect="Saved")
        return {"driver_writes": sum(action == "tap:notes_save" for _, action in self.device.events)}

    def wait_fault(self, session, deadline_ms):
        return (commit_disconnect.PHASES[self.service.fault]
                if self.service.wait_cut(deadline_ms / 1000) else "timeout")

    def observe(self, session):
        screen, tables = self.device.screen(), self.device.database()
        stored = next((body for actor, note, _, body in tables["notes"] if (actor, note) == ("A", 17)), None)
        # The app's data and its screen must both hold the edit. Report whichever is wrong.
        return {"pending": int(screen["pending"]), "value": screen["stored"] if stored == self.wanted else stored,
                "outbox": [row[0] for row in tables["outbox"]]}

    def read_commits(self, session):
        # A commit for another owner is another note, even if its number and text are the same.
        return [{"operation_id": row["operation"], "value": row["body"],
                 "resource_key": row["note"] if row["actor"] == "A" else f"{row['actor']}:{row['note']}"}
                for row in self.service.commits()]

    def reconnect(self, session):
        self.service.reconnect()

    def wait_settled(self, session, deadline_ms):
        try:
            self.device.wait_for("the outbox to clear", lambda screen: screen.get("pending") == "0", deadline_ms / 1000)
        except WaitTimeout:
            return False
        return True

    def cleanup_session(self, session):
        self.undo.close()
        return True


def _reverse(device: NotesDevice, name: str, service: NotesService) -> None:
    device.harness.adb_cmd("reverse", "--no-rebind", f"localabstract:{name}", f"tcp:{service.port}")


def _unreverse(device: NotesDevice, name: str) -> None:
    device.harness.adb_cmd("reverse", "--remove", f"localabstract:{name}", check=False)
    if name in device.harness.adb_cmd("reverse", "--list").stdout:
        raise IntegrationFailure("the test socket was not removed")


def check_commit_disconnect(device: NotesDevice) -> list[dict[str, Any]]:
    results = []
    for fault, recovery, expected in (
            ("none", "reconcile", {"outcome": "passed"}),
            ("disconnect_after_commit", "reconcile", {"outcome": "passed"}),
            ("disconnect_before_commit", "reconcile", {"outcome": "passed"}),
            ("disconnect_after_commit", "resend-new-operation", {"outcome": "failed", "reasons": ["duplicate_commit"]}),
            ("disconnect_after_commit", "never-reconcile", {"outcome": "failed", "reasons": ["stuck_pending"]})):
        adapter = _Recorded(LiveDisconnect(device, recovery))
        report = commit_disconnect.run({
            "schema": 1, "run_id": "live-disconnect", "allow_live_execution": True,
            "edit": {"id": "E", "type": "save_note", "resource_key": 17, "value": "draft-E"},
            "fault": fault, "reconnect": True, "deadline_ms": DEADLINE_MS}, adapter, live=True)
        results.append(_result(f"{fault}/{recovery}", expected, report, adapter.observed))
    return results


class LiveRestore:
    """H04 on the device, with process and task identities read from Android itself."""

    offline_only = False

    def __init__(self, device: NotesDevice, fault: str):
        self.device = device
        self.fault = fault

    def _start(self):
        self.device.start(actor=self.draft["owner"], note=self.draft["resource_key"], seed=SEED, fault=self.fault)

    def setup_session(self, run_id):
        return {"run_id": run_id}

    def open_draft(self, session, draft):
        self.draft = draft
        self.device.reset()
        self._start()
        self.device.type_draft(draft["marker"])

    def observe(self, session):
        screen, tables = self.device.screen(), self.device.database()
        return {"process": self.device.process(), "task_id": self.device.task_id(),
                "namespace": dict(tables["meta"])["namespace"], "route": screen["screen"], "owner": screen["owner"],
                "resource_key": int(screen["record"]), "draft": screen["draft"],
                "submit_count": len(tables["submissions"])}

    def background(self, session):
        self.device.background()

    def lose_process(self, session):
        self.device.kill_background_process()

    def discard_task(self, session):
        self.device.stop()

    def return_to_app(self, session):
        # The same component and flags bring an existing task forward instead of starting a second one.
        self._start()

    def cleanup_session(self, session):
        self.device.stop()
        return True


def check_process_restore(device: NotesDevice) -> list[dict[str, Any]]:
    request = {"schema": 1, "run_id": "live-restore", "allow_live_execution": True,
               "draft": {"owner": "A", "resource_key": 17, "route": "Editor", "marker": "draft-D"}}
    results = []
    for fault, expected in (("none", {"outcome": "passed"}),
                            ("wrong-owner", {"outcome": "failed", "reasons": ["wrong_owner"]}),
                            ("lose-draft", {"outcome": "failed", "reasons": ["lost_draft"]}),
                            ("resubmit-on-restore", {"outcome": "failed", "reasons": ["unexpected_submission"]})):
        adapter = _Recorded(LiveRestore(device, fault))
        report = process_restore.run(request, adapter, live=True)
        results.append(_result(fault, expected, report, adapter.observed))
    return results


class RecordedJourney:
    """Give the offline detour evaluator what one live journey actually showed after each tap."""

    offline_only = True

    def __init__(self, taps: list[str], states: list[dict[str, Any]], panel: tuple[str, str, str]):
        self.taps, self.states, self.panel, self.position = taps, states, panel, 0

    def tap(self, key):
        if self.position >= len(self.taps) or self.taps[self.position] != key:
            raise ValueError("this tap was not part of the recorded journey")
        self.position += 1

    def snapshot(self):
        return self.states[self.position]

    def read_only_panel(self, opening, closing):
        if (opening, closing) != self.panel[:2]:
            raise ValueError("the detour is not the declared panel")
        return self.panel[2]


def _search_state(device: NotesDevice) -> dict[str, Any]:
    screen, tables = device.screen(), device.database()
    # A control that is not on screen has no value. Two missing lists must not compare as equal.
    fields: dict[str, Any] = {field: screen[control] for control, field in (("query", "draft"), ("filter", "filter"))
                              if control in screen}
    if "results" in screen:
        fields["entities"] = [int(item) for item in screen["results"].split(",") if item != "none"]
    return {"screen": screen["screen"], "seed": int(dict(tables["meta"])["seed"]),
            "dataset_sha256": sha(encode([tables["catalog"], tables["notes"], tables["submissions"]])),
            "fields": fields}


def check_detour(device: NotesDevice) -> list[dict[str, Any]]:
    """E02: opening Help on the way must not change the search, which must be right to begin with."""
    shown = {"notes_query_coat": "Query: coat", "notes_filter_blue": "Filter: blue", "notes_help": "Help",
             "notes_help_back": "Search", "notes_search": "Results"}
    base = ["notes_query_coat", "notes_filter_blue", "notes_search"]
    detour = ["notes_help", "notes_help_back"]
    request = {
        "schema": 1, "seed": SEED, "insert_after": "filter", "invariant": "same_entities",
        "approved_invariants": {"same_entities": ["draft", "filter", "entities"]},
        "flow": {"schema": 1, "case_id": "notes.search", "requires": ["ui.tap"],
                 "steps": [{"id": name, "op": "tap", "target": {"testId": tap}}
                           for name, tap in zip(("word", "filter", "submit"), base)]},
        "detour": [{"id": name, "op": "tap", "target": {"testId": tap}}
                   for name, tap in zip(("help", "return"), detour)],
        "fixture": {"app": PACKAGE, "panel": [*detour, "Help"]}}
    results = []
    correct = {"draft": "coat", "filter": "blue", "entities": BLUE_COATS}
    for fault, expected in (("none", {"outcome": "passed"}),
                            ("help-resets-filter", {"outcome": "failed", "first_difference": "filter"})):
        journeys = []
        for taps in (base, base[:2] + detour + base[2:]):
            device.reset()
            device.start(actor="A", seed=SEED, screen="Search", fault=fault)
            states = [_search_state(device)]
            for tap in taps:
                device.tap(tap.removeprefix("notes_"), expect=shown[tap])
                states.append(_search_state(device))
            journeys.append(RecordedJourney(taps, states, (*detour, "Help")))
        recorded = iter(journeys)
        decision = detour_invariant.evaluate(request, fork=lambda data, seed: next(recorded))
        baseline, detoured = (journey.states[-1]["fields"] for journey in journeys)
        if decision["outcome"] != "inconclusive" and baseline != correct:
            decision.update(outcome="inconclusive", reason="wrong_baseline")
        results.append(_result(fault, expected, decision, {"baseline_result": baseline, "detour_result": detoured}))
    return results


def check_route_coverage(device: NotesDevice) -> list[dict[str, Any]]:
    """F07: a direct write and a real Save reach the same state, and only one proves the button."""
    runs, states = [], {}
    for route in ("ui", "service_write"):
        name = f"ashnazg-routes-{os.getpid()}"
        with tempfile.TemporaryDirectory(prefix="ashnazg-notes-service-") as directory, \
                NotesService(Path(directory)) as service:
            try:
                _reverse(device, name, service)
                device.reset()
                if route == "service_write":
                    device.service_write(service, "A", 17, "draft-F07")
                device.start(actor="A", note=17, seed=SEED, service=name)
                if route == "ui":
                    device.type_draft("draft-F07")
                    device.tap("save", expect="Saved")
                try:
                    screen = device.wait_for("the saved note", lambda screen: screen.get("stored") == "draft-F07"
                                             and screen.get("pending") == "0" and bool(service.commits()))
                except WaitTimeout:  # The state it did reach is the finding.
                    screen = device.screen()
                device.stop()
                stored = [row[3] for row in device.database()["notes"] if row[:2] == ("A", 17)]
                states[route] = {
                    "service": [[row["actor"], row["note"], row["body"]] for row in service.commits()],
                    "screen": screen.get("stored"), "pending": screen.get("pending"), "device": stored}
            finally:
                _unreverse(device, name)
        runs.append({"run_id": route.replace("_", "-"), "label": f"route {route}", "adapter_events": [
            {"event_id": f"{route}-{index}", "step_id": "save", "goal_id": "save-note", "recorded_by": "adapter_boundary",
             "route": used, "action": action, "is_seeding": False, "observed_effect": True}
            for index, (used, action) in enumerate(device.events)]})
    wanted = {"service": [["A", 17, "draft-F07"]], "screen": "draft-F07", "pending": "0", "device": ["draft-F07"]}
    if any(state != wanted for state in states.values()):
        # The route says nothing while the result itself is wrong, so report the state each one reached.
        return [_result(route.replace("_", "-"), {"final_state": wanted},
                        {"outcome": "failed" if state != wanted else "inconclusive", "reason": "wrong_final_state",
                         "final_state": state}) for route, state in states.items()]
    decision = route_coverage.evaluate({
        "schema": 1,
        "flow": {"schema": 1, "case_id": "notes.save", "requires": ["ui.tap"],
                 "steps": [{"id": "save", "op": "tap", "target": {"testId": "notes_save"}}]},
        "requirements": [{"step_id": "save", "goal_id": "save-note", "required_route": "ui", "allowed_routes": ["ui"],
                          "required_actions": ["tap:notes_save"], "outcome_observed": True}],
        "runs": runs})
    observed = {run["run_id"]: {"final_state": states[route], "events": run["adapter_events"]}
                for route, run in zip(states, runs)}
    expected = {"ui": {"outcome": "passed", "verified": True},
                "service-write": {"outcome": "failed", "outcome_proven": True, "route_proven": False}}
    return [_result(run["run_id"], expected[run["run_id"]], run, observed[run["run_id"]]) for run in decision["runs"]]


def _result(case: str, expected: dict[str, Any], decision: dict[str, Any], observed: dict[str, Any] | None = None):
    # The offline evaluators always say that they performed nothing live. This report states it once, for the run.
    decision = {key: value for key, value in decision.items() if key != "live_execution"}
    result = {"case": case, "expected": expected,
              "as_expected": all(key in decision and decision[key] == value for key, value in expected.items()),
              "decision": decision}
    if observed is not None:
        result["observed"] = observed
    return result


CHECKS = {"durable_result": check_durable_result, "commit_disconnect": check_commit_disconnect,
          "process_restore": check_process_restore, "detour": check_detour, "route_coverage": check_route_coverage}


def verify(harness: DeviceHarness, client: RpcClient, artifact_dir: Path | None = None,
           checks: tuple[str, ...] = tuple(CHECKS)) -> dict[str, Any]:
    """Run the selected checks. The caller owns the harness, the agent and the device.

    If a check stops, the report still holds the ones that finished, with the status `stopped`.
    `not_run` lists every check without a result, so a run of some checks does not read like a full one.
    """
    report: dict[str, Any] = {"schema": 1, "execution_kind": "live_android_notes", "live_execution": "performed",
                              "api_level": client.call("ping")["apiLevel"], "seed": SEED, "checks": {},
                              "not_run": list(CHECKS), "status": "stopped", "mismatches": []}
    name = None
    try:
        with tempfile.TemporaryDirectory(prefix="ashnazg-notes-") as directory:
            device = NotesDevice(harness, client, Path(directory))
            try:
                for name in dict.fromkeys(checks):
                    started = time.monotonic()
                    cases = CHECKS[name](device)
                    report["checks"][name] = {"seconds": round(time.monotonic() - started, 1), "cases": cases}
                    report["not_run"].remove(name)
                    report["mismatches"] += [f"{name}/{case['case']}" for case in cases if not case["as_expected"]]
            finally:
                harness.adb_cmd("shell", "am", "force-stop", PACKAGE, check=False)
        report["status"] = "failed" if report["mismatches"] else "passed"
    except BaseException as exc:
        report["stopped"] = {"check": name, "error": f"{type(exc).__name__}: {_reason(exc)}"}
        raise
    finally:
        if artifact_dir is not None:
            artifact_dir.mkdir(parents=True, exist_ok=True)
            (artifact_dir / "live-notes.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", action="store_true", required=True,
                        help="install the fixture on the selected emulator and clear its data")
    parser.add_argument("--check", action="append", choices=tuple(CHECKS), help="run only this check (repeatable)")
    parser.add_argument("--output", type=Path, help="directory for live-notes.json")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    harness = None
    try:
        harness = DeviceHarness(local_port=0)
        harness.wait_for_stable_configuration()
        harness.start(*artifact_apks(args.root))
        client = RpcClient(harness.token, local_port=harness.local_port)
        try:
            report = verify(harness, client, args.output, tuple(args.check or CHECKS))
        finally:
            client.close()
    except (IntegrationFailure, RuntimeError, OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        print(f"android-notes: {_reason(exc)}", file=sys.stderr)
        return 1
    finally:
        if harness is not None:
            harness.cleanup()
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
