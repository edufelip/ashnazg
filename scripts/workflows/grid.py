"""Bounded scheduling across explicitly configured mobile-capable hosts.

The grid is deliberately an orchestration boundary, not a device discovery
service.  A configuration names trusted hosts and their capabilities.  A
``local`` host runs an argv directly in an isolated process; an ``ssh`` host
uses an explicit ``ssh -T host -- argv...`` stdio invocation.  No shell strings,
device discovery, or implicit credentials are accepted.

Every session has a fencing token and a durable marker.  A lease is released
only after the marker is still owned by that token and the runner has verified
that its process is gone.  If a process or connection disappears before that
verification, the lease is retained and the host is quarantined until an
operator can run the conservative recovery check.  Receipts never include
commands, environment values, or child output; output is represented by
bounded sizes and SHA-256 digests only.

The workflow dispatcher passes ``grid`` as ``argv[0]``.  ``main`` also accepts
the usual direct form without that verb for tests and standalone use.
"""

from __future__ import annotations

import argparse
import contextlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence

from scripts.ci_emulator import process_group_exists, terminate_process_group


SCHEMA_VERSION = 1
MAX_HOSTS = 32
MAX_SESSIONS = 20
MAX_REQUESTS = 256
MAX_CAPABILITIES = 32
MAX_LOCKS = 32
MAX_COMMAND_ARGS = 64
MAX_ARG_BYTES = 4096
MAX_OUTPUT_BYTES = 64 * 1024
MAX_RECORD_BYTES = 128 * 1024
MAX_BUILD_BYTES = 256 * 1024 * 1024
MAX_TIMEOUT_SECONDS = 300.0
DEFAULT_TIMEOUT_SECONDS = 60.0
LEASE_DIR = "leases"
SESSION_DIR = "sessions"
LEASE_MARKER = "lease.json"
SESSION_MARKER = "session.json"
COUNTER_MARKER = "counter.json"

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,95}\Z", re.ASCII)
_DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
_SHA256 = hashlib.sha256

PLATFORMS = frozenset({
    "linux_android",
    "apple_silicon_android",
    "mac_ios",
    "physical_android",
    "physical_ios",
})
PLATFORM_ALIASES = {
    "linux": "linux_android",
    "linux-android": "linux_android",
    "android_linux": "linux_android",
    "android": "linux_android",
    "apple_silicon": "apple_silicon_android",
    "apple-silicon-android": "apple_silicon_android",
    "apple_silicon_android": "apple_silicon_android",
    "mac": "mac_ios",
    "macos": "mac_ios",
    "mac-ios": "mac_ios",
    "ios": "mac_ios",
    "physical-android": "physical_android",
    "physical_android": "physical_android",
    "physical-ios": "physical_ios",
    "physical_ios": "physical_ios",
}
RUNNERS = frozenset({"local", "ssh"})
EVIDENCE_SCOPES = frozenset({"host_simulation", "device"})


class GridError(ValueError):
    """Invalid, unsafe, or unverifiable grid operation."""


class AdmissionError(GridError):
    """A request cannot be admitted by the configured trusted capacity."""


class RunnerDrop(GridError):
    """A runner lost control before process cleanup could be verified."""


def _identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise GridError(f"invalid {label}")
    return value


def _digest(value: Any, label: str = "digest") -> str:
    if not isinstance(value, str) or _DIGEST.fullmatch(value.lower()) is None:
        raise GridError(f"invalid {label}")
    return value.lower()


def _private_directory(path: Path, *, create: bool = True) -> Path:
    """Create/check a caller-owned mode-0700 directory without symlinks."""

    path = Path(path)
    if path.is_symlink():
        raise GridError("private path must not be a symlink")
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.is_dir() or path.is_symlink():
        raise GridError("private path must be a directory")
    info = path.stat()
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise GridError("private path must be mode 0700")
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise GridError("private path is not owned by this user")
    return path


def _safe_record(path: Path, value: Mapping[str, Any]) -> None:
    """Atomically write a bounded private JSON record."""

    path = Path(path)
    parent = _private_directory(path.parent)
    data = (json.dumps(dict(value), sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    if len(data) > MAX_RECORD_BYTES:
        raise GridError("grid record exceeds its bound")
    temporary = parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temporary.unlink()


def _read_record(path: Path) -> dict[str, Any]:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_RECORD_BYTES:
            raise GridError("invalid grid record")
        raw = path.read_bytes()
        value = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, GridError) as exc:
        if isinstance(exc, GridError):
            raise
        raise GridError("invalid grid record") from exc
    if not isinstance(value, dict):
        raise GridError("invalid grid record")
    return value


def _pid_start_time(pid: int) -> int | None:
    """Return Linux procfs start jiffies, when available."""

    if type(pid) is not int or pid <= 0:
        return None
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        close = raw.rfind(")")
        tail = raw[close + 2:].split()
        return int(tail[19]) if len(tail) > 19 else None
    except (OSError, UnicodeError, ValueError, IndexError):
        return None


def _pid_alive(pid: Any, expected_start: Any = None) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    if type(expected_start) is int:
        observed = _pid_start_time(pid)
        return observed is None or observed == expected_start
    return True


def _bounded_command(command: Sequence[str]) -> tuple[str, ...]:
    if isinstance(command, (str, bytes)) or not isinstance(command, Sequence):
        raise GridError("command must be an argv sequence")
    if not 1 <= len(command) <= MAX_COMMAND_ARGS:
        raise GridError("command has an invalid argument count")
    result: list[str] = []
    for arg in command:
        if not isinstance(arg, str) or not arg or "\x00" in arg or len(arg.encode("utf-8")) > MAX_ARG_BYTES:
            raise GridError("command contains an invalid argument")
        result.append(arg)
    return tuple(result)


def _resolve_local_command(command: Sequence[str]) -> tuple[str, ...]:
    """Resolve repository-relative local fixtures before switching cwd."""

    result = list(_bounded_command(command))
    if len(result) >= 2 and Path(result[0]).name.startswith("python"):
        script = Path(result[1])
        if script.suffix == ".py" and not script.is_absolute():
            result[1] = str((Path.cwd() / script).resolve())
    if result and ("/" in result[0] or "\\" in result[0]) and not Path(result[0]).is_absolute():
        result[0] = str((Path.cwd() / result[0]).resolve())
    return tuple(result)


def _bounded_text(value: Any, limit: int = 256) -> str:
    """Return a safe diagnostic token; never retain arbitrary command output."""

    text = str(value) if value is not None else ""
    text = re.sub(r"(?i)(token|secret|password|passwd|api[_-]?key|authorization)\s*[:=]\s*\S+",
                  r"\1=<redacted>", text)
    return "".join(ch if ch.isprintable() or ch in "\t" else "?" for ch in text)[:limit]


def _error_code(exc: BaseException, *, keep_admission_reason: bool = False) -> str:
    """Return a stable public code without exposing arbitrary exception text."""

    if keep_admission_reason and isinstance(exc, AdmissionError):
        # Admission errors originate from this module's fixed reason strings;
        # preserving them makes blocked receipts actionable without retaining
        # runner-provided exception messages.
        return _bounded_text(exc, 128)
    if isinstance(exc, RunnerDrop):
        return "runner_drop"
    if isinstance(exc, OSError):
        return "os_error"
    if isinstance(exc, TypeError):
        return "invalid_type"
    if isinstance(exc, ValueError):
        return "invalid_value"
    return "grid_error"


def _normal_platform(value: Any) -> str:
    if not isinstance(value, str):
        raise GridError("invalid host platform")
    platform = PLATFORM_ALIASES.get(value.casefold(), value.casefold())
    if platform not in PLATFORMS:
        raise GridError("invalid host platform")
    return platform


def _tuple_identifiers(value: Any, label: str, maximum: int = MAX_CAPABILITIES) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str) or not isinstance(value, Iterable):
        raise GridError(f"invalid {label}")
    result = tuple(_identifier(item, label) for item in value)
    if len(result) > maximum or len(set(result)) != len(result):
        raise GridError(f"invalid {label}")
    return result


def _validate_endpoint(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > 255 or any(ch.isspace() or ord(ch) < 32 for ch in value):
        raise GridError("invalid SSH endpoint")
    if value.startswith("-"):
        raise GridError("SSH endpoint must not start with an option")
    return value


@dataclass(frozen=True)
class HostSpec:
    """A preconfigured trusted host and its bounded execution capacity."""

    host_id: str
    platform: str
    capabilities: tuple[str, ...] = ()
    capacity: int = 1
    trusted: bool = True
    runner: str = "local"
    endpoint: str | None = None
    physical: bool = False
    evidence_scope: str = "host_simulation"

    def __post_init__(self) -> None:
        object.__setattr__(self, "host_id", _identifier(self.host_id, "host ID"))
        object.__setattr__(self, "platform", _normal_platform(self.platform))
        object.__setattr__(self, "capabilities", _tuple_identifiers(self.capabilities, "host capability"))
        if type(self.capacity) is not int or not 1 <= self.capacity <= MAX_SESSIONS:
            raise GridError("host capacity is outside its bound")
        if type(self.trusted) is not bool:
            raise GridError("host trusted must be boolean")
        if self.runner not in RUNNERS:
            raise GridError("invalid host runner")
        if self.runner == "ssh":
            object.__setattr__(self, "endpoint", _validate_endpoint(self.endpoint))
        elif self.endpoint is not None:
            raise GridError("local host must not have an SSH endpoint")
        if type(self.physical) is not bool:
            raise GridError("host physical must be boolean")
        physical = self.physical or self.platform.startswith("physical_")
        object.__setattr__(self, "physical", physical)
        scope = self.evidence_scope
        if scope not in EVIDENCE_SCOPES:
            raise GridError("invalid evidence scope")
        if physical and scope == "host_simulation":
            # Physical execution is still opt-in, but must not be silently
            # labelled as simulator evidence in the receipt.
            object.__setattr__(self, "evidence_scope", "device")
        if not physical and scope == "device":
            raise GridError("non-physical hosts cannot claim device evidence")

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "HostSpec":
        if not isinstance(value, Mapping):
            raise GridError("host entry must be an object")
        return cls(
            host_id=value.get("host_id", value.get("id")),
            platform=value.get("platform"),
            capabilities=value.get("capabilities", ()),
            capacity=value.get("capacity", 1),
            trusted=value.get("trusted", True),
            runner=value.get("runner", "local"),
            endpoint=value.get("endpoint"),
            physical=value.get("physical", False),
            evidence_scope=value.get("evidence_scope", "host_simulation"),
        )

    def supports(self, request: "SessionRequest", *, allow_physical: bool) -> tuple[bool, str | None]:
        if not self.trusted:
            return False, "host_not_trusted"
        if request.platform is not None and request.platform != self.platform:
            return False, "platform_mismatch"
        if not set(request.capabilities).issubset(set(self.capabilities) | {self.platform}):
            return False, "capability_mismatch"
        if request.physical and not self.physical:
            return False, "physical_host_required"
        if self.physical and not request.physical:
            return False, "physical_request_required"
        if self.physical and not allow_physical:
            return False, "physical_opt_in_required"
        return True, None

    def public(self) -> dict[str, Any]:
        # Endpoint and runner details can contain usernames or operator
        # topology.  A receipt only needs the non-secret scheduling identity.
        return {
            "host_id": self.host_id,
            "platform": self.platform,
            "capabilities": list(self.capabilities),
            "capacity": self.capacity,
            "trusted": self.trusted,
            "runner": self.runner,
            "physical": self.physical,
            "evidence_scope": self.evidence_scope,
        }


@dataclass(frozen=True)
class SessionRequest:
    """One bounded session request."""

    session_id: str
    command: tuple[str, ...]
    capabilities: tuple[str, ...] = ()
    platform: str | None = None
    timeout: float = DEFAULT_TIMEOUT_SECONDS
    physical: bool = False
    locks: tuple[str, ...] = ()
    build_digest: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "session_id", _identifier(self.session_id, "session ID"))
        object.__setattr__(self, "command", _bounded_command(self.command))
        object.__setattr__(self, "capabilities", _tuple_identifiers(self.capabilities, "required capability"))
        if self.platform is not None:
            object.__setattr__(self, "platform", _normal_platform(self.platform))
        if type(self.timeout) not in (int, float) or isinstance(self.timeout, bool) or not 0 < float(self.timeout) <= MAX_TIMEOUT_SECONDS:
            raise GridError("session timeout is outside its bound")
        if type(self.physical) is not bool:
            raise GridError("session physical must be boolean")
        object.__setattr__(self, "locks", _tuple_identifiers(self.locks, "session lock", MAX_LOCKS))
        if self.build_digest is not None:
            object.__setattr__(self, "build_digest", _digest(self.build_digest, "build digest"))

    @property
    def required_capabilities(self) -> tuple[str, ...]:
        """Alias used by callers that model capabilities as requirements."""

        return self.capabilities

    def public(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "capabilities": list(self.capabilities),
            "platform": self.platform,
            "timeout": float(self.timeout),
            "physical": self.physical,
            "locks": list(self.locks),
            "build_digest": self.build_digest,
        }


@dataclass(frozen=True)
class Lease:
    lease_id: str
    fencing_token: int
    session_id: str
    host_id: str
    locks: tuple[str, ...]
    acquired_ns: int
    marker: Path

    def public(self) -> dict[str, Any]:
        return {
            "lease_id": self.lease_id,
            "fencing_token": self.fencing_token,
            "session_id": self.session_id,
            "host_id": self.host_id,
            "locks": list(self.locks),
            "acquired_ns": self.acquired_ns,
        }


class LeaseManager:
    """Durable lease/fencing ledger shared by one scheduler workspace."""

    def __init__(self, root: Path):
        self.root = _private_directory(Path(root))
        self.directory = _private_directory(self.root / LEASE_DIR)
        self._lock = threading.RLock()
        self._active: dict[str, Lease] = {}
        self._next_token = 0
        counter = self.directory / COUNTER_MARKER
        if counter.is_symlink():
            raise GridError("invalid fencing counter")
        if counter.exists():
            try:
                value = _read_record(counter).get("next_token")
                if type(value) is not int or value < 0:
                    raise GridError("invalid fencing counter")
                self._next_token = value
            except GridError:
                # A malformed counter does not permit token reuse.  Refuse
                # the workspace instead of silently resetting its epoch.
                raise GridError("invalid fencing counter")
        self._load_markers()

    def _load_markers(self) -> None:
        for path in list(self.directory.glob("*.json")):
            if path.name == COUNTER_MARKER:
                continue
            if path.is_symlink() or not path.is_file():
                raise GridError("invalid lease marker")
            try:
                raw = _read_record(path)
                if raw.get("state") == "released":
                    continue
                if raw.get("schema") != SCHEMA_VERSION or raw.get("state") != "held":
                    raise GridError("unknown lease state")
                lease_id = _identifier(raw.get("lease_id"), "lease ID")
                token = raw.get("fencing_token")
                if type(token) is not int or token < 1:
                    raise GridError("invalid fencing token")
                session_id = _identifier(raw.get("session_id"), "session ID")
                host_id = _identifier(raw.get("host_id"), "host ID")
                locks = _tuple_identifiers(raw.get("locks", ()), "lease lock", MAX_LOCKS)
                if path.name != f"{lease_id}.json":
                    raise GridError("lease marker mismatch")
                lease = Lease(lease_id, token, session_id, host_id, locks,
                              int(raw.get("acquired_ns", 0)), path)
            except (GridError, TypeError, ValueError) as error:
                raise GridError("invalid lease marker") from error
            self._active[lease.lease_id] = lease
            self._next_token = max(self._next_token, lease.fencing_token)

    @property
    def active(self) -> tuple[Lease, ...]:
        with self._lock:
            return tuple(self._active.values())

    def host_occupied(self, host_id: str) -> int:
        with self._lock:
            return sum(1 for lease in self._active.values() if lease.host_id == host_id)

    def acquire(self, *, session_id: str, host_id: str, locks: Iterable[str] = ()) -> Lease:
        session_id = _identifier(session_id, "session ID")
        host_id = _identifier(host_id, "host ID")
        lock_names = _tuple_identifiers(tuple(locks), "lease lock", MAX_LOCKS)
        with self._lock:
            if any(lease.session_id == session_id for lease in self._active.values()):
                raise GridError("session already has a lease")
            held_locks = {lock for lease in self._active.values() for lock in lease.locks}
            if held_locks.intersection(lock_names):
                raise AdmissionError("requested lease lock is held")
            self._next_token += 1
            _safe_record(self.directory / COUNTER_MARKER, {
                "schema": SCHEMA_VERSION,
                "next_token": self._next_token,
            })
            lease = Lease(secrets.token_hex(16), self._next_token, session_id, host_id,
                          lock_names, time.monotonic_ns(), self.directory / "placeholder")
            marker = self.directory / f"{lease.lease_id}.json"
            lease = Lease(lease.lease_id, lease.fencing_token, lease.session_id,
                          lease.host_id, lease.locks, lease.acquired_ns, marker)
            _safe_record(marker, {
                "schema": SCHEMA_VERSION,
                "state": "held",
                "lease_id": lease.lease_id,
                "fencing_token": lease.fencing_token,
                "session_id": lease.session_id,
                "host_id": lease.host_id,
                "locks": list(lease.locks),
                "acquired_ns": lease.acquired_ns,
                "owner_pid": os.getpid(),
                "owner_start": _pid_start_time(os.getpid()),
                "process_pid": None,
                "process_start": None,
                "runner": "unknown",
            })
            self._active[lease.lease_id] = lease
            return lease

    def update_runtime(self, lease: Lease, *, runner: str, process_pid: int | None = None,
                       process_start: int | None = None, workspace: Path | None = None) -> bool:
        with self._lock:
            current = self._active.get(lease.lease_id)
            if current != lease or not self._marker_matches(lease):
                return False
            record = _read_record(lease.marker)
            record.update({
                "runner": runner,
                "process_pid": process_pid,
                "process_start": process_start,
            })
            if workspace is not None:
                record["workspace"] = str(workspace)
            _safe_record(lease.marker, record)
            return True

    def _marker_matches(self, lease: Lease) -> bool:
        try:
            record = _read_record(lease.marker)
        except GridError:
            return False
        return (
            record.get("schema") == SCHEMA_VERSION
            and record.get("state") == "held"
            and record.get("lease_id") == lease.lease_id
            and record.get("fencing_token") == lease.fencing_token
            and record.get("session_id") == lease.session_id
            and record.get("host_id") == lease.host_id
        )

    def verify(self, lease: Lease) -> bool:
        with self._lock:
            return self._active.get(lease.lease_id) == lease and self._marker_matches(lease)

    def release(self, lease: Lease, *, workspace: Path | None = None) -> bool:
        """Release only the still-current fencing token."""

        with self._lock:
            if self._active.get(lease.lease_id) != lease or not self._marker_matches(lease):
                return False
            record = _read_record(lease.marker)
            record.update({"state": "released", "released_ns": time.monotonic_ns()})
            _safe_record(lease.marker, record)
            self._active.pop(lease.lease_id, None)
            if workspace is not None:
                record["workspace"] = str(workspace)
            return True

    def drop_marker(self, lease: Lease) -> None:
        """Remove a released marker; never remove a held marker."""

        with self._lock:
            if lease.lease_id in self._active:
                return
            with contextlib.suppress(FileNotFoundError):
                lease.marker.unlink()

    def recover(self) -> dict[str, Any]:
        report = _recover_locked(self.root)
        # A scheduler may recover its own dead marker in-process during a
        # fault test or operator handoff.  Drop only entries whose durable
        # marker is no longer held; preserved remote markers stay fenced.
        with self._lock:
            for lease_id, lease in tuple(self._active.items()):
                try:
                    held = _read_record(lease.marker).get("state") == "held"
                except GridError:
                    held = lease.marker.exists() or lease.marker.is_symlink()
                if not held:
                    self._active.pop(lease_id, None)
        return report


@dataclass(frozen=True)
class RunnerResult:
    status: str
    returncode: int | None
    started_ns: int
    finished_ns: int
    stdout_sha256: str
    stderr_sha256: str
    stdout_bytes: int
    stderr_bytes: int
    output_truncated: bool = False
    cleanup_verified: bool = False
    error_code: str | None = None
    device_attested: bool = False

    def public(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "returncode": self.returncode,
            "started_ns": self.started_ns,
            "finished_ns": self.finished_ns,
            "stdout_sha256": self.stdout_sha256,
            "stderr_sha256": self.stderr_sha256,
            "stdout_bytes": self.stdout_bytes,
            "stderr_bytes": self.stderr_bytes,
            "output_truncated": self.output_truncated,
            "cleanup_verified": self.cleanup_verified,
            "device_attested": self.device_attested,
            **({"error_code": self.error_code} if self.error_code else {}),
        }


class Runner(Protocol):
    def run(self, command: Sequence[str], *, workspace: Path, timeout: float,
            environment: Mapping[str, str], on_started: Callable[[int, int | None], None],
            on_finished: Callable[[], None]) -> RunnerResult: ...


def _capture(reader: Any, sink: bytearray, done: threading.Event, overflow: list[bool]) -> None:
    try:
        while True:
            block = reader.read(4096)
            if not block:
                return
            if len(sink) < MAX_OUTPUT_BYTES:
                take = min(len(block), MAX_OUTPUT_BYTES - len(sink))
                sink.extend(block[:take])
                if take != len(block):
                    overflow[0] = True
            else:
                overflow[0] = True
    finally:
        done.set()
        with contextlib.suppress(Exception):
            reader.close()


def _execute_argv(command: Sequence[str], *, workspace: Path, timeout: float,
                  environment: Mapping[str, str], on_started: Callable[[int, int | None], None],
                  on_finished: Callable[[], None], runner_kind: str) -> RunnerResult:
    started_ns = time.monotonic_ns()
    output = bytearray()
    errors = bytearray()
    overflow_out = [False]
    overflow_err = [False]
    child: subprocess.Popen[bytes] | None = None
    returncode: int | None = None
    timed_out = False
    cleanup_verified = False
    status = "infrastructure_error"
    error_code: str | None = None
    try:
        child = subprocess.Popen(
            list(command), cwd=str(workspace), env=dict(environment),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True,
        )
        on_started(child.pid, _pid_start_time(child.pid))
        out_done = threading.Event()
        err_done = threading.Event()
        out_thread = threading.Thread(target=_capture, args=(child.stdout, output, out_done, overflow_out), daemon=True)
        err_thread = threading.Thread(target=_capture, args=(child.stderr, errors, err_done, overflow_err), daemon=True)
        out_thread.start()
        err_thread.start()
        try:
            returncode = child.wait(timeout=float(timeout))
        except subprocess.TimeoutExpired:
            timed_out = True
            with contextlib.suppress(Exception):
                terminate_process_group(child, grace_seconds=2)
            try:
                returncode = child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                error_code = "child_did_not_stop"
        if child is not None and process_group_exists(child.pid):
            with contextlib.suppress(Exception):
                terminate_process_group(child, grace_seconds=2)
        out_thread.join(5)
        err_thread.join(5)
        cleanup_verified = child.poll() is not None and not process_group_exists(child.pid)
        if timed_out:
            status = "timeout"
        elif returncode == 0:
            status = "passed"
        elif runner_kind == "ssh" and (returncode == 255 or returncode < 0):
            status = "connection_lost"
            error_code = "ssh_transport"
        else:
            status = "failed"
    except (OSError, ValueError, subprocess.SubprocessError):
        error_code = "runner_start"
        status = "infrastructure_error"
    finally:
        # Covers callback/fencing failures raised immediately after Popen,
        # before the normal wait/cleanup path has taken ownership of the
        # process group.  Never leave a child behind after losing its lease.
        if child is not None and child.poll() is None:
            with contextlib.suppress(Exception):
                terminate_process_group(child, grace_seconds=2)
            cleanup_verified = child.poll() is not None and not process_group_exists(child.pid)
        with contextlib.suppress(Exception):
            on_finished()
    # Stopping the client cannot prove the remote command has exited. Only
    # an ordinary SSH exit status carries the remote outcome.
    if runner_kind == "ssh" and (timed_out or returncode is None or not 0 <= returncode < 255):
        cleanup_verified = False
    finished_ns = time.monotonic_ns()
    return RunnerResult(
        status=status,
        returncode=returncode,
        started_ns=started_ns,
        finished_ns=finished_ns,
        stdout_sha256=_SHA256(output).hexdigest(),
        stderr_sha256=_SHA256(errors).hexdigest(),
        stdout_bytes=len(output),
        stderr_bytes=len(errors),
        output_truncated=bool(overflow_out[0] or overflow_err[0]),
        cleanup_verified=cleanup_verified,
        error_code=error_code,
    )


class LocalCommandRunner:
    """Run one argv in a local process group with bounded, hashed output."""

    def run(self, command: Sequence[str], *, workspace: Path, timeout: float,
            environment: Mapping[str, str], on_started: Callable[[int, int | None], None],
            on_finished: Callable[[], None]) -> RunnerResult:
        return _execute_argv(command, workspace=workspace, timeout=timeout,
                             environment=environment, on_started=on_started,
                             on_finished=on_finished, runner_kind="local")


class SSHStdioRunner:
    """Explicit stdio SSH runner; never invokes a shell or logs its endpoint."""

    def __init__(self, endpoint: str, *, ssh_binary: str = "ssh"):
        self.endpoint = _validate_endpoint(endpoint)
        if not isinstance(ssh_binary, str) or not ssh_binary or "\x00" in ssh_binary:
            raise GridError("invalid SSH binary")
        self.ssh_binary = ssh_binary

    def build_command(self, command: Sequence[str]) -> tuple[str, ...]:
        """Return the exact argv sent to ``Popen`` without making a connection."""

        # OpenSSH joins arguments after the destination before invoking the
        # remote login shell.  Quoting each element here preserves argv
        # boundaries without ever asking a local shell to parse the command.
        return (self.ssh_binary, "-T", "--", self.endpoint,
                *(shlex.quote(arg) for arg in _bounded_command(command)))

    def run(self, command: Sequence[str], *, workspace: Path, timeout: float,
            environment: Mapping[str, str], on_started: Callable[[int, int | None], None],
            on_finished: Callable[[], None]) -> RunnerResult:
        # The remote command is an argv after ``--``.  Environment values are
        # intentionally not forwarded: callers must arrange a remote profile.
        # OpenSSH joins command arguments before handing them to the remote
        # shell, so quote each argv element explicitly.  ``--`` belongs before
        # the destination to terminate SSH option parsing; putting it after
        # the destination would send it as part of the remote command.
        remote = self.build_command(command)
        return _execute_argv(remote, workspace=workspace, timeout=timeout,
                             environment=environment, on_started=on_started,
                             on_finished=on_finished, runner_kind="ssh")


class BuildCache:
    """Private content-addressed build artifact cache."""

    def __init__(self, root: Path):
        self.root = _private_directory(Path(root))

    @staticmethod
    def digest(data: bytes) -> str:
        if not isinstance(data, bytes):
            raise GridError("build data must be bytes")
        return _SHA256(data).hexdigest()

    def _path(self, digest: str) -> Path:
        digest = _digest(digest, "build digest")
        return self.root / digest[:2] / digest

    def put_bytes(self, data: bytes) -> str:
        if not isinstance(data, bytes) or len(data) > MAX_BUILD_BYTES:
            raise GridError("build artifact exceeds its bound")
        digest = self.digest(data)
        destination = self._path(digest)
        parent = _private_directory(destination.parent)
        if destination.is_symlink():
            raise GridError("content-addressed cache collision")
        if destination.exists():
            if not self.contains(digest):
                raise GridError("content-addressed cache collision")
            return digest
        temporary = parent / f".{digest}.{secrets.token_hex(8)}.tmp"
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            try:
                os.link(temporary, destination)
            except FileExistsError:
                pass
        finally:
            with contextlib.suppress(FileNotFoundError):
                temporary.unlink()
        if not self.contains(digest):
            raise GridError("content-addressed cache verification failed")
        return digest

    def put_file(self, source: Path) -> str:
        source = Path(source)
        if source.is_symlink() or not source.is_file():
            raise GridError("build source must be a regular file")
        if source.stat().st_size > MAX_BUILD_BYTES:
            raise GridError("build artifact exceeds its bound")
        hasher = _SHA256()
        with source.open("rb") as input_file:
            while True:
                block = input_file.read(1024 * 1024)
                if not block:
                    break
                hasher.update(block)
        digest = hasher.hexdigest()
        destination = self._path(digest)
        if destination.is_symlink():
            raise GridError("content-addressed cache collision")
        if destination.exists():
            if not self.contains(digest):
                raise GridError("content-addressed cache collision")
            return digest
        parent = _private_directory(destination.parent)
        temporary = parent / f".{digest}.{secrets.token_hex(8)}.tmp"
        try:
            with source.open("rb") as input_file, temporary.open("xb") as output:
                shutil.copyfileobj(input_file, output, length=1024 * 1024)
                output.flush()
                os.fsync(output.fileno())
            os.chmod(temporary, 0o600)
            with contextlib.suppress(FileExistsError):
                os.link(temporary, destination)
        finally:
            with contextlib.suppress(FileNotFoundError):
                temporary.unlink()
        if not self.contains(digest):
            raise GridError("content-addressed cache verification failed")
        return digest

    def contains(self, digest: str) -> bool:
        try:
            self.get_bytes(digest)
        except GridError:
            return False
        return True

    def get_bytes(self, digest: str) -> bytes:
        path = self._path(digest)
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BUILD_BYTES:
            raise GridError("build artifact is not present")
        data = path.read_bytes()
        if self.digest(data) != digest.lower():
            raise GridError("content-addressed cache verification failed")
        return data

    def materialize(self, digest: str, destination: Path, *, executable: bool = False) -> Path:
        data = self.get_bytes(digest)
        destination = Path(destination)
        if destination.exists() or destination.is_symlink():
            raise GridError("materialization destination must be fresh")
        _private_directory(destination.parent)
        temporary = destination.parent / f".{destination.name}.{secrets.token_hex(8)}.tmp"
        try:
            with temporary.open("xb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            os.chmod(temporary, 0o700 if executable else 0o600)
            os.replace(temporary, destination)
        finally:
            with contextlib.suppress(FileNotFoundError):
                temporary.unlink()
        return destination


def _workspace_tmpdir() -> Path:
    requested = os.environ.get("TMPDIR")
    if not requested:
        return Path(tempfile.gettempdir())
    path = Path(requested)
    if path.is_dir() and not path.is_symlink():
        try:
            return _private_directory(path)
        except GridError:
            pass
    return Path(tempfile.gettempdir())


def _claim_workspace(root: Path):
    """Hold an exclusive kernel lock for the full scheduler or recovery lifetime."""
    fd = os.open(root / ".scheduler.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise GridError("invalid scheduler lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return os.fdopen(fd, "rb")
    except BaseException as error:
        os.close(fd)
        if isinstance(error, BlockingIOError):
            raise GridError("workspace already has a scheduler") from error
        raise


def _safe_workspace(root: Path | None) -> tuple[Path, bool]:
    if root is None:
        path = Path(tempfile.mkdtemp(prefix="ashnazg-grid-", dir=str(_workspace_tmpdir())))
        os.chmod(path, 0o700)
        return path, True
    path = _private_directory(Path(root))
    return path, False


def _owned_recovery_workspace(root: Path, value: Any) -> Path | None:
    """Resolve a marker workspace while rejecting symlinked path components."""

    if not isinstance(value, str) or not value:
        return None
    candidate = Path(value)
    try:
        root_real = root.resolve()
        candidate_real = candidate.resolve(strict=False)
        candidate_real.relative_to(root_real)
    except (OSError, ValueError):
        return None
    if candidate_real == root_real:
        return None
    current = candidate
    while True:
        if current.is_symlink():
            return None
        if current == root:
            break
        if current == current.parent:
            return None
        current = current.parent
    return candidate


def _default_environment(workspace: Path, host: HostSpec, request: SessionRequest) -> dict[str, str]:
    home = _private_directory(workspace / "home")
    temp = _private_directory(workspace / "tmp")
    cache = _private_directory(workspace / "cache")
    path_value = os.environ.get("PATH", "/usr/bin:/bin")
    # Never copy the process environment wholesale.  In particular, tokens,
    # Android serials, and agent addresses must not cross the session boundary.
    return {
        "PATH": path_value,
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "LC_ALL": os.environ.get("LC_ALL", "C.UTF-8"),
        "HOME": str(home),
        "TMPDIR": str(temp),
        "XDG_CACHE_HOME": str(cache),
        "GRID_HOST_ID": host.host_id,
        "GRID_SESSION_ID": request.session_id,
        "GRID_PLATFORM": host.platform,
        "GRID_EVIDENCE_SCOPE": host.evidence_scope,
    }


class GridScheduler:
    """Capability/capacity scheduler for a bounded set of trusted hosts."""

    def __init__(self, hosts: Iterable[HostSpec], *, workspace: Path | None = None,
                 max_sessions: int = MAX_SESSIONS, allow_physical: bool = False,
                 cache: BuildCache | None = None,
                 runners: Mapping[str, Runner] | None = None):
        hosts = tuple(host if isinstance(host, HostSpec) else HostSpec.from_mapping(host)
                      for host in hosts)
        if not 1 <= len(hosts) <= MAX_HOSTS:
            raise GridError(f"hosts must contain between 1 and {MAX_HOSTS} entries")
        if len({host.host_id for host in hosts}) != len(hosts):
            raise GridError("host IDs must be unique")
        if type(max_sessions) is not int or not 1 <= max_sessions <= MAX_SESSIONS:
            raise GridError(f"max_sessions must be between 1 and {MAX_SESSIONS}")
        self.hosts = hosts
        self.max_sessions = max_sessions
        if type(allow_physical) is not bool:
            raise GridError("allow_physical must be boolean")
        self.allow_physical = allow_physical
        self._root, self._owned_root = _safe_workspace(workspace)
        self.run_id = secrets.token_hex(16)
        self._root = self._root.resolve()
        self._ownership = _claim_workspace(self._root)
        try:
            self._session_root = _private_directory(self._root / SESSION_DIR)
            self.leases = LeaseManager(self._root)
        except BaseException:
            self._ownership.close()
            raise
        self.cache = cache
        self._runners = dict(runners or {})
        self._condition = threading.Condition()
        self._running = 0
        self._host_running: dict[str, int] = {host.host_id: 0 for host in hosts}
        self._quarantined = {lease.host_id: "retained" for lease in self.leases.active}
        self._closed = False

    @property
    def workspace(self) -> Path:
        return self._root

    def _runner(self, host: HostSpec) -> Runner:
        if host.host_id in self._runners:
            return self._runners[host.host_id]
        if host.runner == "local":
            return LocalCommandRunner()
        if host.endpoint is None:
            raise GridError("SSH host is missing its endpoint")
        return SSHStdioRunner(host.endpoint)

    def _compatibility(self, request: SessionRequest) -> tuple[list[HostSpec], list[str]]:
        compatible: list[HostSpec] = []
        reasons: list[str] = []
        for host in self.hosts:
            accepted, reason = host.supports(request, allow_physical=self.allow_physical)
            if accepted and self._owned_root and host.runner == "ssh":
                reasons.append("persistent_workspace_required")
            elif accepted:
                compatible.append(host)
            elif reason and reason not in reasons:
                reasons.append(reason)
        return compatible, reasons

    def _acquire_slot(self, request: SessionRequest) -> tuple[HostSpec, Lease]:
        compatible, reasons = self._compatibility(request)
        if not compatible:
            if "persistent_workspace_required" in reasons:
                raise AdmissionError("SSH requires a persistent --workspace")
            if "physical_opt_in_required" in reasons:
                raise AdmissionError("physical execution requires explicit opt-in")
            if "host_not_trusted" in reasons or not reasons:
                raise AdmissionError("no trusted host supports the request")
            raise AdmissionError("no configured host supports the request")
        with self._condition:
            while True:
                if self._closed:
                    raise GridError("grid scheduler is closed")
                if self._running < self.max_sessions:
                    candidates = [
                        host for host in compatible
                        if host.host_id not in self._quarantined
                        and self._host_running[host.host_id] < host.capacity
                        and self.leases.host_occupied(host.host_id) < host.capacity
                    ]
                    if candidates:
                        # Deterministic least-loaded scheduling keeps the
                        # receipt stable while still spreading sessions.
                        candidates.sort(key=lambda item: (self._host_running[item.host_id], item.host_id))
                        lock_conflict = False
                        for host in candidates:
                            try:
                                lease = self.leases.acquire(
                                    session_id=request.session_id,
                                    host_id=host.host_id,
                                    locks=request.locks,
                                )
                            except AdmissionError:
                                lock_conflict = True
                                continue
                            self._running += 1
                            self._host_running[host.host_id] += 1
                            return host, lease
                        if lock_conflict:
                            # A lock held by this scheduler will notify after
                            # release.  A lock held by an unknown/stale lease
                            # is not guessed away and is reported blocked.
                            active_local = any(self._host_running[host.host_id] > 0 for host in candidates)
                            if not active_local:
                                raise AdmissionError("requested lease lock is held")
                # If all compatible capacity is occupied by a retained lease,
                # waiting cannot improve safety.  A live local session owned
                # by this scheduler, however, will notify when it completes.
                active_local = any(
                    self._host_running[host.host_id] > 0
                    for host in compatible if host.host_id not in self._quarantined
                )
                retained_only = all(
                    (host.host_id in self._quarantined)
                    or self.leases.host_occupied(host.host_id) >= host.capacity
                    for host in compatible
                )
                if retained_only and not active_local:
                    raise AdmissionError("trusted host capacity is retained by an unverified lease")
                self._condition.wait(timeout=0.25)

    def _mark_runtime(self, lease: Lease, host: HostSpec, workspace: Path,
                      pid: int | None, start: int | None) -> None:
        if not self.leases.update_runtime(lease, runner=host.runner, process_pid=pid,
                                          process_start=start, workspace=workspace):
            raise RunnerDrop("lease fencing verification failed before execution")

    def _release_slot(self, host: HostSpec) -> None:
        with self._condition:
            self._running -= 1
            self._host_running[host.host_id] -= 1
            self._condition.notify_all()

    def _one(self, request: SessionRequest) -> dict[str, Any]:
        started_ns = time.monotonic_ns()
        host: HostSpec | None = None
        lease: Lease | None = None
        workspace: Path | None = None
        cleanup = False
        result: RunnerResult | None = None
        process_state = {"pid": None, "start": None}
        try:
            if self.cache is not None and request.build_digest is not None and not self.cache.contains(request.build_digest):
                raise AdmissionError("requested build is absent from content-addressed cache")
            host, lease = self._acquire_slot(request)
            workspace = self._session_root / f"{request.session_id}-{lease.fencing_token}"
            try:
                workspace.mkdir(mode=0o700, exist_ok=False)
            except FileExistsError:
                # No runner started. Never adopt or clean a pre-existing path.
                if not self.leases.release(lease):
                    raise RunnerDrop("lease changed before launch") from None
                self.leases.drop_marker(lease)
                raise AdmissionError("session workspace already exists") from None
            created = workspace.lstat()
            _safe_record(workspace / SESSION_MARKER, {
                "schema": SCHEMA_VERSION,
                "state": "starting",
                "session_id": request.session_id,
                "run_id": self.run_id,
                "host_id": host.host_id,
                "platform": host.platform,
                "evidence_scope": host.evidence_scope,
                "lease_id": lease.lease_id,
                "fencing_token": lease.fencing_token,
                "owner_pid": os.getpid(),
                "owner_start": _pid_start_time(os.getpid()),
            })
            if not self.leases.update_runtime(lease, runner=host.runner, workspace=workspace):
                raise RunnerDrop("lease fencing verification failed before execution")
            environment = _default_environment(workspace, host, request)
            runner = self._runner(host)
            command = (_resolve_local_command(request.command)
                       if host.runner == "local" else request.command)

            def on_started(pid: int, start: int | None) -> None:
                process_state["pid"] = pid
                process_state["start"] = start
                self._mark_runtime(lease, host, workspace, pid, start)
                _safe_record(workspace / SESSION_MARKER, {
                    "schema": SCHEMA_VERSION,
                    "state": "running",
                    "session_id": request.session_id,
                    "run_id": self.run_id,
                    "host_id": host.host_id,
                    "platform": host.platform,
                    "evidence_scope": host.evidence_scope,
                    "lease_id": lease.lease_id,
                    "fencing_token": lease.fencing_token,
                    "process_pid": pid,
                    "process_start": start,
                })

            def on_finished() -> None:
                # The runner owns process-group termination.  This callback is
                # deliberately only an observation hook for the marker.
                return None

            result = runner.run(command, workspace=workspace, timeout=float(request.timeout),
                                environment=environment, on_started=on_started,
                                on_finished=on_finished)
            if not self.leases.verify(lease):
                raise RunnerDrop("lease fencing verification failed after execution")
            if not result.cleanup_verified:
                raise RunnerDrop("runner cleanup could not be verified")
            if not os.path.samestat(created, workspace.lstat()):
                raise RunnerDrop("session directory changed")
            marker = _read_record(workspace / SESSION_MARKER)
            if (marker.get("run_id") != self.run_id or marker.get("session_id") != lease.session_id
                    or marker.get("lease_id") != lease.lease_id or marker.get("host_id") != host.host_id
                    or marker.get("fencing_token") != lease.fencing_token):
                raise RunnerDrop("session marker changed")
            shutil.rmtree(workspace)
            cleanup = self.leases.release(lease, workspace=workspace)
            if not cleanup:
                raise RunnerDrop("lease release could not be verified")
            self.leases.drop_marker(lease)
            status = result.status
            device_attested = bool(
                result.device_attested
                and host.physical
                and request.physical
                and host.evidence_scope == "device"
            )
            evidence_scope = "device" if device_attested else "host_simulation"
            return {
                "schema": SCHEMA_VERSION,
                "run_id": self.run_id,
                "session_id": request.session_id,
                "host": host.public(),
                "lease_id": lease.lease_id,
                "fencing_token": lease.fencing_token,
                "status": status,
                "cleanup": cleanup,
                "evidence_scope": evidence_scope,
                "configured_evidence_scope": host.evidence_scope,
                "device_attested": device_attested,
                "device_evidence": device_attested,
                "device_evidence_records": ([{"host_id": host.host_id}] if device_attested else []),
                "runner": result.public(),
                "started_ns": started_ns,
                "finished_ns": time.monotonic_ns(),
            }
        except AdmissionError as exc:
            return {
                "schema": SCHEMA_VERSION,
                "run_id": self.run_id,
                "session_id": request.session_id,
                "status": "blocked",
                "cleanup": True,
                "error_code": _error_code(exc, keep_admission_reason=True),
                "evidence_scope": "unverified",
                "device_evidence": False,
                "device_evidence_records": [],
                "started_ns": started_ns,
                "finished_ns": time.monotonic_ns(),
            }
        except RunnerDrop as exc:
            if host is not None:
                with self._condition:
                    self._quarantined[host.host_id] = _error_code(exc)
            return {
                "schema": SCHEMA_VERSION,
                "run_id": self.run_id,
                "session_id": request.session_id,
                "host": host.public() if host else None,
                "lease_id": lease.lease_id if lease else None,
                "fencing_token": lease.fencing_token if lease else None,
                "status": "connection_lost" if result is None or result.status == "connection_lost" else "infrastructure_error",
                "cleanup": False,
                "error_code": _error_code(exc),
                "evidence_scope": "host_simulation" if host else "unverified",
                "configured_evidence_scope": host.evidence_scope if host else None,
                "device_attested": False,
                "device_evidence": False,
                "device_evidence_records": [],
                "runner": result.public() if result else None,
                "started_ns": started_ns,
                "finished_ns": time.monotonic_ns(),
            }
        except (GridError, OSError, ValueError, TypeError) as exc:
            if host is not None and lease is not None:
                with self._condition:
                    self._quarantined[host.host_id] = _error_code(exc)
            return {
                "schema": SCHEMA_VERSION,
                "session_id": request.session_id,
                "host": host.public() if host else None,
                "lease_id": lease.lease_id if lease else None,
                "fencing_token": lease.fencing_token if lease else None,
                "status": "infrastructure_error",
                "cleanup": False if lease else True,
                "error_code": _error_code(exc),
                "evidence_scope": "host_simulation" if host else "unverified",
                "configured_evidence_scope": host.evidence_scope if host else None,
                "device_attested": False,
                "device_evidence": False,
                "device_evidence_records": [],
                "runner": result.public() if result else None,
                "started_ns": started_ns,
                "finished_ns": time.monotonic_ns(),
            }
        finally:
            if host is not None:
                self._release_slot(host)

    def run(self, requests: Iterable[SessionRequest]) -> dict[str, Any]:
        requests = tuple(requests)
        if not 1 <= len(requests) <= MAX_REQUESTS:
            raise GridError(f"requests must contain between 1 and {MAX_REQUESTS} entries")
        if len({request.session_id for request in requests}) != len(requests):
            raise GridError("session IDs must be unique")
        started_ns = time.monotonic_ns()
        rows: list[dict[str, Any] | None] = [None] * len(requests)
        with ThreadPoolExecutor(max_workers=min(self.max_sessions, len(requests)),
                                thread_name_prefix="ashnazg-grid") as executor:
            futures = {executor.submit(self._one, request): index for index, request in enumerate(requests)}
            for future in as_completed(futures):
                index = futures[future]
                try:
                    rows[index] = future.result()
                except BaseException:
                    # A worker exception must never lose the session index or
                    # expose an exception string that could contain a secret.
                    rows[index] = {
                        "schema": SCHEMA_VERSION,
                        "session_id": requests[index].session_id,
                        "status": "infrastructure_error",
                        "cleanup": False,
                        "error_code": "worker_exception",
                        "evidence_scope": "unverified",
                        "device_evidence": False,
                        "device_evidence_records": [],
                    }
        final_rows = [row for row in rows if row is not None]
        statuses = [row["status"] for row in final_rows]
        if statuses and all(status == "passed" for status in statuses):
            status = "passed"
        elif statuses and all(status == "blocked" for status in statuses):
            status = "blocked"
        else:
            status = "failed"
        scopes = sorted({str(row.get("evidence_scope", "unverified")) for row in final_rows})
        evidence_scope = scopes[0] if len(scopes) == 1 else "mixed"
        device_records = [record for row in final_rows for record in row.get("device_evidence_records", [])]
        return {
            "schema": SCHEMA_VERSION,
            "run_id": self.run_id,
            "status": status,
            "started_ns": started_ns,
            "finished_ns": time.monotonic_ns(),
            "max_sessions": self.max_sessions,
            "requested": len(requests),
            "hosts": [host.public() for host in self.hosts],
            "results": final_rows,
            "evidence_scope": evidence_scope,
            "evidence_scopes": scopes,
            "configured_evidence_scopes": sorted({
                str(row.get("configured_evidence_scope", "unverified")) for row in final_rows
            }),
            "device_evidence": bool(final_rows) and all(row.get("device_evidence") is True for row in final_rows),
            "device_evidence_records": device_records,
            "cleanup": all(row.get("cleanup") is True for row in final_rows),
            "quarantined_hosts": sorted(self._quarantined),
        }

    def close(self) -> bool:
        with self._condition:
            if self._ownership.closed:
                return self._cleanup_result
            self._closed = True
            self._condition.notify_all()
            while self._running:
                self._condition.wait()
        # A held lease is intentionally not released here.  Releasing an
        # unverified lease would allow stale work to overlap a new session.
        clean = not self.leases.active
        if clean and self._owned_root:
            with contextlib.suppress(OSError):
                shutil.rmtree(self._root)
            clean = not self._root.exists()
        self._cleanup_result = clean
        self._ownership.close()
        return clean

    def recover(self) -> dict[str, Any]:
        """Run the conservative recovery check for this scheduler workspace."""

        if self._ownership.closed:
            raise GridError("scheduler is closed")
        report = self.leases.recover()
        with self._condition:
            occupied = {lease.host_id for lease in self.leases.active}
            for host_id in tuple(self._quarantined):
                if host_id not in occupied:
                    self._quarantined.pop(host_id, None)
            self._condition.notify_all()
        return report

    def __enter__(self) -> "GridScheduler":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


def load_hosts(path: Path) -> tuple[HostSpec, ...]:
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_RECORD_BYTES:
        raise GridError("host configuration must be a bounded regular file")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise GridError("host configuration is not valid JSON") from exc
    entries = raw.get("hosts") if isinstance(raw, Mapping) else raw
    if not isinstance(entries, list):
        raise GridError("host configuration must contain a hosts list")
    if not 1 <= len(entries) <= MAX_HOSTS:
        raise GridError(f"hosts must contain between 1 and {MAX_HOSTS} entries")
    return tuple(HostSpec.from_mapping(item) for item in entries)


def load_requests(value: str | Path) -> tuple[SessionRequest, ...]:
    """Load a bounded JSON array from an inline argument or regular file.

    The CLI keeps the request array separate from shell parsing.  A path is
    used only when it names an existing regular file; otherwise the argument
    itself must be a JSON array.  Commands remain argv arrays and are never
    interpreted as shell text.
    """

    raw_value = str(value)
    inline = raw_value.lstrip()[:1] in "[{"
    candidate = Path(raw_value) if not inline else None
    if candidate is not None and candidate.exists():
        if candidate.is_symlink() or not candidate.is_file() or candidate.stat().st_size > MAX_RECORD_BYTES:
            raise GridError("request input must be a bounded regular file")
        try:
            raw = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise GridError("request input is not valid JSON") from exc
    else:
        if len(raw_value.encode("utf-8")) > MAX_RECORD_BYTES:
            raise GridError("request input exceeds its bound")
        try:
            raw = json.loads(raw_value)
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise GridError("request input is not valid JSON") from exc
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_REQUESTS:
        raise GridError(f"requests must contain between 1 and {MAX_REQUESTS} entries")
    requests: list[SessionRequest] = []
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise GridError(f"request {index} must be an object")
        command_value = item.get("command")
        if isinstance(command_value, (str, bytes)) or not isinstance(command_value, Sequence):
            raise GridError(f"request {index} command must be an argv array")
        capabilities = item.get("capabilities", item.get("required_capabilities", ()))
        locks = item.get("locks", ())
        if isinstance(capabilities, str) or isinstance(locks, str):
            raise GridError(f"request {index} capabilities and locks must be arrays")
        requests.append(SessionRequest(
            item.get("session_id", f"grid-{index + 1}"),
            tuple(command_value),
            capabilities=capabilities,
            platform=item.get("platform"),
            timeout=item.get("timeout", DEFAULT_TIMEOUT_SECONDS),
            physical=item.get("physical", False),
            locks=locks,
            build_digest=item.get("build_digest"),
        ))
    return tuple(requests)


def recover(root: Path) -> dict[str, Any]:
    root = _private_directory(Path(root), create=False).resolve()
    with _claim_workspace(root):
        return _recover_locked(root)


def _recover_locked(root: Path) -> dict[str, Any]:
    """Conservatively recover dead local sessions without signalling anything.

    Remote leases are always preserved because an SSH transport drop does not
    prove that the remote process stopped.  A local marker is removed only if
    both its owner and child process are dead, with PID start-time checks where
    Linux exposes them.
    """

    root = _private_directory(Path(root), create=False)
    directory = root / LEASE_DIR
    if not directory.exists():
        return {"schema": SCHEMA_VERSION, "removed": 0, "preserved": 0, "uncertain": 0}
    removed = 0
    preserved = 0
    uncertain = 0
    _private_directory(directory, create=False)
    for marker in sorted(directory.glob("*.json")):
        if marker.is_symlink() or not marker.is_file():
            continue
        try:
            record = _read_record(marker)
        except GridError:
            uncertain += 1
            continue
        if record.get("schema") != SCHEMA_VERSION or record.get("state") != "held":
            continue
        runner = record.get("runner")
        if runner != "local":
            preserved += 1
            continue
        owner_pid = record.get("owner_pid")
        child_pid = record.get("process_pid")
        # A crash between spawning and recording the child can leave a live
        # process group. Missing identity is never evidence of termination.
        if any(type(pid) is not int or not 0 < pid <= 2**31 - 1 for pid in (owner_pid, child_pid)):
            uncertain += 1
            continue
        owner_alive = _pid_alive(owner_pid, record.get("owner_start"))
        child_alive = _pid_alive(child_pid, record.get("process_start"))
        if owner_alive or child_alive or process_group_exists(child_pid):
            preserved += 1
            continue
        workspace = _owned_recovery_workspace(root, record.get("workspace"))
        try:
            session = _identifier(record.get("session_id"), "session ID")
            token = record["fencing_token"]
            expected = root / SESSION_DIR / f"{session}-{token}"
            if (type(token) is not int or token < 1 or marker.stem != record.get("lease_id")
                    or workspace != expected):
                raise GridError("unowned recovery path")
            # Require an independent matching session marker. A lease by itself
            # must never authorize removal of another directory in the root.
            claimed = _read_record(workspace / SESSION_MARKER)
            if claimed.get("state") != "running" or any(
                claimed.get(key) != record.get(key)
                for key in ("schema", "session_id", "host_id", "lease_id", "fencing_token",
                            "process_pid", "process_start")
            ):
                raise GridError("session does not match lease")
            shutil.rmtree(workspace)
            marker.unlink()
            removed += 1
        except (OSError, GridError, KeyError):
            uncertain += 1
    return {
        "schema": SCHEMA_VERSION,
        "removed": removed,
        "preserved": preserved,
        "uncertain": uncertain,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m scripts.workflows grid",
        description=__doc__,
        allow_abbrev=False,
    )
    parser.add_argument("verb", nargs="?", choices=("grid",), default="grid")
    parser.add_argument("--config", type=Path, help="trusted host configuration JSON")
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--cache-root", type=Path)
    parser.add_argument("--max-sessions", type=int, default=MAX_SESSIONS)
    parser.add_argument("--allow-physical", action="store_true")
    parser.add_argument("--recover", action="store_true")
    parser.add_argument("--session-id", default="grid-session")
    parser.add_argument("--platform")
    parser.add_argument("--capability", action="append", default=[])
    parser.add_argument("--physical", action="store_true")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--build-digest")
    request_group = parser.add_mutually_exclusive_group()
    request_group.add_argument("--command", nargs=argparse.REMAINDER)
    request_group.add_argument("--requests", help="JSON array or path to a JSON request array")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point.  Return 0 success, 1 run failure, 2 invalid input."""

    values = list(sys.argv[1:] if argv is None else argv)
    if values and values[0] == "grid":
        values = values[1:]
    try:
        parser = _parser()
        args = parser.parse_args(values)
        if args.recover:
            if args.workspace is None:
                raise GridError("--workspace is required with --recover")
            print(json.dumps(recover(args.workspace), sort_keys=True))
            return 0
        if args.config is None:
            raise GridError("--config is required")
        if args.command is None and args.requests is None:
            raise GridError("one of --command or --requests is required")
        if args.command is not None and "--requests" in args.command:
            raise GridError("--command and --requests are mutually exclusive")
        hosts = load_hosts(args.config)
        cache = BuildCache(args.cache_root) if args.cache_root is not None else None
        if args.requests is not None:
            if args.session_id != "grid-session" or args.platform is not None or args.capability or args.physical or args.build_digest is not None:
                raise GridError("per-session options cannot be combined with --requests")
            requests = load_requests(args.requests)
        else:
            if not args.command:
                raise GridError("--command is required")
            requests = (SessionRequest(
                args.session_id,
                tuple(args.command),
                capabilities=tuple(args.capability),
                platform=args.platform,
                timeout=args.timeout,
                physical=args.physical,
                build_digest=args.build_digest,
            ),)
        with GridScheduler(hosts, workspace=args.workspace, max_sessions=args.max_sessions,
                           allow_physical=args.allow_physical, cache=cache) as scheduler:
            report = scheduler.run(requests)
            clean = scheduler.close()
        report["cleanup"] = bool(report.get("cleanup") and clean)
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 0 if report["status"] == "passed" and report["cleanup"] else 1
    except (GridError, OSError, ValueError) as exc:
        print(json.dumps({"schema": SCHEMA_VERSION, "status": "invalid",
                          "error": _error_code(exc, keep_admission_reason=True)}, sort_keys=True), file=sys.stderr)
        return 2
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2


# Small compatibility aliases keep the public vocabulary convenient for
# callers that describe this as a coordinator/host/session rather than a
# scheduler/spec/request.  They do not create separate implementations.
GridCoordinator = GridScheduler
DeviceHost = HostSpec
GridSession = SessionRequest
ContentAddressedCache = BuildCache


__all__ = [
    "AdmissionError", "BuildCache", "ContentAddressedCache", "DeviceHost",
    "EVIDENCE_SCOPES", "GridCoordinator", "GridError", "GridScheduler", "GridSession",
    "HostSpec", "Lease", "LeaseManager", "LocalCommandRunner", "MAX_SESSIONS",
    "PLATFORMS", "RunnerDrop", "RunnerResult", "SSHStdioRunner", "SCHEMA_VERSION",
    "SessionRequest", "load_hosts", "load_requests", "main", "recover",
]
