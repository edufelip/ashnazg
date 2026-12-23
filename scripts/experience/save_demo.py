"""Offline three-mode save demo tying B01, B02 and L01 together without devices."""

from __future__ import annotations

import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

from ..android_simulated_services import service_receipt
from ..suite_io import encode, sha
from .contracts import _safe_parent, identifier, resource_key
from .durable_result import freeze
from .explain_run import evaluate as evaluate_explanation
from .explain_run import render_text
from .replay import contains_credential_literal

MODES = ("persist", "discard", "unavailable")
_ROUTE_RE = re.compile(r"/[A-Za-z0-9_./-]{0,127}\Z")
_VALUE_RE = re.compile(r"[A-Za-z0-9 _.:-]{1,128}\Z")
_REQUEST_KEYS = {
    "schema",
    "mode",
    "modes",
    "case_id",
    "actor",
    "unrelated_actor",
    "collection",
    "resource_key",
    "field",
    "saved_value",
    "unrelated_value",
    "route",
    "service_id",
    "http_requests",
}
_UI_ASSERTION = "ui.saved_toast"
_UI_SOURCE = "demo-ui-cache"
_OBSERVER_SOURCE = "demo-store-ro"


def default_request(mode: str = "discard") -> dict[str, Any]:
    """Return the default synthetic demo request for one mode."""

    if mode not in MODES:
        raise ValueError("mode must be persist, discard, or unavailable")
    return {
        "schema": 1,
        "mode": mode,
        "case_id": "demo.record.survives-reopen",
        "actor": "A",
        "unrelated_actor": "B",
        "collection": "records",
        "resource_key": 17,
        "field": "status",
        "saved_value": "saved",
        "unrelated_value": "kept",
        "route": "/records/save",
        "service_id": "demo-store",
        "http_requests": 1,
    }


def _validate_value(value: Any, name: str) -> str:
    if not isinstance(value, str) or _VALUE_RE.fullmatch(value) is None or contains_credential_literal(value):
        raise ValueError(f"invalid {name}")
    return value


def _validate_route(value: Any) -> str:
    if (
        not isinstance(value, str)
        or _ROUTE_RE.fullmatch(value) is None
        or ".." in value.split("/")
        or contains_credential_literal(value)
    ):
        raise ValueError("route must be a safe relative HTTP path")
    return value


def _parse_spec(request: Any) -> tuple[dict[str, Any], list[str], bool]:
    if not isinstance(request, dict) or request.keys() - _REQUEST_KEYS:
        raise ValueError("invalid save demo request")
    if type(request.get("schema")) is not int or request["schema"] != 1:
        raise ValueError("save demo request requires schema 1")

    has_mode = "mode" in request and request["mode"] is not None
    has_modes = "modes" in request and request["modes"] is not None
    if has_mode == has_modes:
        raise ValueError("provide exactly one of mode or modes")

    if has_mode:
        mode = request["mode"]
        if mode not in MODES:
            raise ValueError("mode must be persist, discard, or unavailable")
        modes = [mode]
        batch = False
    else:
        raw_modes = request["modes"]
        if not isinstance(raw_modes, list) or not raw_modes:
            raise ValueError("modes must be a non-empty list")
        modes = []
        for item in raw_modes:
            if item not in MODES or item in modes:
                raise ValueError("modes must contain unique valid mode names")
            modes.append(item)
        batch = True

    case_id = identifier(request.get("case_id", "demo.record.survives-reopen"))
    actor = identifier(request.get("actor", "A"))
    unrelated_actor = identifier(request.get("unrelated_actor", "B"))
    if actor == unrelated_actor:
        raise ValueError("actor and unrelated_actor must differ")
    collection = identifier(request.get("collection", "records"))
    key = resource_key(request.get("resource_key", 17))
    field = identifier(request.get("field", "status"))
    service_id = identifier(request.get("service_id", "demo-store"))
    if contains_credential_literal([case_id, actor, unrelated_actor, collection, key, field, service_id]):
        raise ValueError("credential-like identifier in save demo request")

    saved_value = _validate_value(request.get("saved_value", "saved"), "saved_value")
    unrelated_value = _validate_value(request.get("unrelated_value", "kept"), "unrelated_value")
    route = _validate_route(request.get("route", "/records/save"))

    http_requests = request.get("http_requests", 1)
    if type(http_requests) is not int or not 1 <= http_requests <= 10:
        raise ValueError("http_requests must be an integer between 1 and 10")

    spec = {
        "case_id": case_id,
        "actor": actor,
        "unrelated_actor": unrelated_actor,
        "collection": collection,
        "resource_key": key,
        "field": field,
        "saved_value": saved_value,
        "unrelated_value": unrelated_value,
        "route": route,
        "service_id": service_id,
        "http_requests": http_requests,
    }
    return spec, modes, batch


class _MemoryStore:
    """In-memory fixture store with explicit writer close and independent read-only reopen."""

    def __init__(self) -> None:
        self._records: list[tuple[str, str, int | str, str, str, int]] = []
        self._watermark = 1
        self._writer_closed = False

    def seed_unrelated(self, actor: str, collection: str, key: int | str, field: str, value: str) -> None:
        self._records.append((actor, collection, key, field, value, 1))

    def snapshot_inventory(self) -> dict[str, Any]:
        rows = [[a, c, k, f, v] for a, c, k, f, v, _ in self._records]
        return {"complete": True, "count": len(rows), "rows": rows}

    def save_and_close(
        self,
        actor: str,
        collection: str,
        key: int | str,
        field: str,
        value: str,
        *,
        commit: bool,
    ) -> None:
        if commit:
            self._records.append((actor, collection, key, field, value, 2))
        self._watermark = 2
        self._writer_closed = True

    def reopen_read_only(
        self,
        actor: str,
        collection: str,
        key: int | str,
        expected_revision: int,
    ) -> tuple[int, int, dict[str, Any]]:
        if not self._writer_closed:
            raise ValueError("writer must close before independent reopen")
        matching = sum(
            1
            for a, c, k, _, _, rev in self._records
            if a == actor and c == collection and type(k) is type(key) and k == key and rev == expected_revision
        )
        return self._watermark, matching, self.snapshot_inventory()


class _SqliteStore:
    """Temporary SQLite fixture store closed after write and reopened with mode=ro."""

    def __init__(self, path: Path) -> None:
        if path.exists() or path.is_symlink():
            raise ValueError("SQLite demo path must be a fresh non-symlink file")
        absolute = path if path.is_absolute() else Path.cwd() / path
        _safe_parent(absolute)
        if absolute.exists() or absolute.is_symlink():
            raise ValueError("SQLite demo path must be a fresh non-symlink file")
        self._path = absolute
        self._writer_closed = False
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute(
                "CREATE TABLE records("
                "actor TEXT NOT NULL, collection TEXT NOT NULL, "
                "key_kind TEXT NOT NULL, key_value TEXT NOT NULL, "
                "field TEXT NOT NULL, value TEXT NOT NULL, revision INTEGER NOT NULL, "
                "PRIMARY KEY(actor, collection, key_kind, key_value, field))"
            )
            db.execute("CREATE TABLE watermark(revision INTEGER NOT NULL)")
            db.execute("INSERT INTO watermark VALUES (1)")

    @staticmethod
    def _encode_key(key: int | str) -> tuple[str, str]:
        return ("int", str(key)) if type(key) is int else ("str", key)

    @staticmethod
    def _decode_key(kind: str, raw: str) -> int | str:
        return int(raw) if kind == "int" else raw

    def seed_unrelated(self, actor: str, collection: str, key: int | str, field: str, value: str) -> None:
        key_kind, key_value = self._encode_key(key)
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute(
                "INSERT INTO records VALUES (?, ?, ?, ?, ?, ?, 1)",
                (actor, collection, key_kind, key_value, field, value),
            )

    def _read_inventory(self, connection: sqlite3.Connection) -> dict[str, Any]:
        rows = [
            [actor, collection, self._decode_key(key_kind, key_value), field, value]
            for actor, collection, key_kind, key_value, field, value in connection.execute(
                "SELECT actor, collection, key_kind, key_value, field, value "
                "FROM records ORDER BY actor, collection, key_kind, key_value, field"
            ).fetchall()
        ]
        return {"complete": True, "count": len(rows), "rows": rows}

    def snapshot_inventory(self) -> dict[str, Any]:
        with closing(sqlite3.connect(self._path.as_uri() + "?mode=ro", uri=True)) as reader:
            return self._read_inventory(reader)

    def save_and_close(
        self,
        actor: str,
        collection: str,
        key: int | str,
        field: str,
        value: str,
        *,
        commit: bool,
    ) -> None:
        key_kind, key_value = self._encode_key(key)
        with closing(sqlite3.connect(self._path)) as db, db:
            if commit:
                db.execute(
                    "INSERT INTO records VALUES (?, ?, ?, ?, ?, ?, 2)",
                    (actor, collection, key_kind, key_value, field, value),
                )
            db.execute("UPDATE watermark SET revision = 2")
        self._writer_closed = True

    def reopen_read_only(
        self,
        actor: str,
        collection: str,
        key: int | str,
        expected_revision: int,
    ) -> tuple[int, int, dict[str, Any]]:
        if not self._writer_closed:
            raise ValueError("writer must close before independent reopen")
        key_kind, key_value = self._encode_key(key)
        before_bytes = self._path.read_bytes()
        with closing(sqlite3.connect(self._path.as_uri() + "?mode=ro", uri=True)) as reader:
            (revision,) = reader.execute("SELECT revision FROM watermark").fetchone()
            (matching,) = reader.execute(
                "SELECT count(*) FROM records "
                "WHERE actor = ? AND collection = ? AND key_kind = ? AND key_value = ? AND revision = ?",
                (actor, collection, key_kind, key_value, expected_revision),
            ).fetchone()
            after_inventory = self._read_inventory(reader)
        if self._path.read_bytes() != before_bytes:
            raise ValueError("read-only reopen unexpectedly mutated fixture bytes")
        return revision, matching, after_inventory


def _run_one_mode(spec: dict[str, Any], mode: str, store: _MemoryStore | _SqliteStore) -> dict[str, Any]:
    actor = spec["actor"]
    unrelated_actor = spec["unrelated_actor"]
    collection = spec["collection"]
    key = spec["resource_key"]
    field = spec["field"]
    saved_value = spec["saved_value"]
    unrelated_value = spec["unrelated_value"]

    store.seed_unrelated(unrelated_actor, collection, key, field, unrelated_value)
    before_inventory = store.snapshot_inventory()

    manifest_sha256 = sha(encode({"spec": spec, "mode": mode}))
    assignment = {
        "run_id": f"save-demo-{mode}",
        "manifest_sha256": manifest_sha256,
        "case_id": spec["case_id"],
        "replica": 0,
        "attempt": 1,
        "worker_id": "demo-worker",
        "session_id": f"demo-session-{mode}",
        "generation": 1,
        "backend": "simulated",
        "mode": "demo",
    }
    expected_edit = [actor, collection, key, field, "insert"]
    plan = {
        "assignment": assignment,
        "ui_assertion": _UI_ASSERTION,
        "ui_source": _UI_SOURCE,
        "observer": _OBSERVER_SOURCE,
        "actor": actor,
        "resource_key": key,
        "expected_revision": 2,
        "expected_count": 1,
        "changes": {
            "before": before_inventory,
            "allow": [expected_edit],
            "required": [expected_edit],
        },
    }
    check = freeze(plan)

    # Every mode displays Saved in the fake UI and returns HTTP 200 from the simulated service.
    store.save_and_close(actor, collection, key, field, saved_value, commit=(mode == "persist"))
    service = service_receipt(
        spec["service_id"],
        [{"route": spec["route"], "status": 200} for _ in range(spec["http_requests"])],
    )
    receipt = dict(
        assignment,
        schema=1,
        status="passed",
        assertions=[{"id": _UI_ASSERTION, "status": "passed"}],
        diagnostics=[],
    )

    if mode == "unavailable":
        observation: dict[str, Any] = {"unavailable": True}
    else:
        revision, matching, after_inventory = store.reopen_read_only(actor, collection, key, 2)
        observation = {
            "assignment": assignment,
            "source": _OBSERVER_SOURCE,
            "reopened": True,
            "actor": actor,
            "resource_key": key,
            "revision": revision,
            "count": matching,
            "after": after_inventory,
        }

    outcome_report = check(receipt, observation)
    explanation = evaluate_explanation(
        {
            "schema": 1,
            "provenance": "fixture_evidence",
            "receipt": receipt,
            "outcome_report": outcome_report,
            "cleanup": "verified",
        }
    )
    explanation_text = render_text(explanation)

    return {
        "schema": 1,
        "simulated": True,
        "execution_kind": "offline_save_demo",
        "live_backend": False,
        "live_execution": "not_performed",
        "mode": mode,
        "ui_toast": "Saved",
        "service": service,
        "outcome": outcome_report["outcome"],
        "outcome_report": outcome_report,
        "explanation": explanation,
        "explanation_text": explanation_text,
    }


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Run the offline save demo purely in memory for one mode or a list of modes."""

    spec, modes, batch = _parse_spec(request)
    results = [_run_one_mode(spec, mode, _MemoryStore()) for mode in modes]
    if not batch:
        return results[0]
    return {
        "schema": 1,
        "simulated": True,
        "execution_kind": "offline_save_demo",
        "live_backend": False,
        "live_execution": "not_performed",
        "modes": modes,
        "outcomes": [item["outcome"] for item in results],
        "results": results,
    }


def run_sqlite_demo(request: dict[str, Any], db_path: str | Path) -> dict[str, Any]:
    """Run the save demo backed by a real temporary SQLite file reopened read-only."""

    spec, modes, batch = _parse_spec(request)
    if batch:
        raw_base = Path(db_path)
        if raw_base.is_symlink():
            raise ValueError("SQLite demo directory must not be a symlink")
        base = raw_base if raw_base.is_absolute() else Path.cwd() / raw_base
        if base.exists() and not base.is_dir():
            raise ValueError("batch SQLite demo requires a directory path")
        results = [
            _run_one_mode(spec, mode, _SqliteStore(base / f"demo-{mode}.sqlite"))
            for mode in modes
        ]
        return {
            "schema": 1,
            "simulated": True,
            "execution_kind": "offline_save_demo",
            "live_backend": False,
            "live_execution": "not_performed",
            "modes": modes,
            "outcomes": [item["outcome"] for item in results],
            "results": results,
        }
    return _run_one_mode(spec, modes[0], _SqliteStore(Path(db_path)))


def run_temp_sqlite_demo(request: dict[str, Any]) -> dict[str, Any]:
    """Run the SQLite-backed save demo inside an isolated private temporary directory."""

    spec, modes, batch = _parse_spec(request)
    with tempfile.TemporaryDirectory(prefix="ashnazg-save-demo-") as tmp:
        # Resolve OS temp-root symlinks (e.g. macOS /var -> /private/var) while
        # still rejecting symlinks on caller-supplied paths in run_sqlite_demo.
        root = Path(tmp).resolve()
        target = root if batch else root / f"demo-{modes[0]}.sqlite"
        return run_sqlite_demo(request, target)
