"""Find the first failing revision with bounded, review-gated local trials.

The search itself is deliberately independent of Git and subprocesses.  An
adapter supplies one disposable checkout per revision, builds it once, and
runs the reviewed check more than once.  ``LocalGitAdapter`` is the only
adapter in this module which starts operating-system processes; it clones a
trusted local repository into ``TMPDIR`` and never checks out the caller's
working tree.

Importing this module performs no filesystem, subprocess, or network work.
"""

from __future__ import annotations

import argparse
from collections import deque
from collections.abc import Mapping, Sequence
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Protocol

from scripts.ci_emulator import process_group_exists, terminate_process_group
from scripts.experience.credential_text import contains_credential_literal, withhold_lines

from .output import require_new_path, write_json_new


SCHEMA_VERSION = 1
MAX_BUILDS = 9  # The search is deliberately bounded to fewer than ten builds.
DEFAULT_MAX_BUILDS = 9
DEFAULT_REPETITIONS = 2
MAX_REPETITIONS = 5
MAX_TIMEOUT_SECONDS = 600
MAX_OUTPUT_TAIL = 2_000
MAX_CAPTURE_BYTES = MAX_OUTPUT_TAIL * 4

_FORBIDDEN_EXECUTABLES = {"sh", "bash", "zsh", "fish", "dash", "ksh", "cmd", "powershell", "pwsh"}
_SAFE_REVISION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_SAFE_ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_SECRET_ENV_WORDS = ("pass", "secret", "token", "key", "credential", "cookie", "auth")
_REQUEST_KEYS = frozenset({
    "schema", "run_id", "reviewed", "review", "repo", "root", "revisions", "range",
    "good", "bad", "good_index", "bad_index", "known_good", "known_bad", "predicate",
    "build", "check", "build_command", "check_command", "repetitions", "max_builds",
    "commands", "fixture", "fixture_digest", "provenance", "artifacts", "complete_range", "allow_live",
})


class RegressionWorkflowError(ValueError):
    """The request is malformed, unsafe, or cannot establish a search bracket."""


class RegressionAdapter(Protocol):
    """Adapter contract used by :func:`run`.

    Offline test doubles may set ``offline_only = True``.  A live adapter must
    set it to ``False`` so callers cannot accidentally run it without the
    explicit CLI approval flag.
    """

    offline_only: bool

    def prepare_revision(self, revision: str) -> Any: ...

    def build(self, handle: Any, command: dict[str, Any], revision: str) -> Mapping[str, Any] | bool | str: ...

    def check(self, handle: Any, command: dict[str, Any], revision: str, attempt: int) -> Mapping[str, Any] | bool | str: ...

    def cleanup(self, handle: Any) -> bool: ...


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _sha(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _safe_text(value: Any, name: str, *, max_length: int = 256) -> str:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise RegressionWorkflowError(f"{name} must be a string or integer")
    text = str(value)
    if not text or len(text) > max_length or "\0" in text or any(ord(char) < 32 for char in text):
        raise RegressionWorkflowError(f"{name} must be a bounded text value")
    if contains_credential_literal(text):
        raise RegressionWorkflowError(f"credential-like value rejected in {name}")
    return text


def _reject_secrets(value: Any, name: str) -> None:
    if contains_credential_literal(value):
        raise RegressionWorkflowError(f"credential-like value rejected in {name}")
    if isinstance(value, Mapping):
        for key in value:
            key_text = str(key).casefold()
            if any(word in key_text for word in _SECRET_ENV_WORDS):
                raise RegressionWorkflowError(f"secret-like key rejected in {name}")


def _regular_file(path: Path, label: str) -> Path:
    if path.is_symlink() or not path.is_file():
        raise RegressionWorkflowError(f"{label} must be a regular file: {path}")
    return path


def _command(raw: Any, name: str, *, required: bool = True) -> dict[str, Any] | None:
    if raw is None:
        if required:
            raise RegressionWorkflowError(f"{name} is required")
        return None
    if isinstance(raw, Mapping):
        unknown = set(raw) - {"argv", "timeout_seconds", "env"}
        if unknown:
            raise RegressionWorkflowError(f"{name} contains unknown keys: {', '.join(sorted(map(str, unknown)))}")
        argv = raw.get("argv")
        timeout = raw.get("timeout_seconds", 300)
        env_raw = raw.get("env", {})
    else:
        argv, timeout, env_raw = raw, 300, {}
    if (not isinstance(argv, list) or not argv or
            not all(isinstance(item, str) and item and "\0" not in item for item in argv)):
        raise RegressionWorkflowError(f"{name}.argv must be a non-empty list of strings")
    if Path(argv[0]).name.casefold() in _FORBIDDEN_EXECUTABLES:
        raise RegressionWorkflowError(f"{name}.argv must not invoke a shell")
    if type(timeout) is not int or not 1 <= timeout <= MAX_TIMEOUT_SECONDS:
        raise RegressionWorkflowError(f"{name}.timeout_seconds must be an integer from 1 to {MAX_TIMEOUT_SECONDS}")
    if not isinstance(env_raw, Mapping):
        raise RegressionWorkflowError(f"{name}.env must be an object")
    env: dict[str, str] = {}
    for key, item in env_raw.items():
        if not isinstance(key, str) or not _SAFE_ENV_KEY.fullmatch(key) or any(word in key.casefold() for word in _SECRET_ENV_WORDS):
            raise RegressionWorkflowError(f"{name}.env contains an unsafe key")
        if not isinstance(item, str) or "\0" in item or len(item) > 4096:
            raise RegressionWorkflowError(f"{name}.env values must be bounded strings")
        if contains_credential_literal(item):
            raise RegressionWorkflowError(f"credential-like value rejected in {name}.env")
        env[key] = item
    _reject_secrets({"argv": argv}, name)
    return {"argv": list(argv), "timeout_seconds": timeout, "env": env}


def _revision(value: Any, name: str) -> str:
    text = _safe_text(value, name, max_length=128)
    if not _SAFE_REVISION.fullmatch(text) or ".." in text or "@{" in text or text.startswith("-"):
        raise RegressionWorkflowError(f"{name} is not a safe revision identifier")
    return text


def _revision_list(request: Mapping[str, Any]) -> tuple[list[str], list[str | int]]:
    raw = request.get("revisions")
    range_raw = request.get("range")
    if raw is None and isinstance(range_raw, Sequence) and not isinstance(range_raw, (str, bytes, bytearray)):
        raw = range_raw
    elif raw is None and isinstance(range_raw, Mapping):
        raw = range_raw.get("revisions")
    if not isinstance(raw, list) or len(raw) < 2:
        raise RegressionWorkflowError("revisions must contain at least two ordered IDs")
    originals: list[str | int] = []
    parsed = []
    for index, item in enumerate(raw):
        parsed.append(_revision(item, f"revisions[{index}]"))
        originals.append(item)
    if len(set(parsed)) != len(parsed):
        raise RegressionWorkflowError("revisions must be unique")
    return parsed, originals


def _endpoint_index(value: Any, revisions: list[str], name: str, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise RegressionWorkflowError(f"{name} must identify a revision")
    text = _safe_text(value, name)
    if text in revisions:
        return revisions.index(text)
    try:
        index = int(text)
    except ValueError as exc:
        raise RegressionWorkflowError(f"{name} is not in revisions") from exc
    if not 0 <= index < len(revisions):
        raise RegressionWorkflowError(f"{name} index is outside revisions")
    return index


def _range_complete(revisions: list[str], request: Mapping[str, Any]) -> bool:
    explicit = request.get("complete_range")
    if explicit is not None:
        if type(explicit) is not bool:
            raise RegressionWorkflowError("complete_range must be boolean")
        return explicit
    numeric = []
    for item in revisions:
        if not re.fullmatch(r"[+-]?\d+", item):
            return True
        numeric.append(int(item))
    return all(right == left + 1 for left, right in zip(numeric, numeric[1:]))


def _fixture(request: Mapping[str, Any]) -> dict[str, str] | None:
    raw = request.get("fixture")
    digest = request.get("fixture_digest")
    path: str | None = None
    if isinstance(raw, str):
        path = _safe_text(raw, "fixture")
    elif isinstance(raw, Mapping):
        unknown = set(raw) - {"path", "sha256"}
        if unknown:
            raise RegressionWorkflowError("fixture contains unknown keys")
        if raw.get("path") is not None:
            path = _safe_text(raw["path"], "fixture.path")
        if digest is None:
            digest = raw.get("sha256")
    elif raw is not None:
        raise RegressionWorkflowError("fixture must be a path or object")
    if digest is not None:
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise RegressionWorkflowError("fixture_digest must be a SHA-256 hex digest")
        digest = digest.lower()
    return {"path": path, "sha256": digest} if path is not None or digest is not None else None


def _provenance(request: Mapping[str, Any]) -> dict[str, Any]:
    raw = request.get("provenance", {})
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise RegressionWorkflowError("provenance must be an object")
    allowed = {"fixture_digest", "capability", "assertion", "seed"}
    extra = set(raw) - allowed
    if extra:
        raise RegressionWorkflowError(f"provenance contains unknown keys: {', '.join(sorted(map(str, extra)))}")
    result = {str(key): raw[key] for key in raw}
    fixture = request.get("fixture")
    if isinstance(fixture, Mapping) and fixture.get("sha256") is not None:
        result.setdefault("fixture_digest", fixture["sha256"])
    if request.get("fixture_digest") is not None:
        result.setdefault("fixture_digest", request["fixture_digest"])
    for key, value in result.items():
        if isinstance(value, (dict, list, tuple)):
            _reject_secrets(value, f"provenance.{key}")
        elif value is not None:
            result[key] = _safe_text(value, f"provenance.{key}", max_length=512)
            if key == "fixture_digest" and not _SHA256.fullmatch(result[key]):
                raise RegressionWorkflowError("provenance.fixture_digest must be SHA-256")
            if key == "fixture_digest":
                result[key] = result[key].lower()
    return result


def _artifact_provenance(request: Mapping[str, Any], revisions: list[str]) -> dict[str, dict[str, Any]]:
    raw = request.get("artifacts")
    if raw is None:
        return {}
    if not isinstance(raw, list) or not raw:
        raise RegressionWorkflowError("artifacts must be a non-empty list")
    allowed = {"revision", "source_revision", "id", "build_id", "fixture_digest", "capability", "assertion", "seed"}
    result: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise RegressionWorkflowError(f"artifacts[{index}] must be an object")
        extra = set(item) - allowed
        if extra:
            raise RegressionWorkflowError(f"artifacts[{index}] contains unknown keys")
        revision = item.get("revision", item.get("source_revision"))
        if revision is None:
            raise RegressionWorkflowError(f"artifacts[{index}] must identify a revision")
        revision = _revision(revision, f"artifacts[{index}].revision")
        if revision not in revisions:
            raise RegressionWorkflowError(f"artifacts[{index}] revision is not in revisions")
        if revision in result:
            raise RegressionWorkflowError("artifacts must contain one entry per revision")
        row: dict[str, Any] = {}
        for key in ("id", "build_id", "fixture_digest", "capability", "assertion", "seed"):
            if item.get(key) is None:
                continue
            value = item[key]
            if key == "fixture_digest":
                if not isinstance(value, str) or not _SHA256.fullmatch(value):
                    raise RegressionWorkflowError(f"artifacts[{index}].fixture_digest must be SHA-256")
                row[key] = value.lower()
            else:
                row[key] = _safe_text(value, f"artifacts[{index}].{key}", max_length=512)
        result[revision] = row
    if set(result) != set(revisions):
        raise RegressionWorkflowError("artifacts must cover every revision")
    for key in ("fixture_digest", "capability", "assertion", "seed"):
        values = {str(row[key]) for row in result.values() if row.get(key) is not None}
        if len(values) > 1:
            raise RegressionWorkflowError(f"artifacts have inconsistent {key} provenance")
    return result


def _validate_request(request: Any) -> dict[str, Any]:
    if not isinstance(request, Mapping):
        raise RegressionWorkflowError("request must be an object")
    _reject_secrets(request, "request")
    unknown = set(request) - _REQUEST_KEYS
    if unknown:
        raise RegressionWorkflowError(f"request contains unknown keys: {', '.join(sorted(map(str, unknown)))}")
    schema = request.get("schema", SCHEMA_VERSION)
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise RegressionWorkflowError("request schema must be integer 1")
    revisions, revision_values = _revision_list(request)
    range_raw = request.get("range")
    range_map = range_raw if isinstance(range_raw, Mapping) else {}
    good_value = request.get("good", request.get("known_good", range_map.get("good")))
    bad_value = request.get("bad", request.get("known_bad", range_map.get("bad")))
    good_index_value = request.get("good_index", range_map.get("good_index"))
    bad_index_value = request.get("bad_index", range_map.get("bad_index"))
    good_index = _endpoint_index(good_index_value if good_index_value is not None else good_value,
                                 revisions, "good", 0)
    bad_index = _endpoint_index(bad_index_value if bad_index_value is not None else bad_value,
                                revisions, "bad", len(revisions) - 1)
    if good_index >= bad_index:
        raise RegressionWorkflowError("good endpoint must precede bad endpoint")
    repetitions = request.get("repetitions", DEFAULT_REPETITIONS)
    if type(repetitions) is not int or not 1 <= repetitions <= MAX_REPETITIONS:
        raise RegressionWorkflowError(f"repetitions must be an integer from 1 to {MAX_REPETITIONS}")
    max_builds = request.get("max_builds", DEFAULT_MAX_BUILDS)
    if type(max_builds) is not int or not 2 <= max_builds <= MAX_BUILDS:
        raise RegressionWorkflowError(f"max_builds must be an integer from 2 to {MAX_BUILDS}")
    reviewed = request.get("reviewed")
    if reviewed is None and isinstance(request.get("review"), Mapping):
        reviewed = request["review"].get("approved")
    if reviewed is None:
        reviewed = False
    if type(reviewed) is not bool:
        raise RegressionWorkflowError("reviewed must be boolean")
    commands = request.get("commands", {})
    if commands is None:
        commands = {}
    if not isinstance(commands, Mapping) or set(commands) - {"build", "check"}:
        raise RegressionWorkflowError("commands must contain only build and check")
    build_raw = request.get("build", request.get("build_command", commands.get("build")))
    check_raw = request.get("check", request.get("check_command", commands.get("check")))
    build = _command(build_raw, "build", required=False)
    check = _command(check_raw, "check", required=False)
    if build is None and check is None:
        # In-memory adapters can provide the result without commands.  A live
        # LocalGitAdapter rejects this before any checkout is created.
        pass
    fixture = _fixture(request)
    provenance = _provenance(request)
    artifacts = _artifact_provenance(request, revisions)
    run_id = _safe_text(request.get("run_id", "regression"), "run_id")
    repo = request.get("repo", request.get("root"))
    if repo is not None:
        if not isinstance(repo, str) or not repo or "\0" in repo:
            raise RegressionWorkflowError("repo must be a non-empty path")
        if contains_credential_literal(repo):
            raise RegressionWorkflowError("credential-like value rejected in repo")
    predicate = request.get("predicate", "check")
    predicate = _safe_text(predicate, "predicate", max_length=512)
    return {
        "schema": SCHEMA_VERSION,
        "run_id": run_id,
        "reviewed": reviewed,
        "repo": repo,
        "revisions": revisions,
        "revision_values": revision_values,
        "good_index": good_index,
        "bad_index": bad_index,
        "repetitions": repetitions,
        "max_builds": max_builds,
        "build": build,
        "check": check,
        "fixture": fixture,
        "provenance": provenance,
        "artifacts": artifacts,
        "predicate": predicate,
        "complete_range": _range_complete(revisions, request),
        "request_sha256": _sha(dict(request)),
    }


class _BoundedCapture:
    def __init__(self, stream: Any) -> None:
        self.stream = stream
        self.chunks: deque[bytes] = deque()
        self.size = 0
        self.thread = threading.Thread(target=self._read, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def _read(self) -> None:
        try:
            while True:
                chunk = self.stream.read(65536)
                if not chunk:
                    return
                self.chunks.append(chunk)
                self.size += len(chunk)
                while self.size > MAX_CAPTURE_BYTES and self.chunks:
                    removed = self.chunks.popleft()
                    self.size -= len(removed)
        except (OSError, ValueError):
            return

    def text(self) -> str:
        return b"".join(self.chunks).decode("utf-8", "replace")


def _execute(argv: list[str], *, cwd: Path, timeout: int, env: Mapping[str, str]) -> dict[str, Any]:
    """Run one reviewed argv and stop only its process group on every exit path."""
    started = time.monotonic()
    process: subprocess.Popen[bytes] | None = None
    capture: _BoundedCapture | None = None
    timed_out = False
    returncode: int | None = None
    cleanup_verified = False
    output = ""
    try:
        process = subprocess.Popen(argv, cwd=str(cwd), env=dict(env), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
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
            if process_group_exists(process.pid):
                terminate_process_group(process, grace_seconds=1.0)
        capture.thread.join(2.0)
        output = capture.text() if not capture.thread.is_alive() else ""
        cleanup_verified = not process_group_exists(process.pid)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"status": "inconclusive", "reason": type(exc).__name__, "returncode": returncode,
                "output_tail": "", "duration_ms": round((time.monotonic() - started) * 1000),
                "process_group_stopped": cleanup_verified}
    finally:
        if process is not None:
            if process.poll() is None or process_group_exists(process.pid):
                terminate_process_group(process, grace_seconds=1.0)
            if process.stdout is not None:
                try:
                    process.stdout.close()
                except OSError:
                    pass
    output = withhold_lines(output)[-MAX_OUTPUT_TAIL:]
    if not cleanup_verified:
        status, reason = "inconclusive", "process_group_survived"
    elif timed_out:
        status, reason = "inconclusive", "timed_out"
    elif returncode == 0:
        status, reason = "passed", None
    else:
        status, reason = "failed", "command_failed"
    return {"status": status, "reason": reason, "returncode": returncode,
            "output_tail": output, "duration_ms": round((time.monotonic() - started) * 1000),
            "process_group_stopped": cleanup_verified}


def _command_metadata(command: dict[str, Any] | None) -> dict[str, Any] | None:
    if command is None:
        return None
    argv = command["argv"]
    return {"executable": Path(argv[0]).name, "argument_count": len(argv), "argv_sha256": _sha(argv)}


def _safe_command_result(raw: Any) -> dict[str, Any]:
    if isinstance(raw, bool):
        return {"status": "passed" if raw else "failed"}
    if isinstance(raw, str):
        return {"status": raw}
    if not isinstance(raw, Mapping):
        return {"status": "inconclusive", "reason": "invalid_adapter_result"}
    allowed = {"status", "reason", "returncode", "output_tail", "source_revision", "fixture_digest",
               "fixture_digest_before", "fixture_digest_after", "fixture_changed",
               "capability", "assertion", "seed", "artifact_id", "artifact_sha256", "duration_ms",
               "process_group_stopped"}
    result: dict[str, Any] = {}
    for key in allowed:
        if key in raw:
            value = raw[key]
            if key == "output_tail":
                value = withhold_lines(str(value))[-MAX_OUTPUT_TAIL:]
            elif key == "status" and isinstance(value, bool):
                value = "passed" if value else "failed"
            elif key in {"status", "reason", "source_revision", "fixture_digest", "fixture_digest_before",
                         "fixture_digest_after", "capability", "assertion", "seed", "artifact_id", "artifact_sha256"}:
                if value is not None:
                    value = _safe_text(value, f"adapter.{key}", max_length=512)
            result[key] = value
    if "status" not in result:
        code = result.get("returncode")
        result["status"] = "passed" if code == 0 else "failed" if type(code) is int else "inconclusive"
    return result


def _status(result: Mapping[str, Any]) -> str:
    value = result.get("status")
    if isinstance(value, bool):
        return "passed" if value else "failed"
    if isinstance(value, str):
        value = value.casefold()
        if value in {"pass", "passed", "success", "ok", "good"}:
            return "passed"
        if value in {"fail", "failed", "failure", "bad", "regressed", "regression"}:
            return "failed"
        if value in {"timeout", "timed_out", "flaky", "inconclusive", "blocked", "unknown"}:
            return "inconclusive"
    code = result.get("returncode")
    if type(code) is int:
        return "passed" if code == 0 else "failed"
    return "inconclusive"


def _render_argv(command: dict[str, Any], *, revision: str, checkout: Path, fixture: dict[str, str] | None) -> list[str]:
    fixture_path = (fixture or {}).get("path", "")
    return [item.replace("{revision}", revision).replace("{repo}", str(checkout)).replace("{fixture}", fixture_path)
            for item in command["argv"]]


class _LocalHandle:
    def __init__(self, path: Path, revision: str, fixture_digest: str | None) -> None:
        self.path = path
        self.revision = revision
        self.fixture_digest = fixture_digest


class LocalGitAdapter:
    """Run reviewed commands in fresh local clones of a trusted repository."""

    offline_only = False

    def __init__(self, request: Mapping[str, Any] | dict[str, Any]) -> None:
        self.request = _validate_request(request) if "request_sha256" not in request else dict(request)
        repo_raw = self.request.get("repo")
        if not isinstance(repo_raw, str) or not repo_raw:
            raise RegressionWorkflowError("repo is required for local execution")
        repo = Path(repo_raw).expanduser()
        if repo.is_symlink() or not repo.exists() or not repo.is_dir():
            raise RegressionWorkflowError("repo must be a trusted local directory")
        self.repo = repo.resolve()
        self._tmp_root = _temp_root()
        self._handles: set[Path] = set()
        self.resolved_revisions: dict[str, str] = {}
        if self.request.get("build") is None or self.request.get("check") is None:
            raise RegressionWorkflowError("local execution requires reviewed build and check commands")

    def _git_env(self) -> dict[str, str]:
        path = os.environ.get("PATH", "")
        return {"PATH": path, "LANG": os.environ.get("LANG", "C"), "LC_ALL": os.environ.get("LC_ALL", "C"),
                "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "TMPDIR": str(self._tmp_root)}

    def _git(self, args: list[str], *, cwd: Path | None = None, timeout: int = 60) -> dict[str, Any]:
        location = cwd or self.repo
        return _execute(["git", "-C", str(location), *args], cwd=location, timeout=timeout, env=self._git_env())

    def validate_revisions(self, revisions: list[str]) -> None:
        for revision in revisions:
            result = self._git(["rev-parse", "--verify", f"{revision}^{{commit}}"])
            if _status(result) != "passed":
                raise RegressionWorkflowError("revision is not a verified local commit")
            output = result.get("output_tail", "").strip().splitlines()
            if not output or not _SHA256.fullmatch(output[-1]) and not re.fullmatch(r"[0-9a-fA-F]{40}", output[-1]):
                raise RegressionWorkflowError("git did not return a commit ID")
            self.resolved_revisions[revision] = output[-1].lower()
        self.contiguous = True
        for left, right in zip(revisions, revisions[1:]):
            parent, child = self.resolved_revisions[left], self.resolved_revisions[right]
            result = self._git(["merge-base", "--is-ancestor", parent, child])
            if parent == child or _status(result) != "passed":
                raise RegressionWorkflowError("revisions are not a strict ordered ancestry")
            first = self._git(["rev-parse", "--verify", f"{child}^1"])
            if _status(first) != "passed" or first.get("output_tail", "").strip() != parent:
                self.contiguous = False

    def _fixture_digest(self, checkout: Path) -> str | None:
        fixture = self.request.get("fixture")
        path = fixture.get("path") if isinstance(fixture, Mapping) else None
        if not path:
            # A declared digest without a path is provenance supplied by the
            # caller, not a measurement this adapter can independently verify.
            return None
        raw_candidate = checkout / path
        candidate = raw_candidate.resolve()
        if (raw_candidate.is_symlink() or not candidate.is_relative_to(checkout.resolve())
                or candidate.is_symlink() or not candidate.is_file()):
            return None
        digest = hashlib.sha256()
        with candidate.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def prepare_revision(self, revision: str) -> _LocalHandle:
        path = Path(tempfile.mkdtemp(prefix="ash-regression-", dir=str(self._tmp_root)))
        self._handles.add(path)
        # Clone into a private directory.  No checkout, reset, or write occurs
        # in the caller's repository.
        clone = _execute(["git", "clone", "--no-checkout", "--no-local", "--no-hardlinks", "--quiet", str(self.repo), str(path)],
                         cwd=self._tmp_root, timeout=120, env=self._git_env())
        if _status(clone) != "passed":
            self.cleanup(path)
            raise RegressionWorkflowError("local clone failed")
        checkout = _execute(["git", "-C", str(path), "checkout", "--detach", "--quiet", self.resolved_revisions[revision]],
                            cwd=path, timeout=60, env=self._git_env())
        if _status(checkout) != "passed":
            self.cleanup(path)
            raise RegressionWorkflowError("revision checkout failed")
        try:
            return _LocalHandle(path, revision, self._fixture_digest(path))
        except Exception:
            self.cleanup(path)
            raise

    def _command_env(self, handle: _LocalHandle, command: dict[str, Any]) -> dict[str, str]:
        home = handle.path / ".home"
        home.mkdir(mode=0o700, exist_ok=True)
        env = self._git_env()
        env.update({"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")})
        env.update(command.get("env", {}))
        # These controls are part of the isolation contract and cannot be
        # overridden by a reviewed command's optional environment.
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["TMPDIR"] = str(self._tmp_root)
        return env

    def build(self, handle: _LocalHandle, command: dict[str, Any], revision: str) -> dict[str, Any]:
        before = self._fixture_digest(handle.path)
        if before != handle.fixture_digest:
            return {"status": "inconclusive", "reason": "fixture_changed", "source_revision": revision,
                    "fixture_digest": before, "fixture_digest_before": before,
                    "fixture_digest_after": before, "fixture_changed": True}
        result = _execute(_render_argv(command, revision=revision, checkout=handle.path, fixture=self.request.get("fixture")),
                          cwd=handle.path, timeout=command["timeout_seconds"], env=self._command_env(handle, command))
        after = self._fixture_digest(handle.path)
        result.update(source_revision=revision, fixture_digest=after,
                      fixture_digest_before=before, fixture_digest_after=after)
        if after != before:
            result.update(status="inconclusive", reason="fixture_changed", fixture_changed=True)
        return result

    def check(self, handle: _LocalHandle, command: dict[str, Any], revision: str, attempt: int) -> dict[str, Any]:
        before = self._fixture_digest(handle.path)
        if before != handle.fixture_digest:
            return {"status": "inconclusive", "reason": "fixture_changed", "source_revision": revision,
                    "fixture_digest": before, "fixture_digest_before": before,
                    "fixture_digest_after": before, "fixture_changed": True}
        result = _execute(_render_argv(command, revision=revision, checkout=handle.path, fixture=self.request.get("fixture")),
                          cwd=handle.path, timeout=command["timeout_seconds"], env=self._command_env(handle, command))
        after = self._fixture_digest(handle.path)
        result.update(source_revision=revision, fixture_digest=after,
                      fixture_digest_before=before, fixture_digest_after=after)
        if after != before:
            result.update(status="inconclusive", reason="fixture_changed", fixture_changed=True)
        return result

    def cleanup(self, handle: Any) -> bool:
        path = handle.path if isinstance(handle, _LocalHandle) else Path(handle)
        return self._remove(path)

    def _remove(self, path: Path) -> bool:
        try:
            root = self._tmp_root.resolve()
            target = path.resolve()
            if target == root or not target.is_relative_to(root) or path.is_symlink():
                return False
            if target not in self._handles and not target.name.startswith("ash-regression-"):
                return False
            shutil.rmtree(target)
            self._handles.discard(target)
            return not target.exists()
        except OSError:
            return False


class RecordingRegressionAdapter:
    """Small offline adapter for deterministic unit tests and fixture examples."""

    offline_only = True

    def __init__(self, outcomes: Mapping[Any, Any], *, build_failures: Sequence[Any] = (), fixture_digest: str | None = None) -> None:
        self.outcomes = {str(key): value for key, value in outcomes.items()}
        self.build_failures = {str(item) for item in build_failures}
        self.fixture_digest = fixture_digest
        self.calls: list[tuple[Any, ...]] = []

    def prepare_revision(self, revision: str) -> dict[str, str]:
        self.calls.append(("prepare_revision", revision))
        return {"revision": revision}

    def build(self, handle: Mapping[str, Any], command: dict[str, Any] | None, revision: str) -> dict[str, Any]:
        self.calls.append(("build", revision))
        if revision in self.build_failures:
            return {"status": "failed", "reason": "fixture_build_failed", "source_revision": revision}
        return {"status": "passed", "source_revision": revision, "fixture_digest": self.fixture_digest}

    def check(self, handle: Mapping[str, Any], command: dict[str, Any] | None, revision: str, attempt: int) -> Any:
        self.calls.append(("check", revision, attempt))
        raw = self.outcomes.get(revision, "inconclusive")
        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, bytearray)):
            value = raw[min(attempt - 1, len(raw) - 1)] if raw else "inconclusive"
        else:
            value = raw
        if isinstance(value, Mapping):
            return {**value, "source_revision": revision, "fixture_digest": self.fixture_digest}
        return {"status": value, "source_revision": revision, "fixture_digest": self.fixture_digest}

    def cleanup(self, handle: Mapping[str, Any]) -> bool:
        self.calls.append(("cleanup", handle.get("revision")))
        return True


def _temp_root() -> Path:
    preferred = Path(os.environ.get("TMPDIR", tempfile.gettempdir())).expanduser()
    try:
        preferred.mkdir(mode=0o700, parents=True, exist_ok=True)
        if preferred.is_symlink() or not preferred.is_dir():
            raise OSError("temporary root is not a directory")
        return preferred
    except OSError:
        fallback = Path(tempfile.gettempdir())
        fallback.mkdir(mode=0o700, parents=True, exist_ok=True)
        return fallback


def _adapter_method(adapter: Any, *names: str):
    for name in names:
        method = getattr(adapter, name, None)
        if callable(method):
            return method
    raise RegressionWorkflowError(f"adapter is missing {names[0]}")


def _provenance_mismatch(values: Sequence[Mapping[str, Any]], revision: str, expected: Mapping[str, Any],
                         observed_fixture: str | None, *, require_fixture_digest: bool = False) -> str | None:
    for key in ("fixture_digest", "capability", "assertion", "seed"):
        observed = {str(result[key]) for result in values if result.get(key) is not None}
        if len(observed) > 1:
            return f"{key}_mismatch"
    for result in values:
        source = result.get("source_revision")
        if source is not None and str(source) != revision:
            return "source_revision_mismatch"
        for key, wanted in expected.items():
            if wanted is not None:
                if result.get(key) is None:
                    return f"{key}_missing"
                if str(result.get(key)) != str(wanted):
                    return f"{key}_mismatch"
        digest = result.get("fixture_digest")
        if require_fixture_digest and digest is None:
            return "fixture_digest_missing"
        if require_fixture_digest and (not isinstance(digest, str) or not _SHA256.fullmatch(digest)):
            return "fixture_digest_invalid"
        if observed_fixture is not None:
            if digest is None:
                return "fixture_digest_missing"
            if str(digest) != observed_fixture:
                return "fixture_digest_mismatch"
    return None


def _evaluate_revision(adapter: Any, config: dict[str, Any], revision: str, index: int, observed_fixture: str | None) -> tuple[dict[str, Any], str | None]:
    prepare = _adapter_method(adapter, "prepare_revision", "prepare")
    build = _adapter_method(adapter, "build")
    check = _adapter_method(adapter, "check", "verify")
    cleanup = _adapter_method(adapter, "cleanup", "release")
    handle: Any = None
    evidence: dict[str, Any] = {"revision": revision, "index": index, "state": "inconclusive", "checks": []}
    cleanup_ok = True
    try:
        handle = prepare(revision)
        build_result = _safe_command_result(build(handle, config.get("build"), revision))
        evidence["build"] = build_result
        artifact_row = config.get("artifacts", {}).get(revision, {})
        evidence["build_id"] = artifact_row.get("build_id", artifact_row.get("id", build_result.get("artifact_id", revision)))
        build_state = _status(build_result)
        if build_state != "passed":
            evidence["reason"] = "build_failed" if build_state == "failed" else build_result.get("reason", "build_inconclusive")
            return evidence, observed_fixture
        checks: list[dict[str, Any]] = []
        for attempt in range(1, config["repetitions"] + 1):
            checks.append(_safe_command_result(check(handle, config.get("check"), revision, attempt)))
        evidence["checks"] = checks
        check_states = [_status(item) for item in checks]
        if any(item.get("fixture_changed") is True for item in checks):
            evidence["reason"] = "fixture_changed"
            return evidence, observed_fixture
        expected_provenance = {**config.get("provenance", {})}
        for key in ("fixture_digest", "capability", "assertion", "seed"):
            if artifact_row.get(key) is not None:
                expected_provenance.setdefault(key, artifact_row[key])
        expected_artifact_id = artifact_row.get("id", artifact_row.get("build_id"))
        if expected_artifact_id is not None and build_result.get("artifact_id") is not None \
                and str(build_result["artifact_id"]) != str(expected_artifact_id):
            evidence["reason"] = "artifact_id_mismatch"
            return evidence, observed_fixture
        fixture_values = [str(item["fixture_digest"]) for item in [build_result, *checks]
                          if item.get("fixture_digest") is not None]
        if observed_fixture is None and fixture_values:
            observed_fixture = fixture_values[0]
        fixture = config.get("fixture")
        require_fixture_digest = isinstance(fixture, Mapping) and bool(fixture.get("path"))
        mismatch = _provenance_mismatch(
            [build_result, *checks], revision, expected_provenance, observed_fixture,
            require_fixture_digest=require_fixture_digest,
        )
        if mismatch:
            evidence["reason"] = mismatch
            return evidence, observed_fixture
        if any(state == "inconclusive" for state in check_states):
            evidence["reason"] = "inconclusive_check"
        elif all(state == "passed" for state in check_states):
            evidence["state"] = "good"
        elif all(state == "failed" for state in check_states):
            evidence["state"] = "bad"
        else:
            evidence["reason"] = "flaky_check"
    except (RegressionWorkflowError, OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError,
            RuntimeError, AttributeError) as exc:
        evidence["reason"] = "adapter_error"
        evidence["error_type"] = type(exc).__name__
    finally:
        if handle is not None:
            try:
                cleanup_ok = cleanup(handle) is True
            except (OSError, ValueError, TypeError, RuntimeError):
                cleanup_ok = False
            evidence["cleanup"] = "ok" if cleanup_ok else "failed"
            if not cleanup_ok:
                evidence["state"] = "inconclusive"
                evidence["reason"] = "cleanup_failed"
    return evidence, observed_fixture


def _observed_non_monotonic(evidence: Mapping[int, Mapping[str, Any]]) -> bool:
    rows = sorted((index, row.get("state")) for index, row in evidence.items())
    return any(left == "bad" and right == "good" for (_, left), (_, right) in zip(rows, rows[1:]))


def _blocked(config: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        "schema": SCHEMA_VERSION, "operation": "regression", "status": "blocked", "outcome": "blocked",
        "reason": reason, "first_bad": None, "last_good": None, "evidence": [],
        "live_execution": "not_performed", "request_sha256": config["request_sha256"],
    }


def _display_revision(config: Mapping[str, Any], index: int) -> str | int:
    values = config.get("revision_values")
    if isinstance(values, list) and 0 <= index < len(values):
        return values[index]
    return config["revisions"][index]


def _plan(config: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        "schema": SCHEMA_VERSION, "operation": "regression", "status": "blocked", "outcome": "planned",
        "reason": reason, "first_bad": None, "last_good": None, "live_execution": "not_performed",
        "request_sha256": config["request_sha256"], "plan": {
            "revisions": config["revision_values"], "good": _display_revision(config, config["good_index"]),
            "bad": _display_revision(config, config["bad_index"]), "max_builds": config["max_builds"],
            "repetitions": config["repetitions"], "isolation": "fresh local clone per revision",
            "build": _command_metadata(config.get("build")), "check": _command_metadata(config.get("check")),
        },
    }


def run(request: Mapping[str, Any], adapter: Any | None = None, *, execute: bool = False) -> dict[str, Any]:
    """Search an ordered revision bracket using an injected adapter.

    A supplied adapter is considered explicit for the pure/test path.  A live
    adapter (``offline_only = False``) additionally requires ``execute=True``.
    The CLI only constructs ``LocalGitAdapter`` for that explicit path.
    """
    config = _validate_request(request)
    if config["reviewed"] is not True:
        return _blocked(config, "review_required")
    if adapter is None:
        return _plan(config, "execution_approval_required" if not execute else "repository_required")
    if getattr(adapter, "offline_only", True) is not True and not execute:
        return _blocked(config, "execution_approval_required")
    try:
        validate = getattr(adapter, "validate_revisions", None)
        if callable(validate):
            validate(config["revisions"])
            if isinstance(adapter, LocalGitAdapter):
                config["complete_range"] = config["complete_range"] and adapter.contiguous
                config["revision_values"] = [adapter.resolved_revisions[rev] for rev in config["revisions"]]
    except RegressionWorkflowError as exc:
        return {**_blocked(config, "invalid_provenance"), "detail": str(exc)}

    tested: dict[int, dict[str, Any]] = {}
    builds_used = 0
    checks_run = 0
    observed_fixture: str | None = config.get("provenance", {}).get("fixture_digest")

    def evaluate(index: int) -> dict[str, Any]:
        nonlocal builds_used, checks_run, observed_fixture
        if index in tested:
            return tested[index]
        if builds_used >= config["max_builds"]:
            row = {"revision": _display_revision(config, index), "index": index, "state": "inconclusive",
                   "reason": "build_budget_exhausted", "checks": []}
            tested[index] = row
            return row
        revision = config["revisions"][index]
        builds_used += 1
        row, observed_fixture = _evaluate_revision(adapter, config, revision, index, observed_fixture)
        row["revision"] = _display_revision(config, index)
        checks_run += len(row.get("checks", []))
        tested[index] = row
        return row

    good_endpoint = evaluate(config["good_index"])
    bad_endpoint = evaluate(config["bad_index"])
    if good_endpoint.get("state") != "good" or bad_endpoint.get("state") != "bad":
        return {
            "schema": SCHEMA_VERSION, "operation": "regression", "status": "inconclusive", "outcome": "unresolved",
            "reason": "invalid_endpoint_evidence", "first_bad": None, "last_good": None,
            "evidence": [tested[index] for index in sorted(tested)], "builds_used": builds_used,
            "checks_run": checks_run, "max_builds": config["max_builds"], "live_execution": "performed" if not getattr(adapter, "offline_only", True) else "not_performed",
            "fixture_digest": observed_fixture, "request_sha256": config["request_sha256"],
        }

    low, high = config["good_index"], config["bad_index"]
    while high - low > 1:
        midpoint = (low + high) // 2
        row = evaluate(midpoint)
        state = row.get("state")
        if state == "good":
            low = midpoint
        elif state == "bad":
            high = midpoint
        else:
            # A timeout, build error, provenance mismatch, or flaky check
            # cannot choose a culprit.  Spend the remaining budget on its
            # immediate neighbors, then only narrow using confirmed outcomes.
            for neighbor in (midpoint - 1, midpoint + 1):
                if low < neighbor < high and neighbor not in tested and builds_used < config["max_builds"]:
                    evaluate(neighbor)
            confirmed_good = [idx for idx, item in tested.items() if item.get("state") == "good"]
            confirmed_bad = [idx for idx, item in tested.items() if item.get("state") == "bad"]
            pairs = [(left, right) for left in confirmed_good for right in confirmed_bad if left < right]
            if not pairs:
                break
            next_low, next_high = max(pairs, key=lambda pair: (pair[0], -pair[1]))
            if (next_low, next_high) == (low, high):
                break
            low, high = next_low, next_high
            if high - low <= 1:
                break
            if builds_used >= config["max_builds"]:
                break
    non_monotonic = _observed_non_monotonic(tested)
    exact = high - low == 1 and config["complete_range"] and not non_monotonic
    first_bad = _display_revision(config, high) if exact and tested.get(high, {}).get("state") == "bad" else None
    last_good = _display_revision(config, low) if tested.get(low, {}).get("state") == "good" else None
    reason = None
    if non_monotonic:
        reason = "non_monotonic_observed"
    elif not config["complete_range"]:
        reason = "revision_gap"
    elif first_bad is None:
        reason = "inconclusive_interval"
    result = {
        "schema": SCHEMA_VERSION, "operation": "regression",
        "status": "passed" if first_bad is not None else "inconclusive",
        "outcome": "first_bad_found" if first_bad is not None else "unresolved",
        "reason": reason, "last_good": last_good, "first_bad": first_bad,
        "unresolved_interval": {"last_good": _display_revision(config, low), "first_bad": _display_revision(config, high)},
        "predicate": config["predicate"], "assumption": {"monotonic": True, "observed_non_monotonic": non_monotonic},
        "evidence": [tested[index] for index in sorted(tested)],
        "build_ids": [tested[index].get("build_id") for index in sorted(tested) if tested[index].get("build_id") is not None],
        "builds_used": builds_used,
        "checks_run": checks_run, "max_builds": config["max_builds"], "repetitions": config["repetitions"],
        "fixture_digest": observed_fixture, "live_execution": "performed" if not getattr(adapter, "offline_only", True) else "not_performed",
        "isolation": "fresh local clone per revision" if not getattr(adapter, "offline_only", True) else "disposable synthetic adapter",
        "request_sha256": config["request_sha256"],
    }
    return result


def _load(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(_regular_file(path, "request").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RegressionWorkflowError(f"could not read request: {type(exc).__name__}") from exc
    if not isinstance(value, dict):
        raise RegressionWorkflowError("request must be a JSON object")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m scripts.workflows", description=__doc__, allow_abbrev=False)
    parser.add_argument("request", nargs="?", type=Path, help="reviewable regression request JSON")
    parser.add_argument("--request", "--input", dest="request_flag", type=Path,
                        help="reviewable regression request JSON")
    parser.add_argument("--execute", action="store_true", help="approve reviewed local clone/build/check execution")
    parser.add_argument("--output", type=Path, help="write a private non-overwriting JSON receipt")
    parser.add_argument("--repo", type=Path, help="trusted local repository override")
    return parser


def main(argv: list[str] | None = None) -> int:
    values = list(sys.argv[1:] if argv is None else argv)
    if values and values[0] == "regression":
        values = values[1:]
    try:
        args = _parser().parse_args(values)
        request_path = args.request or args.request_flag
        if request_path is None:
            raise RegressionWorkflowError("a request JSON path is required")
        request = _load(request_path)
        if args.repo is not None:
            request["repo"] = str(args.repo)
        if not args.execute:
            result = run(request, None, execute=False)
        else:
            config = _validate_request(request)
            adapter = LocalGitAdapter(config)
            result = run(request, adapter, execute=True)
        encoded = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        if args.output is not None:
            require_new_path(args.output)
            write_json_new(args.output, result)
        else:
            print(encoded, end="")
        if result.get("status") == "passed":
            return 0
        if result.get("status") == "inconclusive":
            return 1
        return 2
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    except (RegressionWorkflowError, OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"schema": SCHEMA_VERSION, "operation": "regression", "status": "blocked",
                          "reason": type(exc).__name__}, sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover - dispatched by the workflow CLI
    raise SystemExit(main())
