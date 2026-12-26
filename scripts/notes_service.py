"""A loopback notes service that can cut one connection at a declared point.

It is a test fixture. Each request is one JSON line on its own connection. A commit is stored
before the reply is written, so a cut connection leaves the client unsure and the database sure.
"""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import socketserver
import sqlite3
import threading

FAULTS = ("none", "disconnect_after_commit", "disconnect_before_commit")
MAX_LINE = 64 * 1024
TIMEOUT_SECONDS = 5


class _Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = False
    daemon_threads = True


class NotesService:
    """Commits each operation ID once and never serves anything beyond this machine."""

    def __init__(self, directory: Path, fault: str = "none"):
        if fault not in FAULTS:
            raise ValueError("unknown service fault")
        self.database = Path(directory) / "service.db"
        self.fault = fault
        self.requests: list[str] = []
        self._armed = fault != "none"
        self._offline = False
        self._cut = threading.Event()
        self._lock = threading.Lock()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("CREATE TABLE commits(sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
                       "operation TEXT UNIQUE, actor TEXT, note INTEGER, body TEXT)")
        service = self

        class Handler(socketserver.StreamRequestHandler):
            timeout = TIMEOUT_SECONDS

            def handle(self):
                service._handle(self.rfile, self.wfile)

        self._server = _Server(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(TIMEOUT_SECONDS)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def wait_cut(self, timeout: float) -> bool:
        return self._cut.wait(timeout)

    def reconnect(self) -> None:
        with self._lock:
            self._offline = False

    def commits(self) -> list[dict]:
        """Read the stored commits through a new read-only connection."""
        with closing(sqlite3.connect(f"file:{self.database}?mode=ro", uri=True)) as db:
            rows = db.execute("SELECT operation, actor, note, body FROM commits ORDER BY sequence").fetchall()
        return [dict(zip(("operation", "actor", "note", "body"), row)) for row in rows]

    def write(self, operation: str, actor: str, note: int, body: str) -> dict:
        """A direct service write, for the driver's own shortcut route."""
        with self._lock:
            return self._commit({"operation": operation, "actor": actor, "note": note, "body": body})

    def _handle(self, source, sink) -> None:
        with self._lock:
            if self._offline:
                return
        line = source.readline(MAX_LINE + 1)
        if not line.endswith(b"\n") or len(line) > MAX_LINE:
            return
        with self._lock:
            if self._offline:
                return
            try:
                reply = self._answer(json.loads(line))
            except (ValueError, KeyError, TypeError):
                reply = {"status": "refused"}
            if reply is None:
                return
        sink.write(json.dumps(reply).encode() + b"\n")

    def _answer(self, request: dict) -> dict | None:
        op = request["op"]
        self.requests.append(op)
        if op == "list":
            notes = {row["note"]: row["body"] for row in self.commits() if row["actor"] == request["actor"]}
            return {"status": "ok", "notes": [{"note": note, "body": body} for note, body in notes.items()]}
        if op == "status":
            known = any(row["operation"] == request["operation"] for row in self.commits())
            return {"status": "committed" if known else "unknown", "operation": request["operation"]}
        if op != "put":
            raise ValueError("unknown operation")
        if self._armed and self.fault == "disconnect_before_commit":
            return self._drop()
        reply = self._commit(request)
        if self._armed:
            return self._drop()
        return reply

    def _drop(self) -> None:
        self._armed = False
        self._offline = True
        self._cut.set()

    def _commit(self, request: dict) -> dict:
        row = tuple(request[key] for key in ("operation", "actor", "note", "body"))
        if not all(isinstance(row[i], str) for i in (0, 1, 3)) or type(row[2]) is not int:
            raise ValueError("invalid write")
        with closing(sqlite3.connect(self.database)) as db, db:
            known = db.execute("SELECT operation, actor, note, body FROM commits WHERE operation=?", row[:1]).fetchone()
            if known is None:
                db.execute("INSERT INTO commits(operation, actor, note, body) VALUES(?,?,?,?)", row)
            elif known != row:
                return {"status": "conflict", "operation": row[0]}
        return {"status": "committed", "operation": row[0]}
