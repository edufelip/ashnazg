"""Read-only worker-grid rendering and suite-result inspection.

The runner result directory is untrusted, append-only evidence.  This module
only reads it and derives a view; it never acquires, releases, or mutates a
worker.
"""

from __future__ import annotations

import html
import time
from pathlib import Path
import re
from typing import Any, Mapping


GRID_FIELDS = ("worker_id", "owner_id", "branch", "step_id", "frame_id", "status")
_DISPLAY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}\Z")
_GRID_STATUSES = {"waiting", "pending", "running", "pending_cleanup", "stale", "passed", "failed",
                  "blocked", "inconclusive", "unsupported", "canceled", "infrastructure_error",
                  "failed_to_record"}


def render_grid(rows: list[Mapping[str, Any]], *, current_generations: Mapping[str, int] | None = None,
                current_generation: Mapping[str, int] | None = None) -> dict[str, Any]:
    """Render observed lease rows without exposing mutable controls.

    ``generation`` is accepted only as an input freshness marker and never
    appears in the public row.  A stale row is visible as ``stale``.
    """

    generations = current_generations if current_generations is not None else current_generation or {}
    workers: list[dict[str, Any]] = []
    for source in rows:
        if not isinstance(source, Mapping):
            raise ValueError("worker grid rows must be objects")
        row = {key: source.get(key) for key in GRID_FIELDS}
        if not isinstance(row["worker_id"], str) or not row["worker_id"]:
            raise ValueError("worker_id is required")
        for key in GRID_FIELDS:
            if row[key] is not None and (not isinstance(row[key], str) or _DISPLAY_ID.fullmatch(row[key]) is None):
                # A result directory is untrusted input.  Never echo arbitrary
                # worker output or a path into the read-only grid.
                row[key] = "<unknown>"
        if row["status"] not in _GRID_STATUSES:
            row["status"] = "inconclusive"
        observed = source.get("generation")
        expected = generations.get(row["worker_id"])
        if (expected is not None and observed != expected
                and row["status"] not in {"inconclusive", "infrastructure_error"}):
            row["status"] = "stale"
        workers.append(row)
    workers.sort(key=lambda row: (str(row["worker_id"]), str(row.get("branch") or ""), str(row.get("step_id") or "")))
    cells = "".join(
        "<tr>" + "".join(f"<td>{html.escape(str(row[key] or ''))}</td>" for key in GRID_FIELDS) + "</tr>"
        for row in workers
    )
    headers = "".join(f"<th>{html.escape(key)}</th>" for key in GRID_FIELDS)
    return {
        "schema": 1,
        "read_only": True,
        "workers": workers,
        "html": f"<table><thead><tr>{headers}</tr></thead><tbody>{cells}</tbody></table>",
    }


def load_grid(path, *, current_generations=None):
    if Path(path).is_dir():
        return load_runner_grid(path, current_generations=current_generations)
    from .contracts import read_json

    payload = read_json(path)
    rows = payload.get("workers", payload) if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise ValueError("worker grid input must contain workers")
    return render_grid(rows, current_generations=current_generations)


def _runner_json(path: Path, *, limit: int = 32 * 1024 * 1024):
    """Read a bounded runner artifact using the suite's no-follow reader."""

    from scripts.suite_io import decode, read

    return decode(read(path, limit))


def _runner_optional(root: Path, name: str):
    path = root / name
    if not path.exists():
        return None, None
    try:
        return _runner_json(path), None
    except (OSError, ValueError, TypeError, RecursionError):
        return None, f"malformed_{name.replace('/', '_')}"


def _display(value: Any) -> str | None:
    return value if isinstance(value, str) and _DISPLAY_ID.fullmatch(value) else None


def _recording_frame(root: Path, index: int) -> str | None:
    path = root / "recordings" / str(index) / "events.jsonl"
    if not path.exists():
        return None
    try:
        from scripts.suite_io import decode, read
        frame = None
        for line in read(path, 8 * 1024 * 1024).splitlines():
            if not line:
                continue
            event = decode(line)
            if isinstance(event, dict) and event.get("kind") == "frame":
                payload = event.get("payload")
                if isinstance(payload, dict):
                    frame = _display(payload.get("id"))
        return frame
    except (OSError, ValueError, TypeError, RecursionError):
        return None


def _runner_row(root: Path, index: int, entry: Any, branch: str | None,
                expected_identity: Mapping[str, Any] | None = None) -> tuple[dict[str, Any], list[str]]:
    issues: list[str] = []
    if not isinstance(entry, list) or len(entry) != 2 or not isinstance(entry[0], str) \
            or type(entry[1]) is not int or entry[1] < 0:
        return ({"worker_id": "<unknown>", "owner_id": None, "branch": branch,
                 "step_id": None, "frame_id": None, "status": "inconclusive"},
                [f"invalid_entry_{index}"])
    assigned, assigned_issue = _runner_optional(root, f"{index}.assigned")
    if assigned_issue:
        issues.append(assigned_issue)
    result, result_issue = _runner_optional(root, f"{index}.result")
    if result_issue:
        issues.append(result_issue)
    cleanup, cleanup_issue = _runner_optional(root, f"{index}.cleanup")
    if cleanup_issue:
        issues.append(cleanup_issue)
    worker_id = owner_id = None
    result_present = (root / f"{index}.result").exists() or (root / f"{index}.result").is_symlink()
    identity_ok = True
    if isinstance(assigned, dict) and expected_identity:
        for key, expected in expected_identity.items():
            if assigned.get(key) != expected:
                identity_ok = False
                issues.append(f"identity_mismatch_{index}_{key}")
        if not identity_ok:
            status = "inconclusive"
        else:
            status = None
    else:
        status = None
    if assigned is None:
        status = "inconclusive" if assigned_issue or result_issue or result_present else "pending"
        if result_present:
            issues.append(f"orphan_{index}_result")
    elif not isinstance(assigned, dict):
        status = "inconclusive"
        issues.append(f"invalid_{index}_assigned")
    elif assigned.get("tombstone"):
        status = _display(assigned.get("tombstone")) or "inconclusive"
        if result_present:
            status = "inconclusive"
            issues.append(f"tombstone_{index}_has_result")
    else:
        worker_id = _display(assigned.get("worker_id"))
        owner_id = _display(assigned.get("owner_id"))
        for source_name, source in (("result", result), ("cleanup", cleanup)):
            if isinstance(source, dict):
                for key in ("run_id", "manifest_sha256", "case_id", "replica", "attempt",
                            "worker_id", "owner_id", "session_id", "generation", "backend", "mode"):
                    if key in assigned and key in source and source.get(key) != assigned.get(key):
                        issues.append(f"identity_mismatch_{index}_{source_name}_{key}")
                        identity_ok = False
        if worker_id is None:
            status = "inconclusive"
            issues.append(f"missing_{index}_worker")
        elif not identity_ok:
            status = "inconclusive"
        elif result_issue:
            status = "inconclusive"
        elif result is None:
            status = "running"
        elif not isinstance(result, dict):
            status = "inconclusive"
            issues.append(f"invalid_{index}_result")
        elif cleanup_issue:
            status = "inconclusive"
        elif cleanup is None:
            # A worker result without verified disposal is not a completed row.
            status = "pending_cleanup"
        elif not isinstance(cleanup, dict) or cleanup.get("verified") is not True:
            status = "infrastructure_error"
        else:
            status = _display(result.get("status")) or "inconclusive"
    step_id = None
    if isinstance(result, dict):
        step_id = _display(result.get("failure_stage"))
        if step_id is None and isinstance(result.get("assertions"), list):
            for assertion in result["assertions"]:
                if isinstance(assertion, dict) and assertion.get("status") != "passed":
                    step_id = _display(assertion.get("id"))
                    break
    return ({"worker_id": worker_id or "<unknown>", "owner_id": owner_id,
             "branch": branch, "step_id": step_id, "frame_id": _recording_frame(root, index),
             "status": status, "generation": assigned.get("generation") if isinstance(assigned, dict) else None}, issues)


def load_runner_grid(root: str | Path, *, current_generations: Mapping[str, int] | None = None) -> dict[str, Any]:
    """Inspect a live or completed ``suite_runner`` result directory safely."""

    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("runner result directory must be a regular directory")
    manifest, issue = _runner_optional(root, "manifest.json")
    if issue:
        return {"schema": 1, "read_only": True, "source": "suite-runner", "state": "inconclusive",
                "workers": [], "issues": [issue], "html": "<table><tbody></tbody></table>"}
    if manifest is None:
        return {"schema": 1, "read_only": True, "source": "suite-runner", "state": "starting",
                "workers": [], "issues": [], "html": "<table><tbody></tbody></table>"}
    entries = manifest.get("entries") if isinstance(manifest, dict) else None
    if not isinstance(entries, list) or len(entries) > 100_000:
        return {"schema": 1, "read_only": True, "source": "suite-runner", "state": "inconclusive",
                "workers": [], "issues": ["invalid_manifest_entries"], "html": "<table><tbody></tbody></table>"}
    branch = _display(manifest.get("branch")) if isinstance(manifest, dict) else None
    expected_by_entry: dict[str, Any] = {}
    identity, identity_issue = _runner_optional(root, "identity.json")
    if identity_issue:
        issues = [identity_issue]
    else:
        issues = []
    manifest_digest = None
    try:
        from scripts.suite_io import read, sha
        manifest_digest = sha(read(root / "manifest.json", 32 * 1024 * 1024))
    except (OSError, ValueError, TypeError, RecursionError):
        issues.append("manifest_hash_unavailable")
    if isinstance(identity, dict) and isinstance(manifest, dict):
        run_id = manifest.get("run_id")
        manifest_sha256 = identity.get("manifest_sha256")
        if (isinstance(run_id, str) and isinstance(manifest_sha256, str)
                and manifest_sha256 == manifest_digest and identity.get("run_id") == run_id):
            expected_by_entry = {"run_id": run_id, "manifest_sha256": manifest_sha256}
        elif manifest.get("run_id") is not None or identity:
            issues.append("runner_identity_mismatch")
            expected_by_entry = {"run_id": "<invalid>", "manifest_sha256": "<invalid>"}
    rows: list[dict[str, Any]] = []
    for index, entry in enumerate(entries):
        expected = dict(expected_by_entry) if expected_by_entry else None
        if expected is not None and isinstance(entry, list) and len(entry) == 2:
            expected.update(case_id=entry[0], replica=entry[1], attempt=1)
        row, row_issues = _runner_row(root, index, entry, branch, expected)
        rows.append(row)
        issues.extend(row_issues)
    summary, summary_issue = _runner_optional(root, "summary.json")
    if summary_issue:
        issues.append(summary_issue)
    result = render_grid(rows, current_generations=current_generations)
    result.update(source="suite-runner", state="complete" if isinstance(summary, dict) else "running",
                  issues=sorted(set(issues)), live_execution="observed_read_only",
                  backend_control="not_performed", external_calls=0, mutations=False)
    return result


def watch_runner_grid(root: str | Path, *, iterations: int = 1, interval: float = 0.5,
                      sleep=time.sleep) -> list[dict[str, Any]]:
    """Take a bounded sequence of read-only snapshots while a run progresses."""

    if type(iterations) is not int or not 1 <= iterations <= 120:
        raise ValueError("iterations must be between 1 and 120")
    if isinstance(interval, bool) or not isinstance(interval, (int, float)) or not 0 <= interval <= 60:
        raise ValueError("interval must be between 0 and 60 seconds")
    snapshots = []
    for index in range(iterations):
        snapshots.append(load_runner_grid(root))
        if index + 1 < iterations and interval:
            sleep(interval)
    return snapshots

