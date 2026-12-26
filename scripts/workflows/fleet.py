"""Bounded local fleet orchestration with isolated warm worker environments.

The runner owns local processes only. It reuses the repository suite queue's
Job/pick contract while keeping local receipts explicitly separate from device
evidence. The package dispatcher calls main(argv) with fleet or spawn first.
"""

from __future__ import annotations

import argparse
import contextlib
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import Iterable, Sequence

from scripts.ci_emulator import process_group_exists, terminate_process_group
from scripts.suite_queue import Job, pick


MAX_WORKERS = 8
MAX_ITEMS = 64
MAX_OUTPUT_BYTES = 64 * 1024
MAX_COMMAND_ARGS = 64
MAX_TIMEOUT_SECONDS = 300.0
MAX_CLEANUP_SECONDS = 10.0
MARKER_NAME = "fleet-worker.json"
RECEIPT_NAME = "receipt.json"
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\Z")
_FORBIDDEN_ENV = frozenset({
    "ANDROID_SERIAL", "ANDROID_DEVICE", "ADB_SERVER_PORT", "ASHNAZG_TOKEN",
    "ASHNAZG_AGENT_ADDR", "ASHNAZG_SESSION_ID", "ASHNAZG_LEASE_PROOF_FILE",
})
_INHERITED_ENV = ("PATH", "LANG", "LC_ALL", "SYSTEMROOT")


class FleetError(ValueError):
    """A caller-visible invalid or unsafe fleet request."""


def _valid_identifier(value: str, label: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise FleetError(f"invalid {label}")
    return value


def _private_directory(path: Path, *, create: bool = True) -> Path:
    """Create/check a caller-owned mode-0700 directory without following links."""

    path = Path(path)
    if path.is_symlink():
        raise FleetError("private path must not be a symlink")
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.is_dir() or path.is_symlink():
        raise FleetError("private path must be a directory")
    info = path.stat()
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise FleetError("private path must be mode 0700")
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise FleetError("private path is not owned by this user")
    return path


def _write_json(path: Path, value: dict) -> None:
    """Atomically write a small private marker/receipt."""

    path = Path(path)
    parent = _private_directory(path.parent)
    temporary = parent / f".{path.name}.{secrets.token_hex(6)}.tmp"
    data = (json.dumps(value, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":")) + "\n").encode("utf-8")
    if len(data) > 64 * 1024:
        raise FleetError("fleet record too large")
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


def _read_json(path: Path) -> dict:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024:
            raise FleetError("invalid fleet record")
        with path.open("rb") as source:
            data = source.read(64 * 1024 + 1)
        value = json.loads(data.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, FleetError) as exc:
        if isinstance(exc, FleetError):
            raise
        raise FleetError("invalid fleet record") from exc
    if not isinstance(value, dict):
        raise FleetError("invalid fleet record")
    return value


def _pid_start_time(pid: int) -> int | None:
    """Read Linux procfs start jiffies for PID-reuse fencing when available."""

    if type(pid) is not int or pid <= 0:
        return None
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        close = raw.rfind(")")
        tail = raw[close + 2:].split()
        return int(tail[19]) if len(tail) > 19 else None
    except (OSError, UnicodeError, ValueError, IndexError):
        return None


def _pid_alive(pid: int) -> bool:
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
    return True


def _bounded_command(command: Sequence[str]) -> list[str]:
    if isinstance(command, (str, bytes)) or not isinstance(command, Sequence):
        raise FleetError("command must be an argv sequence")
    if not 1 <= len(command) <= MAX_COMMAND_ARGS:
        raise FleetError("command has an invalid argument count")
    result = []
    for arg in command:
        if not isinstance(arg, str) or not arg or "\x00" in arg or len(arg) > 4096:
            raise FleetError("command contains an invalid argument")
        result.append(arg)
    return result


def _resolve_local_command(command: Sequence[str]) -> list[str]:
    """Keep the worker cwd private while making a relative Python fixture usable."""

    result = _bounded_command(command)
    if len(result) >= 2 and Path(result[0]).name.startswith("python"):
        script = Path(result[1])
        if script.suffix == ".py" and not script.is_absolute():
            result[1] = str((Path.cwd() / script).resolve())
    if result and ("/" in result[0] or "\\" in result[0]) and not Path(result[0]).is_absolute():
        result[0] = str((Path.cwd() / result[0]).resolve())
    return result


def _capture(reader, sink: bytearray, done: threading.Event, overflow: list[bool]) -> None:
    """Drain one child pipe while retaining only a bounded prefix."""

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


@dataclass(frozen=True)
class WorkItem:
    """One queue item compatible with scripts.suite_queue.Job."""

    key: str
    estimate_ms: int = 1
    needs: tuple[str, ...] = ()
    locks: tuple[str, ...] = ()

    def __post_init__(self):
        _valid_identifier(self.key, "work item key")
        if type(self.estimate_ms) is not int or not 1 <= self.estimate_ms <= 86_400_000:
            raise FleetError("invalid work item estimate")
        for name, values in (("needs", self.needs), ("locks", self.locks)):
            if not isinstance(values, tuple) or len(values) > 64:
                raise FleetError(f"invalid {name}")
            if any(not isinstance(value, str) or not _IDENTIFIER.fullmatch(value)
                   for value in values) or len(set(values)) != len(values):
                raise FleetError(f"invalid {name}")

    def job(self) -> Job:
        return Job(self.key, self.estimate_ms, self.needs, self.locks)


@dataclass(frozen=True)
class Lease:
    lease_id: str
    worker_id: str
    locks: tuple[str, ...]
    acquired_ns: int


class LeaseBroker:
    """In-process admission ledger with durable per-worker release markers."""

    def __init__(self, root: Path):
        self.root = _private_directory(root)
        self._held: dict[str, Lease] = {}
        self._by_worker: dict[str, Lease] = {}
        self._lock = threading.Lock()

    @property
    def held_locks(self) -> frozenset[str]:
        with self._lock:
            return frozenset(lock for lease in self._held.values() for lock in lease.locks)

    def acquire(self, worker_id: str, locks: Iterable[str] = ()) -> Lease:
        _valid_identifier(worker_id, "worker ID")
        lock_names = tuple(locks)
        if len(lock_names) != len(set(lock_names)) or any(
                not isinstance(lock, str) or not _IDENTIFIER.fullmatch(lock)
                for lock in lock_names):
            raise FleetError("invalid lease locks")
        with self._lock:
            if worker_id in self._by_worker:
                raise FleetError("worker already leased")
            held = {lock for lease in self._held.values() for lock in lease.locks}
            if held.intersection(lock_names):
                raise FleetError("lease lock is held")
            lease = Lease(secrets.token_hex(16), worker_id, lock_names, time.monotonic_ns())
            self._held[lease.lease_id] = lease
            self._by_worker[worker_id] = lease
        return lease

    def release(self, lease_id: str, worker_root: Path | None = None) -> bool:
        if not isinstance(lease_id, str) or not lease_id:
            raise FleetError("invalid lease ID")
        with self._lock:
            lease = self._held.get(lease_id)
            if lease is None:
                return False
            self._held.pop(lease_id, None)
            self._by_worker.pop(lease.worker_id, None)
        if worker_root is not None:
            _write_json(Path(worker_root) / "lease.json", {
                "schema": 1, "lease_id": lease_id, "worker_id": lease.worker_id,
                "locks": list(lease.locks), "state": "released",
                "released_ns": time.monotonic_ns(),
            })
        return True


class WorkerContext:
    """Reusable private environment for one local process worker."""

    def __init__(self, coordinator: "FleetCoordinator", worker_id: str, workspace: Path,
                 port: int, reservation: socket.socket):
        self.coordinator = coordinator
        self.worker_id = worker_id
        self.workspace = workspace
        self.port = port
        self._reservation = reservation
        self.environment = coordinator._environment(worker_id, workspace / "run", port)
        self.lease: Lease | None = None
        self.process: subprocess.Popen | None = None
        self._process_start: int | None = None
        self._busy = False
        self._fresh = True
        self._closed = False
        self.run_dir = self.workspace / "run"
        self.environment["ASHNAZG_FLEET_RUN_DIR"] = str(self.run_dir)
        _write_json(self.workspace / MARKER_NAME, {
            "schema": 1, "run_id": coordinator.run_id, "worker_id": worker_id,
            "owner_pid": os.getpid(), "owner_start": _pid_start_time(os.getpid()),
            "process_pid": None, "process_start": None, "state": "ready",
        })

    def _marker(self, **changes) -> None:
        marker = _read_json(self.workspace / MARKER_NAME)
        marker.update(changes)
        _write_json(self.workspace / MARKER_NAME, marker)

    def _reserve_release(self) -> None:
        if self._reservation is not None:
            with contextlib.suppress(OSError):
                self._reservation.close()
            self._reservation = None

    def claim(self) -> None:
        """Reserve this context before submitting work to an executor."""

        with self.coordinator._lock:
            if self._closed or self._busy:
                raise FleetError("worker is busy")
            self._busy = True

    def _release_claim(self) -> None:
        with self.coordinator._lock:
            self._busy = False

    def _prepare_run(self) -> None:
        """Remove previous item state while preserving warm static directories."""

        if not self._fresh:
            if self.run_dir.exists():
                shutil.rmtree(self.run_dir)
            self.environment = self.coordinator._environment(self.worker_id, self.run_dir, self.port)
            self.environment["ASHNAZG_FLEET_RUN_DIR"] = str(self.run_dir)
        self._fresh = False
        for name in ("lease.json", RECEIPT_NAME):
            with contextlib.suppress(FileNotFoundError):
                (self.workspace / name).unlink()

    def run(self, item: WorkItem, command: Sequence[str], timeout: float, *,
            _claimed: bool = False, evidence_scope: str = "local_process",
            device_serial: str | None = None) -> dict:
        if self._closed:
            raise FleetError("worker is closed")
        if self.process is not None or self.lease is not None:
            raise FleetError("worker is busy")
        command = _bounded_command(command)
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool):
            raise FleetError("invalid timeout")
        timeout = float(timeout)
        if not 0 < timeout <= MAX_TIMEOUT_SECONDS:
            raise FleetError("invalid timeout")
        if _claimed:
            if not self._busy:
                raise FleetError("worker was not claimed")
        else:
            self.claim()
        try:
            self._prepare_run()
        except Exception:
            self._release_claim()
            raise
        try:
            lease = self.coordinator.broker.acquire(self.worker_id, item.locks)
        except Exception:
            self._release_claim()
            raise
        self.lease = lease
        try:
            _write_json(self.workspace / "lease.json", {
                "schema": 1, "lease_id": lease.lease_id, "worker_id": self.worker_id,
                "locks": list(lease.locks), "state": "held", "acquired_ns": lease.acquired_ns,
            })
        except Exception:
            self.coordinator.broker.release(lease.lease_id)
            self.lease = None
            self._release_claim()
            raise
        started_ns = time.monotonic_ns()
        stdout = bytearray()
        stderr = bytearray()
        overflow_out = [False]
        overflow_err = [False]
        child = None
        status = "infrastructure_error"
        returncode = None
        timed_out = False
        try:
            self._reserve_release()
            child = subprocess.Popen(
                command, cwd=self.run_dir, env=self.environment,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=True,
            )
            self.process = child
            self._process_start = _pid_start_time(child.pid)
            self._marker(process_pid=child.pid, process_start=self._process_start, state="running")
            out_done = threading.Event()
            err_done = threading.Event()
            out_thread = threading.Thread(target=_capture,
                                          args=(child.stdout, stdout, out_done, overflow_out),
                                          daemon=True)
            err_thread = threading.Thread(target=_capture,
                                          args=(child.stderr, stderr, err_done, overflow_err),
                                          daemon=True)
            out_thread.start()
            err_thread.start()
            try:
                returncode = child.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                terminate_process_group(child, grace_seconds=2)
                returncode = child.wait(timeout=MAX_CLEANUP_SECONDS)
            if process_group_exists(child.pid):
                terminate_process_group(child, grace_seconds=2)
            out_thread.join(MAX_CLEANUP_SECONDS)
            err_thread.join(MAX_CLEANUP_SECONDS)
            if timed_out:
                status = "timeout"
            elif returncode == 0:
                status = "passed"
            else:
                status = "failed"
        except (OSError, ValueError) as exc:
            stderr.extend(str(exc).encode("utf-8", "replace")[:MAX_OUTPUT_BYTES - len(stderr)])
            status = "infrastructure_error"
        finally:
            finished_ns = time.monotonic_ns()
            stopped = self._finish_process()
            # Leave both the lease and running marker intact if a process
            # survives. Only close() may retry termination and then unlock.
            cleanup = stopped and self._release()
            if not cleanup:
                status = "infrastructure_error"
            if stopped:
                with contextlib.suppress(Exception):
                    self._marker(process_pid=None, process_start=None, state="ready")
                self._release_claim()
        row = {
            "schema": 1,
            "run_id": self.coordinator.run_id,
            "worker_id": self.worker_id,
            "lease_id": lease.lease_id,
            "workspace": str(self.workspace),
            "port": self.port,
            "item": item.key,
            "status": status,
            "returncode": returncode,
            "timed_out": timed_out,
            "started_ns": started_ns,
            "finished_ns": finished_ns,
            "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
            "stderr_sha256": hashlib.sha256(stderr).hexdigest(),
            "stdout_bytes": len(stdout),
            "stderr_bytes": len(stderr),
            "output_truncated": bool(overflow_out[0] or overflow_err[0]),
            "cleanup": cleanup,
            "evidence_scope": evidence_scope,
            "device_evidence": evidence_scope == "device",
            "device_evidence_records": ([{"serial": device_serial}] if device_serial else []),
        }
        if evidence_scope == "device" and not overflow_out[0]:
            # Pin verification to the original CLI response, independently of
            # any subsequent change to the files in the output directory.
            try:
                receipt = json.loads(stdout)
                if (receipt.get("status") == "passed" and isinstance(receipt.get("run_id"), str)
                        and isinstance(receipt.get("manifest_sha256"), str)):
                    row["suite_identity"] = {k: receipt[k] for k in ("run_id", "manifest_sha256")}
            except (ValueError, AttributeError, RecursionError):
                pass
        with contextlib.suppress(Exception):
            _write_json(self.workspace / RECEIPT_NAME, row)
        return row

    def _finish_process(self) -> bool:
        process = self.process
        if process is None:
            return True
        if process.poll() is None or process_group_exists(process.pid):
            terminate_process_group(process, grace_seconds=2)
        if process.poll() is None or process_group_exists(process.pid):
            return False
        self.process = None
        self._process_start = None
        return True

    def _release(self) -> bool:
        lease = self.lease
        self.lease = None
        if lease is None:
            return True
        try:
            return self.coordinator.broker.release(lease.lease_id, self.workspace)
        except Exception:
            return False

    def close(self) -> bool:
        if self._closed:
            return True
        clean = True
        try:
            if not self._finish_process():
                return False
            clean = self._release() and clean
            self._reserve_release()
            self._marker(process_pid=None, process_start=None, state="closed")
            marker = self.workspace / MARKER_NAME
            if marker.is_symlink() or not marker.is_file():
                return False
            shutil.rmtree(self.workspace)
        except (OSError, FleetError):
            clean = False
        finally:
            self._closed = True
        return clean


class FleetCoordinator:
    """Bounded pool of reusable workers and queue-aware parallel dispatch."""

    def __init__(self, workspace: Path | None = None, workers: int = 1,
                 *, preserve_host_context: bool = False):
        if type(workers) is not int or not 1 <= workers <= MAX_WORKERS:
            raise FleetError(f"workers must be between 1 and {MAX_WORKERS}")
        if workspace is None:
            workspace = Path(tempfile.mkdtemp(prefix="ashnazg-fleet-"))
            os.chmod(workspace, 0o700)
            self._owned_root = True
        else:
            self._owned_root = False
        self.root = _private_directory(Path(workspace).resolve())
        self.workers = workers
        self.preserve_host_context = preserve_host_context
        self.run_id = secrets.token_hex(16)
        self.broker = LeaseBroker(self.root)
        self._contexts: list[WorkerContext] = []
        self._lock = threading.Lock()
        self._closed = False

    def _environment(self, worker_id: str, workspace: Path, port: int) -> dict[str, str]:
        workspace.mkdir(mode=0o700)
        paths = {name: workspace / name for name in ("home", "tmp", "cache", "config", "state")}
        for path in paths.values():
            path.mkdir(mode=0o700, exist_ok=True)
        inherited = {key: value for key, value in os.environ.items()
                     if key in _INHERITED_ENV and key not in _FORBIDDEN_ENV}
        if self.preserve_host_context:
            inherited.update({key: value for key, value in os.environ.items()
                              if key in _MOBILE_CONTEXT_ENV})
        inherited.setdefault("PATH", os.defpath)
        inherited.update({
            "HOME": (os.environ.get("HOME", str(paths["home"]))
                     if self.preserve_host_context else str(paths["home"])),
            "TMPDIR": str(paths["tmp"]),
            "XDG_CACHE_HOME": str(paths["cache"]), "XDG_CONFIG_HOME": str(paths["config"]),
            "XDG_STATE_HOME": str(paths["state"]), "NPM_CONFIG_CACHE": str(paths["cache"]),
            "GRADLE_USER_HOME": str(paths["cache"]), "ASHNAZG_FLEET_WORKER": worker_id,
            "ASHNAZG_FLEET_WORKSPACE": str(workspace.parent), "ASHNAZG_FLEET_PORT": str(port),
            "ASHNAZG_FLEET_EVIDENCE_SCOPE": (
                "device" if self.preserve_host_context else "local_process"),
        })
        for key in _FORBIDDEN_ENV:
            if not (self.preserve_host_context and key == "ADB_SERVER_PORT"):
                inherited.pop(key, None)
        return inherited

    def _new_context(self) -> WorkerContext:
        index = len(self._contexts) + 1
        worker_id = f"worker-{index}"
        path = self.root / f"{self.run_id}-{worker_id}"
        _private_directory(path)
        reservation = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            reservation.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            reservation.bind(("127.0.0.1", 0))
            port = int(reservation.getsockname()[1])
            return WorkerContext(self, worker_id, path, port, reservation)
        except Exception:
            with contextlib.suppress(OSError):
                reservation.close()
            with contextlib.suppress(OSError):
                path.rmdir()
            raise

    def prewarm(self, count: int | None = None) -> list[WorkerContext]:
        if self._closed:
            raise FleetError("coordinator is closed")
        if count is None:
            count = self.workers
        if type(count) is not int or not 0 <= count <= self.workers:
            raise FleetError("invalid prewarm count")
        with self._lock:
            while len(self._contexts) < count:
                self._contexts.append(self._new_context())
            return list(self._contexts[:count])

    def select(self, jobs: Iterable[WorkItem | Job], succeeded: set[str],
               held: set[str]) -> WorkItem | Job | None:
        normalized = list(jobs)
        if any(not isinstance(job, (WorkItem, Job)) for job in normalized):
            raise FleetError("jobs must be WorkItem or Job")
        selected = pick([job.job() if isinstance(job, WorkItem) else job for job in normalized],
                        set(succeeded), set(held))
        if selected is None:
            return None
        for original in normalized:
            if original.key == selected.key:
                return original
        return None

    def pressure(self) -> dict:
        active = sum(context.process is not None or context.lease is not None or context._busy
                     for context in self._contexts)
        return {
            "active": active,
            "available": max(0, self.workers - active),
            "max_workers": self.workers,
            "max_items": MAX_ITEMS,
            "reason": "bounded_worker_pool",
        }

    def _available_context(self) -> WorkerContext:
        for context in self._contexts:
            if (context.process is None and context.lease is None
                    and not context._busy and not context._closed):
                return context
        raise FleetError("no warm worker available")

    def run_item(self, item: WorkItem, command: Sequence[str], timeout: float = 30.0) -> dict:
        if not isinstance(item, WorkItem):
            raise FleetError("run item must be WorkItem")
        self.prewarm(max(len(self._contexts), 1))
        with self._lock:
            context = next((worker for worker in self._contexts
                            if worker.process is None and worker.lease is None
                            and not worker._busy), None)
            if context is None:
                raise FleetError("no warm worker available")
            context._busy = True
        try:
            return context.run(item, command, timeout, _claimed=True)
        except Exception:
            context._release_claim()
            raise

    def run(self, items: Iterable[WorkItem], command: Sequence[str] | dict,
            timeout: float = 30.0, *, prewarm: int = 0,
            evidence_scope: str = "local_process",
            device_serials: dict[str, str] | None = None) -> list[dict]:
        work = list(items)
        if not 1 <= len(work) <= MAX_ITEMS:
            raise FleetError(f"items must be between 1 and {MAX_ITEMS}")
        if any(not isinstance(item, WorkItem) for item in work):
            raise FleetError("items must be WorkItem values")
        if len({item.key for item in work}) != len(work):
            raise FleetError("duplicate work item")
        if isinstance(command, dict):
            if set(command) != {item.key for item in work}:
                raise FleetError("one command is required for every work item")
            for value in command.values():
                _bounded_command(value)
        else:
            _bounded_command(command)
        if (not isinstance(timeout, (int, float)) or isinstance(timeout, bool)
                or not 0 < float(timeout) <= MAX_TIMEOUT_SECONDS):
            raise FleetError("invalid timeout")
        if evidence_scope not in {"local_process", "device"}:
            raise FleetError("invalid evidence scope")
        self.prewarm(max(prewarm, min(self.workers, len(work))))
        pending = {item.key: item for item in work}
        succeeded: set[str] = set()
        results: list[dict] = []
        reserved_locks: set[str] = set()
        active = {}
        executor = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="ashnazg-fleet")
        try:
            while pending or active:
                while pending and len(active) < self.workers:
                    selected = self.select(
                        pending.values(), succeeded,
                        set(self.broker.held_locks).union(reserved_locks),
                    )
                    if selected is None:
                        break
                    try:
                        context = self._available_context()
                    except FleetError:
                        # Remaining slots are busy or still own an unreaped group.
                        break
                    pending.pop(selected.key)
                    context.claim()
                    reserved_locks.update(selected.locks)
                    selected_command = command[selected.key] if isinstance(command, dict) else command
                    selected_serial = (device_serials or {}).get(selected.key)
                    try:
                        future = executor.submit(
                            context.run, selected, selected_command, timeout,
                            _claimed=True, evidence_scope=evidence_scope,
                            device_serial=selected_serial,
                        )
                    except Exception:
                        reserved_locks.difference_update(selected.locks)
                        context._release_claim()
                        raise
                    active[future] = (selected, selected.locks)
                if not active:
                    for item in pending.values():
                        results.append(self._blocked_result(item, "dependency_or_lock_blocked"))
                    pending.clear()
                    break
                done, _ = wait(tuple(active), return_when=FIRST_COMPLETED)
                for future in done:
                    item, item_locks = active.pop(future)
                    reserved_locks.difference_update(item_locks)
                    try:
                        row = future.result()
                    except Exception as exc:
                        row = self._blocked_result(item, f"worker_exception:{type(exc).__name__}")
                    results.append(row)
                    if row.get("status") == "passed":
                        succeeded.add(item.key)
        finally:
            executor.shutdown(wait=True, cancel_futures=False)
        return sorted(results, key=lambda row: row.get("item", ""))

    def _blocked_result(self, item: WorkItem, reason: str) -> dict:
        now = time.monotonic_ns()
        return {
            "schema": 1, "run_id": self.run_id, "worker_id": None, "lease_id": None,
            "workspace": None, "port": None, "item": item.key, "status": "blocked",
            "returncode": None, "timed_out": False, "started_ns": now, "finished_ns": now,
            "stdout_sha256": hashlib.sha256(b"").hexdigest(),
            "stderr_sha256": hashlib.sha256(reason.encode()).hexdigest(),
            "stdout_bytes": 0, "stderr_bytes": len(reason.encode()),
            "output_truncated": False, "cleanup": True,
            "evidence_scope": "local_process", "device_evidence": False,
            "device_evidence_records": [],
        }

    def active_processes(self) -> int:
        return sum(context.process is not None for context in self._contexts)

    def close(self) -> bool:
        if self._closed:
            return True
        clean = True
        for context in list(self._contexts):
            clean = context.close() and clean
        self._contexts.clear()
        self._closed = True
        if self._owned_root:
            try:
                self.root.rmdir()
            except OSError:
                clean = False
        return clean

    def __enter__(self) -> "FleetCoordinator":
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def run_local(command: Sequence[str], *, workers: int = 1, items: int = 1,
              prewarm: int = 0, timeout: float = 30.0,
              workspace: Path | None = None,
              work_items: Iterable[WorkItem] | None = None) -> dict:
    """Run bounded local processes and return device-evidence-separated data."""

    if work_items is None:
        if type(items) is not int or not 1 <= items <= MAX_ITEMS:
            raise FleetError(f"items must be between 1 and {MAX_ITEMS}")
        work_items = [WorkItem(f"item-{index + 1}", estimate_ms=index + 1)
                      for index in range(items)]
    work = list(work_items)
    command = _resolve_local_command(command)
    started_ns = time.monotonic_ns()
    coordinator = FleetCoordinator(workspace=workspace, workers=workers)
    try:
        rows = coordinator.run(work, command, timeout, prewarm=prewarm)
        status = "passed" if rows and all(row.get("status") == "passed" for row in rows) else "failed"
        clean = coordinator.close() and all(row.get("cleanup") is True for row in rows)
        if not clean:
            status = "failed"
    except BaseException:
        coordinator.close()
        raise
    finished_ns = time.monotonic_ns()
    return {
        "schema": 1, "run_id": coordinator.run_id, "status": status,
        "started_ns": started_ns, "finished_ns": finished_ns,
        "workers": workers, "items": len(work), "results": rows,
        "pressure": coordinator.pressure(), "cleanup": clean,
        "evidence_scope": "local_process", "device_evidence": False,
        "device_evidence_records": [],
    }


_SERIAL = re.compile(r"emulator-[1-9][0-9]{3,4}\Z")
_MOBILE_CONTEXT_ENV = (
    "HOME", "ANDROID_HOME", "ANDROID_SDK_ROOT", "ANDROID_USER_HOME",
    "ANDROID_EMULATOR_HOME", "ADB_SERVER_SOCKET", "ADB_SERVER_PORT",
    "ADB_VENDOR_KEYS", "PATH", "LANG", "LC_ALL", "RUST_LOG", "CI", "ASHNAZG_KEEP_INTERACTIVE",
)


def _regular_path(value: Path, label: str, *, directory: bool = False) -> Path:
    path = Path(value)
    if path.is_symlink() and label != "binary":
        raise FleetError(f"{label} must exist and must not be a symlink")
    if path.is_symlink():
        path = path.resolve()
    if not path.exists():
        raise FleetError(f"{label} must exist and must not be a symlink")
    if directory and not path.is_dir():
        raise FleetError(f"{label} must be a directory")
    if not directory and (not path.is_file() or not os.access(path, os.X_OK if label == "binary" else os.R_OK)):
        raise FleetError(f"{label} must be a readable regular file")
    return path.resolve()


def _fresh_output_path(value: Path) -> Path:
    """Validate a new suite-output path without requiring the repo parent 0700."""

    output = Path(value)
    if output.name in {"", ".", ".."} or output.is_symlink() or output.exists():
        raise FleetError("suite output directory must be fresh")
    parent = output.parent.resolve()
    if parent == Path("/") or parent.is_symlink() or not parent.is_dir():
        raise FleetError("suite output parent must be a regular directory")
    if hasattr(os, "getuid") and parent.stat().st_uid not in {os.getuid(), 0}:
        raise FleetError("suite output parent is not owned by this user")
    return (parent / output.name).resolve()


def build_mobile_command(binary: Path, suite: Path, serials: Sequence[str], agent: Path,
                         fixture: Path, output: Path, *, api: int = 35,
                         abi: str = "x86_64") -> list[str]:
    """Build one exact opted-in Android suite command for dedicated devices."""

    serials = [str(serial) for serial in serials]
    if not serials or any(not _SERIAL.fullmatch(serial) for serial in serials):
        raise FleetError("serial must be a dedicated emulator identifier")
    if len(set(serials)) != len(serials) or len(serials) > MAX_WORKERS:
        raise FleetError("serials must be distinct and bounded")
    if type(api) is not int or api < 34 or abi not in {"x86", "x86_64", "arm64-v8a", "armeabi-v7a"}:
        raise FleetError("invalid Android API/ABI")
    command = [
        str(_regular_path(binary, "binary")), "test", str(_regular_path(suite, "suite", directory=True)),
        "--execute", "--workers", str(len(serials)), "--split",
    ]
    for serial in serials:
        command += ["--serial", serial]
    command += [
        "--output", str(Path(output).resolve()), "--agent", str(_regular_path(agent, "agent")),
        "--fixture", str(_regular_path(fixture, "fixture")), "--api", str(api), "--abi", abi,
    ]
    return command


def _verify_suite_output(output: Path, identity: dict, serials: list[str]) -> dict:
    """Verify against the run ID and digest reported by the suite process."""

    from scripts.suite_evidence import verify
    from scripts.suite_io import decode, read
    verdict = verify(output, identity["run_id"], identity["manifest_sha256"])
    if verdict["status"] != "passed":
        return verdict
    # suite_cli constructs AndroidWorker objects in serial order. The runner
    # names them w0, w1, ... and can leave some slots unused in split mode.
    slots = {f"w{i}": serial for i, serial in enumerate(serials)}
    used = set()
    for index in range(verdict["expected"]):
        assignment = decode(read(output / f"{index}.assigned"))
        if (not isinstance(assignment, dict) or
                any(assignment.get(k) != identity[k] for k in ("run_id", "manifest_sha256"))):
            raise FleetError("assignment does not belong to the verified run")
        used.add(slots[assignment["worker_id"]])
    if not used:
        raise FleetError("no assignments for verified suite")
    return dict(verdict, verified_serials=[serial for serial in serials if serial in used])


def run_mobile(binary: Path, suite: Path, serials: Sequence[str], agent: Path,
               fixture: Path, output: Path, *, workers: int | None = None,
               prewarm: int = 0, timeout: float = 300.0,
               workspace: Path | None = None, api: int = 35,
               abi: str = "x86_64") -> dict:
    """Opt-in Android execution through the existing ``ashnazg test --execute``.

    This path is never selected by the local defaults. It requires one explicit
    dedicated serial and two APKs per worker, keeps each suite output separate,
    and labels resulting receipts as device evidence. Callers remain responsible
    for obtaining/releasing the dedicated emulator or pool lease; this function
    never discovers or steals a device.
    """

    serials = list(serials)
    if not serials or len(serials) > MAX_WORKERS or len(set(serials)) != len(serials):
        raise FleetError("one through eight distinct dedicated serials are required")
    if any(not _SERIAL.fullmatch(serial) for serial in serials):
        raise FleetError("serial must be a dedicated emulator identifier")
    if workers is None:
        workers = len(serials)
    if workers != len(serials):
        raise FleetError("workers must equal the number of dedicated serials")
    binary = _regular_path(binary, "binary")
    suite = _regular_path(suite, "suite", directory=True)
    agent = _regular_path(agent, "agent")
    fixture = _regular_path(fixture, "fixture")
    output = _fresh_output_path(Path(output))
    command = build_mobile_command(binary, suite, serials, agent, fixture, output,
                                   api=api, abi=abi)
    item = WorkItem("mobile-suite", estimate_ms=1,
                    locks=tuple(f"serial-{index}" for index in range(len(serials))))
    started_ns = time.monotonic_ns()
    coordinator = FleetCoordinator(workspace=workspace, workers=1,
                                   preserve_host_context=True)
    try:
        rows = coordinator.run([item], command, timeout, prewarm=min(prewarm, 1),
                              evidence_scope="device", device_serials={item.key: serials[0]})
        try:
            verdict = _verify_suite_output(output, rows[0]["suite_identity"], serials)
        except (FleetError, OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            verdict = {"status": "incomplete", "exit_code": 2,
                       "verification_error": type(exc).__name__}
        row = rows[0]
        row["suite_verdict"] = verdict
        clean = coordinator.close() and row["cleanup"] is True
        row["verified"] = bool(clean and row.get("status") == "passed"
                               and verdict.get("status") == "passed")
        row["status"] = "passed" if row["verified"] else "failed"
        row["device_evidence"] = row["verified"]
        row["device_evidence_records"] = (
            [{"serial": serial} for serial in verdict["verified_serials"]] if row["verified"] else [])
        status = row["status"]
    except BaseException:
        coordinator.close()
        raise
    return {
        "schema": 1, "run_id": coordinator.run_id, "status": status,
        "started_ns": started_ns, "finished_ns": time.monotonic_ns(),
        "workers": workers, "items": 1, "results": rows,
        "pressure": coordinator.pressure(), "cleanup": clean,
        "evidence_scope": "device", "device_evidence": bool(status == "passed"),
        "device_evidence_records": row["device_evidence_records"],
        "verified": bool(status == "passed"),
    }


def recover(root: Path) -> int:
    """Remove stale owned worker directories after an interrupted local run."""

    root = _private_directory(Path(root), create=False)
    removed = 0
    for child in list(root.iterdir()):
        if child.is_symlink() or not child.is_dir():
            continue
        marker_path = child / MARKER_NAME
        if marker_path.is_symlink() or not marker_path.is_file():
            continue
        try:
            marker = _read_json(marker_path)
        except FleetError:
            continue
        worker_id = marker.get("worker_id")
        if marker.get("schema") != 1 or not isinstance(worker_id, str) or not _IDENTIFIER.fullmatch(worker_id):
            continue
        run_id = marker.get("run_id")
        if (not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id)
                or child.name != f"{run_id}-{worker_id}"):
            continue
        owner_pid = marker.get("owner_pid")
        if type(owner_pid) is not int or (owner_pid > 0 and _pid_alive(owner_pid)):
            continue
        process_pid = marker.get("process_pid")
        if type(process_pid) is int and process_pid > 0 and _pid_alive(process_pid):
            # Recovery never signals a PID from an editable marker. A live or
            # unverifiable process leaves its directory for an operator.
            continue
        try:
            shutil.rmtree(child)
            removed += 1
        except OSError:
            continue
    return removed


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m scripts.workflows")
    parser.add_argument("verb", choices=("fleet", "spawn"))
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--items", type=int, default=1)
    parser.add_argument("--prewarm", type=int, default=0)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--backend", default="local-process")
    parser.add_argument("--recover", action="store_true")
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--suite", type=Path)
    parser.add_argument("--serial", action="append", default=[])
    parser.add_argument("--agent", type=Path)
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--api", type=int, default=35)
    parser.add_argument("--abi", default="x86_64")
    # REMAINDER keeps worker-specific options (for example --sleep-ms) out of
    # the fleet parser. Fleet flags must precede --command.
    parser.add_argument("--command", nargs=argparse.REMAINDER)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point; return 0 success, 1 run failure, 2 invalid request."""

    values = list(sys.argv[1:] if argv is None else argv)
    try:
        parser = _parser()
        args = parser.parse_args(values)
        if args.recover:
            if args.workspace is None:
                raise FleetError("--workspace is required with --recover")
            print(json.dumps({"schema": 1, "recovered": recover(args.workspace)}, sort_keys=True))
            return 0
        if args.backend == "mobile":
            if any(value is None for value in (args.binary, args.suite, args.agent,
                                               args.fixture, args.output)):
                raise FleetError("mobile backend requires --binary --suite --serial --agent --fixture --output")
            result = run_mobile(args.binary, args.suite, args.serial, args.agent,
                                args.fixture, args.output, workers=args.workers,
                                prewarm=args.prewarm, timeout=args.timeout,
                                workspace=args.workspace, api=args.api, abi=args.abi)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return 0 if result["status"] == "passed" and result["cleanup"] else 1
        if args.backend != "local-process":
            raise FleetError("device_backend_not_supported")
        if not args.command:
            raise FleetError("--command is required")
        workers = 1 if args.verb == "spawn" else args.workers
        items = 1 if args.verb == "spawn" else args.items
        result = run_local(args.command, workers=workers, items=items,
                           prewarm=args.prewarm, timeout=args.timeout,
                           workspace=args.workspace)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0 if result["status"] == "passed" and result["cleanup"] else 1
    except (FleetError, ValueError, OSError) as exc:
        print(json.dumps({"schema": 1, "status": "invalid", "error": str(exc)},
                         sort_keys=True), file=sys.stderr)
        return 2
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2


__all__ = [
    "FleetCoordinator", "FleetError", "LeaseBroker", "MARKER_NAME", "MAX_ITEMS",
    "MAX_WORKERS", "WorkItem", "main", "recover", "run_local",
    "build_mobile_command", "run_mobile",
]
