"""The Android notes fixture and the adb commands around it, in memory.

It follows `NotesActivity`, `NotesStore` and `NotesSync`, including their deliberate defects, and
talks to the real loopback service. `bug` adds a defect that the Android fixture does not have, so a
test can ask whether a live check would notice it.
"""

from contextlib import closing
import json
from pathlib import Path
import re
import socket
import sqlite3
from types import SimpleNamespace
import uuid

from scripts.integration import IntegrationFailure, RpcFailure

PACKAGE = "dev.ashnazg.fixture"
NO_WINDOW = {"code": -32000, "message": "no active accessibility window"}


class Clock:
    """Time that only passes when the code under test sleeps."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class NotesPhone:
    def __init__(self, directory, bug="none", clock=None):
        self.path = Path(directory) / "phone.db"
        self.bug = bug
        self.clock = clock or Clock()
        self.retry_at = 0.0  # with the bug "slow-retry", a lost connection is tried again only after six seconds
        self.launched_fixtures = set()
        self.forwards = {"localabstract:someone-else": "tcp:9"}  # another tool's, never ours to remove
        self.commands = []
        self.calls = 0
        self.launches = 0
        self.pid = self.app = self.saved_state = self.intent = None
        self.foreground = False
        self.fail = {}  # a command's first words, or an RPC method, mapped to the error it raises

    # adb

    def adb_cmd(self, *command, check=True, timeout=None, text=True):
        self.commands.append(command)
        for words, error in self.fail.items():
            if command[:len(words)] == words:
                raise error
        if command[0] == "exec-out":
            assert command[1].startswith(f"run-as {PACKAGE} sh -c 'cat databases/notes.db; echo; ls databases; cat "), command
            data = self.path.read_bytes()
            return SimpleNamespace(stdout=data + b"\nnotes.db\n" + data)
        if command[0] == "reverse":
            return SimpleNamespace(stdout=self._reverse(*command[1:]))
        return SimpleNamespace(stdout=self._shell(*command[1:]) or "")

    def _reverse(self, action, *names):
        if action == "--no-rebind":
            self.forwards[names[0]] = names[1]
        elif action == "--remove":
            if self.bug != "keeps-forwards":
                self.forwards.pop(names[0], None)
        elif action == "--list":
            return "".join(f"host-1 {name} {target}\n" for name, target in self.forwards.items())
        else:
            raise AssertionError(f"unexpected reverse {action}")
        return ""

    def _shell(self, *command):
        if command[:2] == ("am", "start"):
            return self._start(command)
        if command[:2] == ("cat", f"/proc/{self.pid}/stat"):
            return f"{self.pid} (notes) S " + " ".join(str(self.pid) for _ in range(40))
        if command == ("dumpsys", "activity", "activities"):
            notes = f"ActivityRecord{{1 u0 {PACKAGE}/.NotesActivity t{self.launches}}}"
            top = notes if self.foreground else "ActivityRecord{2 u0 com.example.launcher/.Home t1}"
            listed = f"  Hist #0: {notes}\n" if self.intent else ""
            return "" if self.bug == "empty-dump" else f"{listed}  topResumedActivity={top}\n"
        if command == ("input", "keyevent", "KEYCODE_HOME"):
            self.foreground = self.bug == "ignores-home"
            self.saved_state = {name: self.app[name] for name in ("screen", "owner", "note", "draft", "query",
                                                                  "filter", "results")}
            return ""
        if command == (f"pidof {PACKAGE}; echo exit=$?",):
            return self.pidof()
        assert command[-1] == PACKAGE, command
        if command[:2] == ("am", "kill"):
            self.pid = self.pid if self.foreground else None
        elif command[:2] in (("am", "force-stop"), ("pm", "clear")):
            self.pid = self.app = self.saved_state = self.intent = None
            self.foreground = False
            if command[0] == "pm":
                self.path.unlink(missing_ok=True)
                return "Success\n"
        else:
            raise AssertionError(command)
        return ""

    def pidof(self):
        return f"{self.pid}\nexit=0\n" if self.pid else "exit=1\n"

    def _start(self, command):
        extras = {name: int(value) if kind == "--ei" else value
                  for kind, name, value in zip(command[5::3], command[6::3], command[7::3])}
        self.foreground = True
        if self.pid:
            return ""
        # An existing task is restored with the intent that first started it.
        restored, self.saved_state = self.saved_state, None
        self.intent = self.intent if restored else extras
        self.launches += not restored
        self.pid = 1000 + len(self.commands)
        self._create(self.intent, restored)
        return ""

    # the app

    def _create(self, intent, restored):
        app = self.app = {"screen": intent.get("screen", "Editor"), "owner": intent.get("actor", "A"),
                          "note": intent.get("note", 17), "fault": intent.get("fault", "none"),
                          "service": intent.get("service"), "draft": "", "query": "none", "filter": "red",
                          "results": "none", "saved": False, "pulled": False}
        self.actor = app["owner"]
        if not self.path.exists():
            self._create_database(self.actor, intent.get("seed", 0))
        elif not restored and self.bug == "forgets-on-restart":
            self._sql("DELETE FROM notes WHERE actor='A' AND id=17")
        if restored:
            app.update(restored)
            if app["fault"] == "wrong-owner":
                app["owner"] = "B"
            if app["fault"] == "lose-draft":
                app["draft"] = ""
        app["stored"] = self._stored(app["owner"])
        if self.bug == "blank-after-restart" and self._sql("SELECT * FROM submissions"):
            app["stored"] = "none"
        if restored and app["fault"] == "resubmit-on-restore":
            self._save()

    def _create_database(self, actor, seed):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("CREATE TABLE meta(key, value); CREATE TABLE notes(actor, id, revision, body,"
                             " PRIMARY KEY(actor, id)); CREATE TABLE submissions(sequence INTEGER PRIMARY KEY, actor,"
                             " id); CREATE TABLE outbox(operation, actor, id, body, uncertain);"
                             "CREATE TABLE catalog(id, word, color);")
            db.executemany("INSERT INTO meta VALUES(?,?)", [("namespace", str(uuid.uuid4())), ("seed", str(seed)),
                                                            ("revision", "1")])
            db.executemany("INSERT INTO notes VALUES(?,?,1,?)", [(actor, 18, "Unrelated note"),
                                                                 ("B", 17, "Another owner's note")])
            base = seed % 7 * 10
            db.executemany("INSERT INTO catalog VALUES(?,?,?)", [
                (base + 1, "coat", "red"), (base + 2, "coat", "blue"), (base + 7, "coat", "blue"),
                (base + 8, "coat", "red"), (base + 9, "boot", "blue")])

    def _sql(self, query, *arguments):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(query, arguments).fetchall()

    def _stored(self, owner):
        rows = self._sql("SELECT body FROM notes WHERE actor=? AND id=?", owner, self.app["note"])
        return rows[0][0] if rows else "none"

    def _written(self, body):
        return body + "!" if self.bug == "saves-other-text" else body

    def _save(self):
        app = self.app
        revision = int(self._sql("SELECT value FROM meta WHERE key='revision'")[0][0]) + 1
        self._sql("UPDATE meta SET value=? WHERE key='revision'", str(revision))
        self._sql("INSERT INTO submissions(actor, id) VALUES(?,?)", self.actor, app["note"])
        body = self._written(app["draft"])
        if app["fault"] != "discard-write":
            self._sql("REPLACE INTO notes VALUES(?,?,?,?)", self.actor, app["note"], revision, body)
        if app["fault"] == "collateral-delete":
            self._sql("DELETE FROM notes WHERE actor<>?", self.actor)
        if app["service"]:
            self._sql("INSERT INTO outbox VALUES(?,?,?,?,0)", str(uuid.uuid4()),
                      "B" if self.bug == "sends-as-other-owner" else self.actor, app["note"], app["draft"])
        app["saved"], app["stored"] = True, "other" if self.bug == "shows-other-text" else app["draft"]
        self._sync()

    def _request(self, **body):
        target = self.forwards.get(f"localabstract:{self.app['service']}")
        if target is None:
            raise OSError("no forward")
        with socket.create_connection(("127.0.0.1", int(target.removeprefix("tcp:"))), 5) as link:
            link.sendall(json.dumps(body).encode() + b"\n")
            line = link.makefile("rb").readline()
        if not line:
            raise OSError("cut off")
        return json.loads(line)

    def _sync(self):
        app = self.app
        if not app["service"] or self.clock.now < self.retry_at:
            return
        try:
            if not app["pulled"]:
                notes = self._request(op="list", actor=self.actor)["notes"]
                for note in notes:
                    if not self._sql("SELECT * FROM outbox"):
                        self._sql("REPLACE INTO notes VALUES(?,?,1,?)", self.actor, note["note"],
                                  self._written(note["body"]))
                        app["stored"] = note["body"]
                app["pulled"] = True
            for operation, actor, note, body, uncertain in self._sql("SELECT * FROM outbox"):
                if uncertain and app["fault"] == "never-reconcile":
                    return
                if uncertain and app["fault"] == "resend-new-operation":
                    renamed = str(uuid.uuid4())
                    self._sql("UPDATE outbox SET operation=? WHERE operation=?", renamed, operation)
                    operation = renamed
                elif uncertain and self._request(op="status", operation=operation)["status"] == "committed":
                    self._sql("DELETE FROM outbox WHERE operation=?", operation)
                    continue
                self._sql("UPDATE outbox SET uncertain=1 WHERE operation=?", operation)
                self._request(op="put", operation=operation, actor=actor, note=note, body=body)
                self._sql("DELETE FROM outbox WHERE operation=?", operation)
        except OSError:  # still in the outbox
            self.retry_at = self.clock.now + (6 if self.bug == "slow-retry" else 0)

    # the agent

    def call(self, method, params=None):
        self.calls += 1
        error = self.fail.get(method)
        if error:
            raise error
        if method == "ping":
            return {"apiLevel": 35}
        if method == "ui_act":
            return self._act(params)
        assert method == "ui_snapshot" and self.pid
        if self.bug == "slow-window" and self.calls % 2:
            raise RpcFailure(NO_WINDOW, method)
        self._sync()
        return {"nodes": [{"testId": f"{PACKAGE}:id/notes_{name}", "text": text}
                          for name, text in self._screen().items()]}

    def _screen(self):
        app = self.app
        if app["screen"] == "Help":
            return {"screen": "Help", "help_text": "Pick a word", "help_back": "Back"}
        if app["screen"] in ("Search", "Results"):
            shown = {"screen": app["screen"], "query": f"Query: {app['query']}", "filter": f"Filter: {app['filter']}",
                     "results": f"Results: {app['results']}", "query_coat": "Coat", "filter_blue": "Blue",
                     "help": "Open help", "search": "Find notes"}
            if self.bug == "no-result-list":
                del shown["results"]
            return shown
        pending = len(self._sql("SELECT * FROM outbox"))
        return {"screen": "Editor", "owner": f"Owner: {app['owner']}", "record": f"Note: {app['note']}",
                "stored": f"Stored: {app['stored']}", "draft": app["draft"], "save": "Save note",
                "status": "Saved" if app["saved"] else "Not saved", "pending": f"Pending: {pending}"}

    def _act(self, params):
        control = re.fullmatch(rf"{re.escape(PACKAGE)}:id/notes_(\w+)", params["target"]["testId"])[1]
        app = self.app
        if params["action"] == "type":
            app["draft"] = params["text"]
        elif control == "save":
            self._save()
        elif control == "query_coat":
            app["query"] = "coat"
        elif control == "filter_blue":
            app["filter"] = "blue"
        elif control == "help":
            app["screen"] = "Help"
        elif control == "help_back":
            app["screen"] = "Search"
            if app["fault"] == "help-resets-filter":
                app["filter"] = "red"
        elif control == "search":
            color = {"finds-other-color": "red", "finds-nothing": "green"}.get(self.bug, app["filter"])
            rows = self._sql("SELECT id FROM catalog WHERE word=? AND color=? ORDER BY id", app["query"], color)
            app["results"], app["screen"] = ",".join(str(row[0]) for row in rows) or "none", "Results"
        else:
            raise IntegrationFailure(f"no control {control}")
        shown = params.get("expect", {}).get("visible", {}).get("text")
        return {"dispatch": {"outcome": "accepted"}, "settled": True, "snapshot": {"nodes": []},
                "postcondition": {"matched": shown in self._screen().values()}}
