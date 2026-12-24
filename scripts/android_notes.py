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
from contextlib import closing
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
from .integration import IntegrationFailure, RpcClient, act, artifact_apks
from .notes_service import NotesService
from .suite_io import encode, sha

PACKAGE = "dev.ashnazg.fixture"
ACTIVITY = f"{PACKAGE}/.NotesActivity"
SEED = 31
WAIT_SECONDS = 20.0
ALLOWED_DEADLINE_MS = 15_000
STUCK_DEADLINE_MS = 3_000
_TABLES = {"catalog": "SELECT id, word, color FROM catalog ORDER BY id",
           "notes": "SELECT actor, id, revision, body FROM notes ORDER BY actor, id",
           "submissions": "SELECT sequence, actor, id FROM submissions ORDER BY sequence",
           "outbox": "SELECT operation FROM outbox ORDER BY rowid",
           "meta": "SELECT key, value FROM meta ORDER BY key"}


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
                raise IntegrationFailure(f"timed out waiting for {what}")
            time.sleep(0.2)
        return value

    def wait_for(self, what: str, matches, seconds: float = WAIT_SECONDS) -> dict[str, str]:
        def ready():
            screen = self.screen()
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
        pids = self.shell("pidof", PACKAGE, check=False).split()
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
        resumed = re.compile(r"topResumedActivity=.*" + re.escape(PACKAGE))
        self._until("the notes app to leave the foreground",
                    lambda: not resumed.search(self.shell("dumpsys", "activity", "activities")))

    def kill_background_process(self) -> None:
        """`am kill` ends only background processes and keeps the task and its saved state."""
        def killed():
            self.shell("am", "kill", PACKAGE)
            return self.pid() is None
        self._until("the background process to be killed", killed)

    def database(self) -> dict[str, list[tuple]]:
        """Copy the database off the device and read the copy with a new read-only connection."""
        def private(*command: str) -> bytes:
            return self.harness.adb_cmd("exec-out", "run-as", PACKAGE, *command, text=False, timeout=60).stdout

        def stable() -> bytes | None:
            first = private("cat", "databases/notes.db")
            names = private("ls", "databases").decode().split()
            # A journal means a write is in progress, so this copy could be torn.
            return first if names == ["notes.db"] and first == private("cat", "databases/notes.db") else None

        data = self._until("a stable notes database", stable)
        if not data.startswith(b"SQLite format 3\0"):
            raise IntegrationFailure("the notes database could not be copied")
        self._copies += 1
        path = self.directory / f"notes-{self._copies}.db"
        path.write_bytes(data)
        with closing(sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)) as db:
            return {name: db.execute(query).fetchall() for name, query in _TABLES.items()}


def _inventory(tables: dict[str, list[tuple]]) -> dict[str, Any]:
    rows = [[actor, "notes", note, "text", sha(body.encode())] for actor, note, _, body in tables["notes"]]
    return {"complete": True, "count": len(rows), "rows": rows}


def check_durable_result(device: NotesDevice) -> list[dict[str, Any]]:
    """B01 and B02: does the save survive, and did anything else change?"""
    assignment = {"run_id": "live-notes", "manifest_sha256": sha(encode({"seed": SEED})), "case_id": "notes.save",
                  "replica": 0, "attempt": 1, "worker_id": "android-notes", "session_id": "live-notes",
                  "generation": 1, "backend": "adb", "mode": "fresh"}
    deleted = {"outcome": "failed", "forbidden": [["B", "notes", 17, "text", "delete"]], "missing": []}
    results = []
    for fault, observed, expected in (
            ("none", True, {"outcome": "passed"}),
            ("discard-write", True, {"outcome": "failed", "ui": "passed", "persistence": "failed", "matching_rows": 0}),
            ("collateral-delete", True, {"outcome": "failed", "persistence": "passed", "changes": deleted}),
            ("none", False, {"outcome": "inconclusive", "reason": "unavailable"})):
        device.reset()
        device.start(actor="A", note=17, seed=SEED, fault=fault)
        change = ["A", "notes", 17, "text", "insert"]
        check = durable_result.freeze({
            "assignment": assignment, "ui_assertion": "ui.saved", "ui_source": "notes-screen",
            "observer": "host-database-copy", "actor": "A", "resource_key": 17,
            "expected_revision": 2, "expected_count": 1,
            "changes": {"before": _inventory(device.database()), "allow": [change], "required": [change]}})
        device.type_draft("draft-B01")
        device.tap("save", expect="Saved")
        shown = device.screen()
        device.stop()
        observation = None
        if observed:
            tables = device.database()
            revision = int(dict(tables["meta"])["revision"])
            count = sum(row[:3] == ("A", 17, revision) for row in tables["notes"])
            observation = {"assignment": assignment, "source": "host-database-copy", "reopened": True, "actor": "A",
                           "resource_key": 17, "revision": revision, "count": count, "after": _inventory(tables)}
        decision = check(dict(assignment, status="passed", assertions=[{"id": "ui.saved", "status": "passed"}]),
                         observation)
        device.start(actor="A", note=17, seed=SEED)
        results.append(_result(fault if observed else "observer-unavailable", expected, decision, {
            "screen_after_save": {key: shown[key] for key in ("status", "stored")},
            "screen_after_reopening": {"stored": device.screen()["stored"]}}))
    return results


class LiveDisconnect:
    """H01 on the device. The app's own outbox recovers. This driver only submits once."""

    offline_only = False

    def __init__(self, device: NotesDevice, recovery: str):
        self.device = device
        self.fault = {"reconcile": "none"}.get(recovery, recovery)
        self.socket = f"ashnazg-notes-{os.getpid()}"

    def setup_session(self, run_id, fault):
        self.temporary = tempfile.TemporaryDirectory(prefix="ashnazg-notes-service-")
        self.service = NotesService(Path(self.temporary.name), fault)
        _reverse(self.device, self.socket, self.service)
        self.device.reset()
        self.device.start(actor="A", note=17, seed=SEED, fault=self.fault, service=self.socket)
        return {"run_id": run_id}

    def submit_edit(self, session, edit):
        self.device.type_draft(edit["value"])
        self.device.tap("save", expect="Saved")
        return {"driver_writes": sum(action == "tap:notes_save" for _, action in self.device.events)}

    def wait_fault(self, session, deadline_ms):
        return (commit_disconnect.PHASES[self.service.fault]
                if self.service.wait_cut(deadline_ms / 1000) else "timeout")

    def observe(self, session):
        screen = self.device.screen()
        return {"pending": int(screen["pending"]), "value": screen["stored"],
                "outbox": [row[0] for row in self.device.database()["outbox"]]}

    def read_commits(self, session):
        return [{"operation_id": row["operation"], "resource_key": row["note"], "value": row["body"]}
                for row in self.service.commits()]

    def reconnect(self, session):
        self.service.reconnect()

    def wait_settled(self, session, deadline_ms):
        try:
            self.device.wait_for("the outbox to clear", lambda screen: screen.get("pending") == "0", deadline_ms / 1000)
        except IntegrationFailure:
            return False
        return True

    def cleanup_session(self, session):
        self.device.stop()
        self.service.close()
        self.temporary.cleanup()
        return _unreverse(self.device, self.socket)


def _reverse(device: NotesDevice, name: str, service: NotesService) -> None:
    device.harness.adb_cmd("reverse", "--no-rebind", f"localabstract:{name}", f"tcp:{service.port}")


def _unreverse(device: NotesDevice, name: str) -> bool:
    device.harness.adb_cmd("reverse", "--remove", f"localabstract:{name}", check=False)
    return name not in device.harness.adb_cmd("reverse", "--list").stdout


def check_commit_disconnect(device: NotesDevice) -> list[dict[str, Any]]:
    results = []
    for fault, recovery, expected, deadline in (
            ("none", "reconcile", {"outcome": "passed"}, ALLOWED_DEADLINE_MS),
            ("disconnect_after_commit", "reconcile", {"outcome": "passed"}, ALLOWED_DEADLINE_MS),
            ("disconnect_before_commit", "reconcile", {"outcome": "passed"}, ALLOWED_DEADLINE_MS),
            ("disconnect_after_commit", "resend-new-operation",
             {"outcome": "failed", "reasons": ["duplicate_commit"]}, ALLOWED_DEADLINE_MS),
            ("disconnect_after_commit", "never-reconcile",
             {"outcome": "failed", "reasons": ["stuck_pending"]}, STUCK_DEADLINE_MS)):
        report = commit_disconnect.run({
            "schema": 1, "run_id": "live-disconnect", "allow_live_execution": True,
            "edit": {"id": "E", "type": "save_note", "resource_key": 17, "value": "draft-E"},
            "fault": fault, "reconnect": True, "deadline_ms": deadline}, LiveDisconnect(device, recovery), live=True)
        results.append(_result(f"{fault}/{recovery}", expected, report))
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
    return [_result(fault, expected, process_restore.run(request, LiveRestore(device, fault), live=True))
            for fault, expected in (("none", {"outcome": "passed"}),
                                    ("wrong-owner", {"outcome": "failed", "reasons": ["wrong_owner"]}),
                                    ("lose-draft", {"outcome": "failed", "reasons": ["lost_draft"]}),
                                    ("resubmit-on-restore",
                                     {"outcome": "failed", "reasons": ["unexpected_submission"]}))]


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
    results = screen.get("results")
    fields = {"draft": screen.get("query"), "filter": screen.get("filter"),
              "entities": [] if results in (None, "none") else [int(item) for item in results.split(",")]}
    return {"screen": screen["screen"], "seed": int(dict(tables["meta"])["seed"]),
            "dataset_sha256": sha(encode([tables["catalog"], tables["notes"], tables["submissions"]])),
            "fields": fields}


def check_detour(device: NotesDevice) -> list[dict[str, Any]]:
    """E02: opening Help on the way must not change the search."""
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
        results.append(_result(fault, expected, decision, {
            "baseline_result": journeys[0].states[-1]["fields"], "detour_result": journeys[1].states[-1]["fields"]}))
    return results


def check_route_coverage(device: NotesDevice) -> list[dict[str, Any]]:
    """F07: a direct write and a real Save reach the same state, and only one proves the button."""
    runs, states = [], {}
    for route in ("ui", "service_write"):
        name = f"ashnazg-routes-{os.getpid()}"
        with tempfile.TemporaryDirectory(prefix="ashnazg-notes-service-") as directory, \
                NotesService(Path(directory)) as service:
            _reverse(device, name, service)
            try:
                device.reset()
                if route == "service_write":
                    device.service_write(service, "A", 17, "draft-F07")
                device.start(actor="A", note=17, seed=SEED, service=name)
                if route == "ui":
                    device.type_draft("draft-F07")
                    device.tap("save", expect="Saved")
                screen = device.wait_for("the saved note", lambda screen: screen.get("stored") == "draft-F07"
                                         and screen.get("pending") == "0" and bool(service.commits()))
                device.stop()
                stored = [row[3] for row in device.database()["notes"] if row[:2] == ("A", 17)]
                states[route] = {
                    "service": [[row["actor"], row["note"], row["body"]] for row in service.commits()],
                    "screen": screen["stored"], "pending": screen["pending"], "device": stored}
            finally:
                removed = _unreverse(device, name)
            if not removed:
                raise IntegrationFailure("the test socket was not removed")
        runs.append({"run_id": route.replace("_", "-"), "label": f"route {route}", "adapter_events": [
            {"event_id": f"{route}-{index}", "step_id": "save", "goal_id": "save-note", "recorded_by": "adapter_boundary",
             "route": used, "action": action, "is_seeding": False, "observed_effect": True}
            for index, (used, action) in enumerate(device.events)]})
    if states["ui"] != states["service_write"] or states["ui"]["service"] != [["A", 17, "draft-F07"]]:
        raise IntegrationFailure("the two routes did not reach the same fixture state")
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
    """Run the selected checks. The caller owns the harness, the agent and the device."""
    report: dict[str, Any] = {"schema": 1, "execution_kind": "live_android_notes", "live_execution": "performed",
                              "api_level": client.call("ping")["apiLevel"], "seed": SEED, "checks": {}}
    with tempfile.TemporaryDirectory(prefix="ashnazg-notes-") as directory:
        device = NotesDevice(harness, client, Path(directory))
        try:
            for name in checks:
                started = time.monotonic()
                cases = CHECKS[name](device)
                report["checks"][name] = {"seconds": round(time.monotonic() - started, 1), "cases": cases}
        finally:
            harness.adb_cmd("shell", "am", "force-stop", PACKAGE, check=False)
    mismatches = [f"{name}/{case['case']}" for name, check in report["checks"].items() for case in check["cases"]
                  if not case["as_expected"]]
    report["status"] = "failed" if mismatches else "passed"
    report["mismatches"] = mismatches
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
    harness = DeviceHarness(local_port=0)
    try:
        harness.wait_for_stable_configuration()
        harness.start(*artifact_apks(args.root))
        client = RpcClient(harness.token, local_port=harness.local_port)
        try:
            report = verify(harness, client, args.output, tuple(args.check or CHECKS))
        finally:
            client.close()
    except (IntegrationFailure, RuntimeError, OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        print(f"android-notes: {exc}", file=sys.stderr)
        return 1
    finally:
        harness.cleanup()
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
