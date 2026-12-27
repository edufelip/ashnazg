#!/usr/bin/env python3
"""Opt-in, ownership-safe ReDroid worker pool.

The module is deliberately usable with process fakes.  The real supervisor is
only constructed when a caller supplies no ``supervisor_factory``; tests and
offline policy checks never need Docker, ADB or Binderfs.  A pool grant is an
authority-issued value in the normal path.  The local verifier below is only a
shape/expiry check; the Rust lease authority remains the source of truth.
"""

from __future__ import annotations

import contextlib
import copy
import errno
import fcntl
import hashlib
import inspect
import json
import math
import os
import re
import shutil
import stat
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

try:
    from .redroid import IMAGE_PROFILES, RedroidSupervisor, RunSignal, validate_binder_bootstrap
except ImportError:  # pragma: no cover - direct script invocation
    from redroid import IMAGE_PROFILES, RedroidSupervisor, RunSignal, validate_binder_bootstrap


MODES = frozenset(("restart", "reset", "clean", "fresh"))
POOL_STATES = frozenset(("free", "booting", "resetting", "ready", "active", "draining", "quarantined"))
PRIVATE_MODE = "private-guest-binderfs"
MAX_POOL_SIZE = 64
DEFAULT_BASE_PORT = 5555
CLONE_SCHEMA = 1
GRANT_CONSENTS = {
    "acquire": "lease_start",
    "release": "release",
    "reconnect": "same_owner_reconnect",
    "replenish": "background_replenish",
    "recover": "operator_recovery",
    "repair": "operator_repair",
    "shrink": "pressure_shrink",
    "template": "template_create",
}


class PoolError(RuntimeError):
    """A refused request or an unsafe pool transition."""


@dataclass(frozen=True)
class SlotSpec:
    slot_id: str
    run_id: str
    container_name: str
    adb_port: int
    profile: str
    image_digest: str
    binder_mode: str
    data_root: Path
    output_dir: Path
    mode: str
    session_id: str
    owner_id: str
    generation: int
    binder_bootstrap: Path | None = None
    template_digest: str | None = None
    cache_key: str | None = None
    binder_bootstrap_sha256: str | None = None


@dataclass(frozen=True)
class CloneResult:
    method: str
    source_digest: str
    destination_digest: str
    file_count: int
    bytes_copied: int


@dataclass(frozen=True)
class PoolState:
    schema: int
    size: int
    profile: str
    slots: tuple[dict, ...]
    template: dict | None = None

    @classmethod
    def from_dict(cls, value: dict) -> "PoolState":
        if not isinstance(value, dict) or value.get("schema") != 1:
            raise PoolError("pool state schema is invalid")
        return cls(int(value["schema"]), int(value["size"]), str(value["profile"]),
                   tuple(copy.deepcopy(value.get("slots", []))), copy.deepcopy(value.get("template")))


def _atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    try:
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _process_start_identity(pid: int) -> str:
    try:
        # The command name is parenthesized and may itself contain spaces.
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rpartition(")")[2].split()
        return fields[19]
    except (OSError, IndexError):
        return "unavailable"


def _tree_digest(root: Path) -> tuple[str, int, int]:
    """Hash a private regular-file tree without following links."""
    if not root.is_dir() or root.is_symlink():
        raise PoolError(f"tree is not a private directory: {root}")
    digest = hashlib.sha256()
    count = 0
    total = 0
    for current, directories, files in os.walk(root, topdown=True, followlinks=False):
        current_path = Path(current)
        # os.walk descends in this order; without it the digest follows the
        # order the filesystem happens to list directories in.
        directories.sort()
        for name in directories:
            path = current_path / name
            if path.is_symlink():
                raise PoolError(f"tree contains a symlink: {path}")
            if not path.is_dir():
                raise PoolError(f"tree contains a non-directory: {path}")
        for name in sorted(files):
            path = current_path / name
            if path.is_symlink() or not path.is_file():
                raise PoolError(f"tree contains a non-regular file: {path}")
            relative = path.relative_to(root).as_posix().encode()
            content = path.read_bytes()
            digest.update(relative + b"\0" + hashlib.sha256(content).digest())
            count += 1
            total += len(content)
    return digest.hexdigest(), count, total


def _private_directory(path: Path, *, create: bool = False) -> Path:
    path = Path(path)
    if path.is_symlink():
        raise PoolError(f"private path cannot be a symlink: {path}")
    absolute = path.absolute()
    cursor = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        cursor /= part
        if cursor.is_symlink():
            raise PoolError(f"private path contains a symlink component: {cursor}")
    if create:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        info = path.lstat()
    except OSError as exc:
        raise PoolError(f"private path is unavailable: {path}") from exc
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PoolError(f"private path must be an owned 0700 directory: {path}")
    return path.resolve()


def _opaque(value: object, field: str) -> str:
    if (not isinstance(value, str) or not value or "\x00" in value or len(value) > 256
            or "/" in value or "\\" in value or ".." in value):
        raise PoolError(f"{field} must be an opaque nonempty string")
    return value


def _path_below(root: Path, candidate: Path, field: str) -> Path:
    """Return a path only when it remains below the private pool root."""
    try:
        root_resolved = Path(root).resolve()
        lexical = Path(candidate).absolute().relative_to(root_resolved)
        candidate_resolved = Path(candidate).resolve(strict=False)
        candidate_resolved.relative_to(root_resolved)
        cursor = root_resolved
        for part in lexical.parts:
            cursor /= part
            if cursor.is_symlink():
                raise PoolError(f"{field} contains a symlink component")
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        if isinstance(exc, PoolError):
            raise
        raise PoolError(f"{field} is outside the private pool root") from exc
    return candidate_resolved


def validate_request(session_id: str, owner_id: str, generation: int, mode: str) -> None:
    _opaque(session_id, "session_id")
    _opaque(owner_id, "owner_id")
    if type(generation) is not int or generation < 1:
        raise PoolError("generation must be a positive integer")
    if mode not in MODES:
        raise PoolError("mode must be restart, reset, clean or fresh")


_validate_request = validate_request


def artifact_key(app_sha: str, package: str, version_code: int, assets, profile: str,
                 image_digest: str, source_sha: str, *, agent_sha: str | None = None,
                 fixture_sha: str | None = None) -> str:
    """Return a versioned content key; paths and mtimes never participate."""
    payload = {
        "schema": 1,
        "app_sha256": app_sha,
        "package": package,
        "version_code": version_code,
        "assets": list(assets),
        "profile": profile,
        "image_digest": image_digest,
        "source_sha": source_sha,
    }
    if agent_sha is not None:
        payload["agent_sha256"] = agent_sha
    if fixture_sha is not None:
        payload["fixture_sha256"] = fixture_sha
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _validate_grant_expiry(grant: dict, now: float) -> None:
    """Require both compatibility and millisecond expiry when supplied by Rust."""
    expiry = grant.get("expires_at")
    try:
        if isinstance(expiry, bool) or not math.isfinite(float(expiry)):
            raise ValueError
        if float(expiry) <= now:
            raise PoolError("pool authority grant has expired")
        expiry_ms = grant.get("expires_at_unix_ms")
        if expiry_ms is not None:
            if isinstance(expiry_ms, bool) or not math.isfinite(float(expiry_ms)):
                raise ValueError
            if float(expiry_ms) <= now * 1000.0:
                raise PoolError("pool authority grant has expired")
    except PoolError:
        raise
    except (TypeError, ValueError) as exc:
        raise PoolError("pool authority grant expiry is invalid") from exc


class CloneEngine:
    """Use reflink/snapshot when supplied, otherwise perform a bounded copy."""

    def __init__(self, pool_root: Path | None = None, *, reflink: Callable | None = None,
                 snapshot: Callable | None = None, max_files: int = 200_000,
                 max_bytes: int = 8 * 1024 * 1024 * 1024, copier: Callable | None = None):
        self.pool_root = _private_directory(pool_root, create=True) if pool_root else None
        self.reflink = reflink
        self.snapshot = snapshot
        self.copier = copier
        if type(max_files) is not int or max_files < 1 or type(max_bytes) is not int or max_bytes < 1:
            raise PoolError("clone limits must be positive integers")
        self.max_files = max_files
        self.max_bytes = max_bytes

    def _below_root(self, path: Path, *, destination: bool = False) -> Path:
        path = Path(path)
        if path.is_symlink():
            raise PoolError(f"clone path cannot be a symlink: {path}")
        resolved = path.resolve(strict=False)
        if self.pool_root is not None:
            try:
                lexical = path.absolute().relative_to(self.pool_root)
                resolved.relative_to(self.pool_root)
            except ValueError as exc:
                raise PoolError("clone path escapes the pool root") from exc
            cursor = self.pool_root
            for part in lexical.parts:
                cursor /= part
                if cursor.is_symlink():
                    raise PoolError(f"clone path contains a symlink component: {cursor}")
        if not destination and not path.is_dir():
            raise PoolError(f"clone source is not a directory: {path}")
        if path.exists() and not path.is_dir():
            raise PoolError(f"clone destination is not a directory: {path}")
        if path.exists() and path.is_symlink():
            raise PoolError(f"clone destination is a symlink: {path}")
        # The pool root and each published source/destination root are private
        # ownership boundaries.  Files below those roots may retain their
        # guest-provided mode bits, but the directory holding them may not be
        # traversable by another user.
        if path.exists():
            _private_directory(path)
        return path

    def _full_copy(self, source: Path, destination: Path) -> tuple[int, int]:
        if destination.exists():
            raise PoolError(f"clone destination already exists: {destination}")
        destination.mkdir(mode=0o700, parents=False)
        count = total = 0
        source_dev = source.stat().st_dev
        try:
            for current, directories, files in os.walk(source, topdown=True, followlinks=False):
                current_path = Path(current)
                relative_dir = current_path.relative_to(source)
                target_dir = destination / relative_dir
                for name in sorted(directories):
                    path = current_path / name
                    if path.is_symlink() or not path.is_dir():
                        raise PoolError(f"clone source contains an unsafe directory: {path}")
                    (target_dir / name).mkdir(mode=0o700)
                for name in sorted(files):
                    path = current_path / name
                    if path.is_symlink() or not path.is_file():
                        raise PoolError(f"clone source contains an unsafe file: {path}")
                    info = path.stat()
                    if info.st_dev != source_dev:
                        raise PoolError("clone source crosses a filesystem boundary")
                    if getattr(info, "st_blocks", 0) * 512 < info.st_size:
                        raise PoolError(f"clone source contains an unsupported sparse file: {path}")
                    count += 1
                    total += info.st_size
                    if count > self.max_files or total > self.max_bytes:
                        raise PoolError("clone exceeds bounded file or byte limit")
                    target = target_dir / name
                    shutil.copy2(path, target, follow_symlinks=False)
                    fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
            for current, directories, _ in os.walk(destination, topdown=False):
                fd = os.open(current, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            return count, total
        except BaseException:
            # Keep a marker for repair/audit; never expose this path as a slot.
            try:
                _atomic_json(destination / ".clone-incomplete.json", {"schema": CLONE_SCHEMA,
                                                                        "state": "clone-incomplete"})
            except OSError:
                pass
            raise

    @staticmethod
    def _discard_tree(path: Path) -> None:
        """Remove only a just-created, symlink-free clone destination."""
        if not path.exists():
            return
        if path.is_symlink() or not path.is_dir():
            raise PoolError("clone destination became unsafe during cleanup")
        for current, directories, files in os.walk(path, topdown=False, followlinks=False):
            current_path = Path(current)
            for name in files:
                child = current_path / name
                if child.is_symlink() or not child.is_file():
                    raise PoolError("clone destination contains an unsafe entry")
                child.unlink()
            for name in directories:
                child = current_path / name
                if child.is_symlink() or not child.is_dir():
                    raise PoolError("clone destination contains an unsafe directory")
                child.rmdir()
        path.rmdir()

    def _reflink_tree(self, source: Path, destination: Path) -> bool:
        """Attempt per-file FICLONE; return false when this filesystem rejects it."""
        ficlone = 0x40049409  # Linux FS_IOC_FICLONE
        destination.mkdir(mode=0o700, parents=False)
        try:
            for current, directories, files in os.walk(source, topdown=True, followlinks=False):
                current_path = Path(current)
                target_dir = destination / current_path.relative_to(source)
                for name in sorted(directories):
                    path = current_path / name
                    if path.is_symlink() or not path.is_dir():
                        raise PoolError(f"clone source contains an unsafe directory: {path}")
                    (target_dir / name).mkdir(mode=0o700)
                for name in sorted(files):
                    path = current_path / name
                    if path.is_symlink() or not path.is_file():
                        raise PoolError(f"clone source contains an unsafe file: {path}")
                    target = target_dir / name
                    source_fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
                    target_fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                        | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                    try:
                        try:
                            fcntl.ioctl(target_fd, ficlone, source_fd)
                        except OSError as exc:
                            if exc.errno in (errno.EXDEV, errno.EOPNOTSUPP, errno.ENOTTY,
                                             errno.EINVAL, errno.ENOSYS):
                                return False
                            raise
                        os.fchmod(target_fd, stat.S_IMODE(path.stat().st_mode))
                        os.fsync(target_fd)
                    finally:
                        os.close(target_fd)
                        os.close(source_fd)
            for current, _, _ in os.walk(destination, topdown=False):
                fd = os.open(current, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            return True
        except OSError:
            raise

    def _validate_source_files(self, source: Path) -> tuple[int, int]:
        """Measure the source once and reject files this bounded clone cannot copy."""
        count = total = 0
        source_dev = source.stat().st_dev
        for current, directories, files in os.walk(source, topdown=True, followlinks=False):
            current_path = Path(current)
            for name in sorted(directories):
                path = current_path / name
                if path.is_symlink() or not path.is_dir():
                    raise PoolError(f"clone source contains an unsafe directory: {path}")
            for name in sorted(files):
                path = current_path / name
                if path.is_symlink() or not path.is_file():
                    raise PoolError(f"clone source contains an unsafe file: {path}")
                info = path.stat()
                if info.st_dev != source_dev:
                    raise PoolError("clone source crosses a filesystem boundary")
                if getattr(info, "st_blocks", 0) * 512 < info.st_size:
                    raise PoolError(f"clone source contains an unsupported sparse file: {path}")
                count += 1
                total += info.st_size
                if count > self.max_files or total > self.max_bytes:
                    raise PoolError("clone exceeds bounded file or byte limit")
        return count, total

    def clone(self, source: Path, destination: Path) -> CloneResult:
        source = self._below_root(Path(source))
        destination = self._below_root(Path(destination), destination=True)
        if destination.exists():
            raise PoolError(f"clone destination already exists: {destination}")
        source_count, source_bytes = self._validate_source_files(source)
        before, _, _ = _tree_digest(source)
        method = None
        count = total = 0
        try:
            reflink = self.reflink if self.reflink is not None else self._reflink_tree
            for candidate, name in ((reflink, "reflink"), (self.snapshot, "snapshot")):
                if candidate is None:
                    continue
                try:
                    accepted = candidate(source, destination)
                except (OSError, RuntimeError):
                    accepted = False
                if accepted:
                    method = name
                    break
                if destination.exists():
                    self._discard_tree(destination)
            if method is None:
                if self.copier is not None:
                    self.copier(source, destination)
                    count, total = _tree_digest(destination)[1:]
                    if count != source_count or total != source_bytes:
                        raise PoolError("clone file count or byte accounting does not match template")
                    if count > self.max_files or total > self.max_bytes:
                        raise PoolError("clone exceeds bounded file or byte limit")
                else:
                    count, total = self._full_copy(source, destination)
                method = "copy"
            elif not destination.exists():
                # Test backends may only report capability.  Keep the selected
                # method in the receipt while using the same bounded copy to
                # materialize a deterministic fixture.
                count, total = self._full_copy(source, destination)
            if not destination.exists() or destination.is_symlink():
                raise PoolError("clone backend did not publish a private destination")
            _private_directory(destination)
            after_source, _, _ = _tree_digest(source)
            if after_source != before:
                raise PoolError("template changed during clone")
            after_destination, count2, total2 = _tree_digest(destination)
            if method != "copy":
                count, total = count2, total2
            if count2 != source_count or total2 != source_bytes:
                raise PoolError("clone file count or byte accounting does not match template")
            if count2 > self.max_files or total2 > self.max_bytes:
                raise PoolError("clone exceeds bounded file or byte limit")
            if after_destination != before:
                raise PoolError("clone digest does not match template")
            return CloneResult(method, before, after_destination, count, total)
        except BaseException as exc:
            # Every failed materialization remains inspectable and can never
            # be mistaken for a ready slot.  The pool manager may subsequently
            # move this bounded destination into its quarantine tree.
            if destination.exists() and not destination.is_symlink() and destination.is_dir():
                try:
                    _atomic_json(destination / ".clone-incomplete.json",
                                 {"schema": CLONE_SCHEMA, "state": "clone-incomplete"})
                except OSError:
                    pass
            if isinstance(exc, PoolError):
                raise
            raise PoolError(f"clone failed: {exc}") from exc


class PressureMonitor:
    """Read pressure sources without treating missing data as a healthy host."""

    def __init__(self, *, memory_psi: Callable[[], str | None] | None = None,
                 memory_events: Callable[[], str | None] | None = None,
                 battery: Callable[[], dict | None] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 psi_path: Path = Path("/proc/pressure/memory"),
                 events_path: Path | None = None,
                 proc_cgroup_path: Path = Path("/proc/self/cgroup"),
                 cgroup_mount: Path = Path("/sys/fs/cgroup")):
        self._memory_psi = memory_psi or (lambda: psi_path.read_text(encoding="utf-8"))
        self.events_path = (Path(events_path) if events_path is not None
                            else self._resolve_cgroup_events_path(proc_cgroup_path, cgroup_mount))
        self._memory_events = memory_events or self._read_memory_events
        self._battery = battery or self._read_battery
        self.clock = clock
        self._high_since: float | None = None
        self._last_events: dict[str, int] | None = None

    @staticmethod
    def _resolve_cgroup_events_path(proc_cgroup_path: Path, cgroup_mount: Path) -> Path | None:
        """Resolve this process's cgroup-v2 memory.events without using a sibling cgroup."""
        try:
            lines = Path(proc_cgroup_path).read_text(encoding="utf-8").splitlines()
            mount = Path(cgroup_mount).resolve()
        except (OSError, RuntimeError):
            return None
        for line in lines:
            fields = line.split(":", 2)
            if len(fields) != 3 or fields[0] != "0":
                continue
            relative = fields[2]
            if not relative.startswith("/"):
                return None
            try:
                cgroup = (mount / relative.lstrip("/")).resolve()
                cgroup.relative_to(mount)
            except (OSError, RuntimeError, ValueError):
                return None
            return cgroup / "memory.events"
        return None

    def _read_memory_events(self) -> str | None:
        if self.events_path is None:
            return None
        return self.events_path.read_text(encoding="utf-8")

    def _read_battery(self) -> dict | None:
        root = Path("/sys/class/power_supply")
        try:
            for status_path in root.glob("*/status"):
                capacity_path = status_path.parent / "capacity"
                status = status_path.read_text(encoding="utf-8").strip()
                capacity = int(capacity_path.read_text(encoding="utf-8").strip())
                return {"status": status, "capacity": capacity}
        except (OSError, ValueError):
            return None
        return None

    @staticmethod
    def _events(raw: str | None) -> dict[str, int] | None:
        if not isinstance(raw, str):
            return None
        result = {}
        try:
            for line in raw.splitlines():
                name, value = line.split()
                if not name or name in result:
                    return None
                parsed = int(value)
                if parsed < 0:
                    return None
                result[name] = parsed
        except (ValueError, TypeError):
            return None
        return result if result else None

    def sample(self) -> dict:
        now = self.clock()
        reasons = []
        known = False
        pressure = False
        try:
            raw = self._memory_psi()
            match = re.search(r"(?m)^some\s+avg10=([0-9]+(?:\.[0-9]+)?)(?:\s+avg60=([0-9]+(?:\.[0-9]+)?))?",
                              raw or "")
            if match:
                known = True
                if float(match.group(1)) >= 10.0:
                    if self._high_since is None:
                        self._high_since = now
                    # The kernel's one-minute average already proves sustained
                    # pressure, so a one-shot process can decide from one sample.
                    if now - self._high_since >= 30.0 or float(match.group(2) or 0) >= 10.0:
                        pressure = True
                        reasons.append("memory_psi")
                else:
                    self._high_since = None
            else:
                self._high_since = None
        except (OSError, TypeError, ValueError):
            self._high_since = None

        try:
            events = self._events(self._memory_events())
        except (OSError, TypeError, ValueError):
            events = None
        if events is not None:
            known = True
            if self._last_events is not None:
                if any(events.get(key, 0) > self._last_events.get(key, 0)
                       for key in ("oom", "oom_kill")):
                    pressure = True
                    reasons.append("cgroup_oom")
            self._last_events = events

        try:
            battery = self._battery()
        except (OSError, TypeError, ValueError):
            battery = None
        battery_pressure = None
        if isinstance(battery, dict):
            status = battery.get("status")
            capacity = battery.get("capacity")
            normalized_status = status.strip().lower() if isinstance(status, str) else None
            if (normalized_status in {"charging", "discharging", "full", "not charging"}
                    and isinstance(capacity, int) and not isinstance(capacity, bool)
                    and 0 <= capacity <= 100):
                known = True
                battery_pressure = normalized_status == "discharging" and capacity <= 20
                if battery_pressure:
                    pressure = True
                    reasons.append("battery")

        if not known:
            return {"status": "pressure_unknown", "pressure": None, "battery_pressure": None,
                    "reasons": []}
        return {"status": "pressure" if pressure else "normal", "pressure": pressure,
                "battery_pressure": battery_pressure, "reasons": reasons}


class RedroidPool:
    def __init__(self, state_dir: Path, *, size: int = 1, profile: str = "android15-64only",
                 base_port: int = DEFAULT_BASE_PORT, supervisor_factory: Callable | None = None,
                 grant_verifier: Callable[[dict], bool] | None = None,
                 binder_bootstrap: Path | None = None, require_private_binder: bool = True,
                 artifact: dict | None = None, app_package: str | None = None,
                 clock: Callable[[], float] = time.time, readonly: bool = False):
        if type(size) is not int or not 1 <= size <= MAX_POOL_SIZE:
            raise PoolError("pool size must be between 1 and 64")
        if profile not in IMAGE_PROFILES:
            raise PoolError(f"unknown image profile: {profile}")
        if type(base_port) is not int or not 1 <= base_port <= 65535 - size:
            raise PoolError("base port cannot provide the configured pool size")
        self.readonly = bool(readonly)
        self.root = _private_directory(Path(state_dir), create=not self.readonly)
        self.size = size
        self.profile = profile
        self.base_port = base_port
        self.supervisor_factory = supervisor_factory
        self.grant_verifier = grant_verifier or self._default_grant_verifier
        self.binder_bootstrap = None
        if binder_bootstrap is not None:
            try:
                self.binder_bootstrap, _ = validate_binder_bootstrap(Path(binder_bootstrap), profile=profile)
            except Exception as exc:
                raise PoolError(str(exc)) from exc
        self.require_private_binder = require_private_binder
        if self.require_private_binder and self.size > 1 and self.binder_bootstrap is None:
            raise PoolError("concurrent pool slots require a private Binderfs bootstrap")
        self.artifact = artifact
        self.app_package = app_package
        self._configured_cache_key = self._artifact_cache_key(artifact)
        self.clock = clock
        self.state_path = self.root / "pool.json"
        self.lock_path = self.root / "pool.lock"
        self.quarantine = self.root / "quarantine"
        self._supervisors: dict[str, object] = {}
        if self.readonly:
            if self.state_path.is_symlink() or not self.state_path.is_file():
                raise PoolError("pool state is unavailable for read-only status")
            with self._locked() as state:
                self._validate_state(state)
        else:
            self._initialize()

    def _artifact_cache_key(self, artifact: dict | None) -> str | None:
        if artifact is None:
            return None
        if isinstance(artifact, str) and re.fullmatch(r"[0-9a-f]{64}", artifact):
            return artifact
        if not isinstance(artifact, dict):
            raise PoolError("artifact cache identity must be an object or SHA-256 key")
        required = ("app_sha", "package", "version_code", "assets", "profile", "image_digest", "source_sha")
        if not all(key in artifact for key in required):
            raise PoolError("artifact cache identity is incomplete")
        return artifact_key(artifact["app_sha"], artifact["package"], artifact["version_code"],
                            artifact["assets"], artifact["profile"], artifact["image_digest"],
                            artifact["source_sha"], agent_sha=artifact.get("agent_sha"),
                            fixture_sha=artifact.get("fixture_sha"))

    @staticmethod
    def _default_grant_verifier(grant: dict) -> bool:
        # A field in an untrusted JSON stream is not an authority proof.  The
        # lease owner must inject a verifier bound to its private channel.
        return False

    @contextlib.contextmanager
    def _locked(self) -> Iterator[dict]:
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC
        if not self.readonly:
            flags |= os.O_CREAT
        try:
            fd = os.open(self.lock_path, flags, 0o600)
        except OSError as exc:
            raise PoolError(f"pool lock is unavailable: {self.lock_path}") from exc
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            state = self._read_state()
            yield state
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _initialize(self) -> None:
        with self._lock_create():
            if self.state_path.exists() or self.state_path.is_symlink():
                if self.state_path.is_symlink():
                    raise PoolError("pool state cannot be a symlink")
                state = self._read_state()
                if state.get("size") != self.size or state.get("profile") != self.profile:
                    raise PoolError("existing pool configuration does not match request")
                return
            slots = []
            for index in range(self.size):
                slot_id = f"slot-{index:02d}"
                slots.append({"slot_id": slot_id, "state": "free", "adb_port": self.base_port + index,
                              "profile": self.profile, "binder_mode": PRIVATE_MODE,
                              "data_root": str(self.root / slot_id / "data"), "idle_since": None,
                              "session_id": None, "owner_id": None, "generation": None,
                              "run_id": None, "container_name": None, "image_digest": IMAGE_PROFILES[self.profile]["index"],
                              "template_digest": None, "cache_key": None, "binder_bootstrap_sha256": None,
                              "failure_reason": None})
            _atomic_json(self.state_path, {"schema": 1, "size": self.size, "profile": self.profile,
                                           "slots": slots, "template": None})

    @contextlib.contextmanager
    def _lock_create(self):
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _validate_state(self, state: dict) -> None:
        """Validate all persisted identities before any caller can mutate state."""
        if not isinstance(state, dict) or state.get("schema") != 1:
            raise PoolError("pool state schema is invalid")
        if state.get("size") != self.size or state.get("profile") != self.profile:
            raise PoolError("existing pool configuration does not match request")
        slots = state.get("slots")
        if not isinstance(slots, list) or len(slots) != self.size:
            raise PoolError("pool state slot count is invalid")
        seen = set()
        for index, slot in enumerate(slots):
            if not isinstance(slot, dict):
                raise PoolError("pool state contains a malformed slot")
            slot_id = _opaque(slot.get("slot_id"), "slot_id")
            expected_slot = f"slot-{index:02d}"
            if slot_id != expected_slot or slot_id in seen:
                raise PoolError("pool state contains an invalid or duplicate slot id")
            seen.add(slot_id)
            if slot.get("state") not in POOL_STATES:
                raise PoolError(f"pool state slot {slot_id} has an invalid state")
            if slot.get("profile") != self.profile:
                raise PoolError(f"pool state slot {slot_id} has an invalid profile")
            if slot.get("binder_mode") not in (PRIVATE_MODE, "explicit-single-guest"):
                raise PoolError(f"pool state slot {slot_id} has an invalid Binder mode")
            if slot.get("mode") is not None and slot.get("mode") not in MODES:
                raise PoolError(f"pool state slot {slot_id} has an invalid mode")
            port = slot.get("adb_port")
            if type(port) is not int or not 1 <= port <= 65535:
                raise PoolError(f"pool state slot {slot_id} has an invalid ADB port")
            expected_data = self.root / slot_id / "data"
            raw_data = slot.get("data_root")
            if not isinstance(raw_data, str) or Path(raw_data).is_symlink():
                raise PoolError(f"pool state slot {slot_id} has an unsafe data root")
            data_root = _path_below(self.root, Path(raw_data), "slot data root")
            if data_root != expected_data.resolve(strict=False):
                raise PoolError(f"pool state slot {slot_id} has an unexpected data root")
            run_id = slot.get("run_id")
            if run_id is not None:
                _opaque(run_id, "run_id")
                try:
                    uuid.UUID(run_id)
                except (ValueError, AttributeError, TypeError) as exc:
                    raise PoolError(f"pool state slot {slot_id} has an invalid run id") from exc
            state_name = slot.get("state")
            lease_values = (slot.get("session_id"), slot.get("owner_id"), slot.get("generation"))
            if any(value is None for value in lease_values) and any(value is not None for value in lease_values):
                raise PoolError(f"pool state slot {slot_id} has a partial lease identity")
            if state_name == "free" and any(value is not None for value in lease_values):
                raise PoolError(f"free pool state slot {slot_id} retains a lease identity")
            if state_name != "free":
                if run_id is None or not isinstance(slot.get("container_name"), str):
                    raise PoolError(f"pool state slot {slot_id} lacks a supervisor identity")
                # A replenished ready slot is deliberately warm but unleased.
                # It can be adopted by the next authenticated acquire and is
                # also the only kind of ready slot pressure shrink may evict.
                if state_name in ("active", "resetting") and any(value is None for value in lease_values):
                    raise PoolError(f"{state_name} pool state slot {slot_id} lacks a lease identity")
            for field in ("session_id", "owner_id", "container_name"):
                value = slot.get(field)
                if value is not None:
                    _opaque(value, field)
            generation = slot.get("generation")
            if generation is not None and (type(generation) is not int or generation < 1):
                raise PoolError(f"pool state slot {slot_id} has an invalid generation")
            if not isinstance(slot.get("refill", False), bool):
                raise PoolError(f"pool state slot {slot_id} has an invalid refill marker")
            reset_pid = slot.get("reset_pid")
            reset_identity = slot.get("reset_start_identity")
            if (reset_pid is None) != (reset_identity is None):
                raise PoolError(f"pool state slot {slot_id} has a partial reset owner identity")
            if reset_pid is not None:
                if (type(reset_pid) is not int or reset_pid < 1
                        or not isinstance(reset_identity, str) or not reset_identity
                        or state_name != "resetting"):
                    raise PoolError(f"pool state slot {slot_id} has an invalid reset owner identity")
            boot_pid = slot.get("boot_pid")
            boot_identity = slot.get("boot_start_identity")
            if (boot_pid is None) != (boot_identity is None):
                raise PoolError(f"pool state slot {slot_id} has a partial boot owner identity")
            if boot_pid is not None:
                if (type(boot_pid) is not int or boot_pid < 1
                        or not isinstance(boot_identity, str) or not boot_identity
                        or state_name != "booting"):
                    raise PoolError(f"pool state slot {slot_id} has an invalid boot owner identity")
            idle_since = slot.get("idle_since")
            if (idle_since is not None
                    and (isinstance(idle_since, bool) or not isinstance(idle_since, (int, float))
                         or not math.isfinite(float(idle_since)))):
                raise PoolError(f"pool state slot {slot_id} has an invalid idle timestamp")
            for field in ("image_digest", "template_digest", "cache_key", "stale_cache_key",
                          "binder_bootstrap_sha256"):
                value = slot.get(field)
                if value is not None and (not isinstance(value, str)
                                          or not re.fullmatch(r"[0-9a-f]{64}|sha256:[0-9a-f]{64}", value)):
                    raise PoolError(f"pool state slot {slot_id} has an invalid {field}")
            retired = slot.get("retired_data")
            if retired is not None:
                retired_path = _path_below(self.root, Path(retired), "retired slot data")
                if retired_path != Path(retired).resolve(strict=False):
                    raise PoolError(f"pool state slot {slot_id} has an unsafe retired data path")
        template = state.get("template")
        if template is not None:
            if not isinstance(template, dict):
                raise PoolError("pool template state is malformed")
            manifest = template.get("manifest")
            if not isinstance(manifest, str) or Path(manifest).is_symlink():
                raise PoolError("pool template manifest path is unsafe")
            expected_manifest = (self.root / "template" / "manifest.json").resolve(strict=False)
            if _path_below(self.root, Path(manifest), "pool template manifest") != expected_manifest:
                raise PoolError("pool template manifest is outside the private root")
            if template.get("state") != "stopped-clean" or template.get("profile") != self.profile:
                raise PoolError("pool template state is incompatible")
            digest = template.get("digest")
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise PoolError("pool template state digest is invalid")
        replenisher = state.get("replenisher")
        if replenisher is not None:
            if not isinstance(replenisher, dict):
                raise PoolError("replenisher state is malformed")
            pid = replenisher.get("pid")
            owner_start_identity = replenisher.get("owner_start_identity")
            heartbeat = replenisher.get("heartbeat")
            if (type(pid) is not int or pid < 1
                    or not isinstance(owner_start_identity, str) or not owner_start_identity
                    or isinstance(heartbeat, bool) or not isinstance(heartbeat, (int, float))
                    or not math.isfinite(float(heartbeat))
                    or not isinstance(replenisher.get("active"), bool)):
                raise PoolError("replenisher state identity is invalid")
            lease = [replenisher.get(field) for field in ("session_id", "owner_id", "generation")]
            if any(value is not None for value in lease):
                if type(lease[2]) is not int or lease[2] < 1:
                    raise PoolError("replenisher state lease is invalid")
                _opaque(lease[0], "session_id")
                _opaque(lease[1], "owner_id")

    def _read_state(self) -> dict:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PoolError(f"pool state is unreadable: {exc}") from exc
        self._validate_state(state)
        return state

    def _write_state(self, state: dict) -> None:
        for slot in state["slots"]:
            if slot.get("state") != "booting":
                slot.pop("boot_pid", None)
                slot.pop("boot_start_identity", None)
        self._validate_state(state)
        _atomic_json(self.state_path, state)

    def _verify_grant(self, grant: dict, operation: str, *, session_id: str | None = None,
                      owner_id: str | None = None, generation: int | None = None,
                      mode: str | None = None) -> None:
        if not isinstance(grant, dict) or not self.grant_verifier(grant):
            raise PoolError("pool authority grant was not verified")
        grant_operation = grant.get("operation")
        if grant_operation != operation:
            raise PoolError("pool authority grant operation does not match request")
        expected_consent = GRANT_CONSENTS.get(operation)
        if expected_consent is not None and grant.get("consent") != expected_consent:
            raise PoolError("pool authority grant consent does not match request")
        _validate_grant_expiry(grant, self.clock())
        for field, value in (("session_id", session_id), ("owner_id", owner_id),
                             ("generation", generation), ("mode", mode)):
            if value is not None and field in grant and grant[field] != value:
                raise PoolError(f"pool authority grant {field} does not match request")
        if grant.get("backend") != "redroid":
            raise PoolError("pool authority grant backend is not redroid")

    def _template(self, state: dict) -> dict | None:
        template = state.get("template")
        if not isinstance(template, dict):
            return None
        manifest = Path(template.get("manifest", ""))
        expected_manifest = self.root / "template" / "manifest.json"
        if _path_below(self.root, manifest, "pool template manifest") != expected_manifest.resolve(strict=False):
            raise PoolError("pool template manifest is outside the private root")
        if manifest.is_symlink() or not manifest.is_file():
            raise PoolError("pool template manifest is missing or unsafe")
        try:
            document = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PoolError("pool template manifest is unreadable") from exc
        if (document.get("schema") != 1 or document.get("state") != "stopped-clean"
                or document.get("profile") != self.profile
                or document.get("image_digest") != IMAGE_PROFILES[self.profile]["index"]):
            raise PoolError("pool template is not a compatible stopped-clean snapshot")
        if (self._configured_cache_key is not None
                and document.get("cache_key") != self._configured_cache_key):
            raise PoolError("pool template cache identity is stale")
        data = Path(document.get("data_root", ""))
        expected_data = self.root / "template" / "data"
        if (_path_below(self.root, data, "pool template data") != expected_data.resolve(strict=False)
                or data.is_symlink() or not data.is_dir()):
            raise PoolError("pool template data is missing or unsafe")
        actual_digest, actual_count, actual_bytes = _tree_digest(data)
        if (document.get("data_digest") != actual_digest
                or document.get("file_count") != actual_count
                or document.get("bytes") != actual_bytes
                or template.get("digest") != actual_digest):
            raise PoolError("pool template data digest does not match its manifest")
        expected_source = self.artifact.get("source_sha") if isinstance(self.artifact, dict) else None
        if expected_source is not None and document.get("source_sha") != expected_source:
            raise PoolError("pool template source identity does not match the requested artifact")
        return {"manifest": manifest, "document": document, "data": data}

    def _slot_spec(self, slot: dict, *, session_id: str, owner_id: str, generation: int,
                   mode: str) -> SlotSpec:
        slot_id = _opaque(slot["slot_id"], "slot_id")
        run_id = slot.get("run_id") or str(uuid.uuid4())
        output_dir = self.root / slot_id
        data_root = output_dir / "data"
        binder = self.binder_bootstrap
        if self.require_private_binder and self.supervisor_factory is None:
            if binder is None:
                raise PoolError("private Binderfs bootstrap is required for pooled slots")
            if binder.is_symlink() or not binder.is_file() or not os.access(binder, os.X_OK):
                raise PoolError("private Binder bootstrap must be a regular executable")
        if binder is not None and (binder.is_symlink() or not binder.is_file() or not os.access(binder, os.X_OK)):
            raise PoolError("private Binder bootstrap must be a regular executable")
        bootstrap_sha = None
        if binder is not None:
            try:
                bootstrap_sha = hashlib.sha256(binder.read_bytes()).hexdigest()
            except OSError as exc:
                raise PoolError("private Binder bootstrap could not be hashed") from exc
        return SlotSpec(slot_id, run_id, f"ashnazg-redroid-{run_id}", int(slot["adb_port"]),
                        self.profile, IMAGE_PROFILES[self.profile]["index"],
                        PRIVATE_MODE if self.require_private_binder else "explicit-single-guest",
                        data_root, output_dir, mode, session_id, owner_id, generation, binder,
                        slot.get("template_digest"), slot.get("cache_key"), bootstrap_sha)

    def _prepare_data(self, spec: SlotSpec, mode: str, state: dict) -> str | None:
        spec.output_dir.mkdir(mode=0o700, exist_ok=True)
        if spec.output_dir.is_symlink():
            raise PoolError("slot output directory cannot be a symlink")
        if mode == "clean":
            with self._locked() as current_state:
                template = self._template(current_state)
                if template:
                    try:
                        clone = CloneEngine(self.root).clone(template["data"], spec.data_root)
                    except BaseException:
                        if spec.data_root.exists() and not spec.data_root.is_symlink():
                            destination = self.quarantine / f"clone-incomplete-{spec.slot_id}-{spec.run_id}"
                            destination.parent.mkdir(mode=0o700, exist_ok=True)
                            spec.data_root.replace(destination)
                        raise
                    return clone.source_digest
                # The fake factory is an explicit offline seam. A live pool may only
                # serve a verified stopped-clean template.
                if self.supervisor_factory is None:
                    raise PoolError("clean acquire requires a stopped-clean template")
                spec.data_root.mkdir(mode=0o700, exist_ok=False)
                return None
        if mode == "fresh":
            if spec.data_root.exists() or spec.data_root.is_symlink():
                raise PoolError("fresh acquire found an existing data root")
            spec.data_root.mkdir(mode=0o700, exist_ok=False)
            return None
        if not spec.data_root.is_dir() or spec.data_root.is_symlink():
            raise PoolError(f"{mode} requires an existing private data root")
        return None

    @staticmethod
    def _call(method, *args):
        try:
            parameters = inspect.signature(method).parameters
        except (TypeError, ValueError):
            parameters = {"arg": object()}
        if len(parameters) == 0:
            return method()
        return method(*args)

    def _supervisor(self, spec: SlotSpec, *, existing: bool = False):
        if self.supervisor_factory is not None:
            return self.supervisor_factory(spec)
        return RedroidSupervisor(
            output_dir=spec.output_dir, adb_port=spec.adb_port, image_profile=spec.profile,
            state_dir=spec.output_dir, binder_bootstrap=spec.binder_bootstrap,
            slot_id=spec.slot_id, pool_slot=True, audit_runtime=True,
            run_id=spec.run_id, container_name=spec.container_name,
            existing_container=existing,
        )

    def _start(self, supervisor, spec: SlotSpec) -> dict:
        if hasattr(supervisor, "start"):
            result = supervisor.start()
        elif hasattr(supervisor, "run"):
            result = self._call(supervisor.run)
        else:
            raise PoolError("ReDroid supervisor has no bounded start operation")
        if isinstance(result, int) and result != 0:
            raise PoolError(f"ReDroid supervisor exited with {result}")
        if result is None:
            result = {}
        if not isinstance(result, dict):
            raise PoolError("ReDroid supervisor returned an invalid receipt")
        if result.get("ready", True) is not True:
            raise PoolError("ReDroid supervisor did not publish ready")
        actual_port = result.get("adb_port", spec.adb_port)
        if type(actual_port) is not int or not 1 <= actual_port <= 65535:
            raise PoolError("ReDroid supervisor returned an invalid published ADB port")
        if spec.adb_port != 0 and actual_port != spec.adb_port:
            raise PoolError("ReDroid supervisor published an unexpected ADB port")
        for field, expected in (("run_id", spec.run_id), ("slot_id", spec.slot_id),
                                ("container_name", spec.container_name)):
            if result.get(field) is not None and result.get(field) != expected:
                raise PoolError(f"ReDroid supervisor returned an unexpected {field}")
        if hasattr(supervisor, "audit_capabilities") and "capability_audit" not in result:
            result["capability_audit"] = supervisor.audit_capabilities()
        audit = result.get("capability_audit")
        if isinstance(audit, dict) and audit.get("qualified") is False:
            raise PoolError("capability_lost: required guest capability missing: "
                            + ",".join(str(name) for name in audit.get("missing", [])))
        result.setdefault("run_id", spec.run_id)
        result.setdefault("status", "ready")
        result.update({"slot_id": spec.slot_id, "container_name": spec.container_name,
                       "adb_port": actual_port,
                       "binder_mode": spec.binder_mode, "mode": spec.mode})
        if spec.binder_bootstrap_sha256:
            result["binder_bootstrap_sha256"] = spec.binder_bootstrap_sha256
        return result

    def _cleanup_supervisor(self, supervisor, *, slot_id: str | None = None,
                            run_id: str | None = None) -> None:
        spec = getattr(supervisor, "spec", None)
        receipt = getattr(supervisor, "receipt", None)
        actual_slot = (getattr(supervisor, "slot_id", None)
                       or getattr(spec, "slot_id", None)
                       or (receipt.get("slot_id") if isinstance(receipt, dict) else None))
        actual_run = (getattr(supervisor, "run_id", None)
                      or getattr(spec, "run_id", None)
                      or (receipt.get("run_id") if isinstance(receipt, dict) else None))
        if actual_slot is None or actual_run is None:
            raise PoolError("supervisor cleanup lacks an ownership identity")
        if slot_id is not None and actual_slot not in (None, slot_id):
            raise PoolError("supervisor slot ownership did not match the pool slot")
        if run_id is not None and actual_run not in (None, run_id):
            raise PoolError("supervisor run ownership did not match the pool slot")
        method = getattr(supervisor, "cleanup", None) or getattr(supervisor, "stop", None)
        if method is None:
            raise PoolError("supervisor has no bounded cleanup operation")
        result = self._call(method)
        if result is False:
            raise PoolError("supervisor cleanup was refused")
        if isinstance(result, dict):
            receipt = {**(receipt if isinstance(receipt, dict) else {}), **result}
        if isinstance(receipt, dict):
            if slot_id is not None and receipt.get("slot_id") not in (None, slot_id):
                raise PoolError("cleanup receipt slot ownership did not match the pool slot")
            if run_id is not None and receipt.get("run_id") not in (None, run_id):
                raise PoolError("cleanup receipt run ownership did not match the pool slot")
            errors = [key for key in ("cleanup_refused", "cleanup_error", "adb_cleanup_error")
                      if receipt.get(key)]
            if receipt.get("status") == "cleanup_failure":
                errors.append("status")
            if errors:
                raise PoolError("supervisor cleanup was not verified: " + ",".join(errors))

    def _retire_slot_data(self, slot: dict) -> None:
        """Move guest data out of circulation after release, retaining evidence."""
        data = Path(slot.get("data_root", ""))
        if not data.exists():
            return
        if data.is_symlink() or not data.is_dir():
            raise PoolError("slot data root is unsafe during release")
        destination = self.quarantine / f"released-{slot.get('slot_id')}-{slot.get('run_id') or uuid.uuid4()}"
        destination.parent.mkdir(mode=0o700, exist_ok=True)
        data.replace(destination)
        slot["retired_data"] = str(destination)

    @staticmethod
    def _backend_receipt(slot: dict, *, state: str, session_id: str | None = None,
                         owner_id: str | None = None, generation: int | None = None) -> dict:
        """Return the authority-facing identity receipt without exposing proof material."""
        session_id = slot.get("session_id") if session_id is None else session_id
        owner_id = slot.get("owner_id") if owner_id is None else owner_id
        generation = slot.get("generation") if generation is None else generation
        if (not isinstance(session_id, str) or not isinstance(owner_id, str)
                or type(generation) is not int or not isinstance(slot.get("run_id"), str)
                or not isinstance(slot.get("container_name"), str)):
            raise PoolError("backend receipt is missing an owned supervisor identity")
        return {"verified": True, "state": state, "session_id": session_id,
                "owner_id": owner_id, "generation": generation, "slot_id": slot["slot_id"],
                "run_id": slot["run_id"], "container_name": slot["container_name"],
                "adb_port": slot["adb_port"]}

    def _quarantine(self, slot: dict, reason: str, receipt: dict | None = None) -> None:
        run_id = slot.get("run_id") or str(uuid.uuid4())
        destination = self.quarantine / run_id
        destination.mkdir(mode=0o700, parents=True, exist_ok=True)
        _atomic_json(destination / "receipt.json", {"schema": 1, "run_id": run_id,
                                                      "slot_id": slot.get("slot_id"),
                                                      "status": "quarantined", "reason": reason,
                                                      "receipt": receipt or {}})

    def _reserve_free_slot(self, state: dict) -> dict:
        for slot in state["slots"]:
            if slot["state"] == "free":
                slot["state"] = "booting"
                slot["run_id"] = str(uuid.uuid4())
                slot["failure_reason"] = None
                return slot
        raise PoolError("no free ReDroid pool slot is available")

    @staticmethod
    def _owned_transition(state: dict, slot: dict, *states: str) -> dict:
        """Return the persisted slot only while this run still owns the transition."""
        current = next(item for item in state["slots"] if item["slot_id"] == slot["slot_id"])
        if current.get("run_id") != slot.get("run_id") or current.get("state") not in states:
            raise PoolError(f"slot {slot['slot_id']} changed owner during the operation")
        return current

    @staticmethod
    def _reserve_warm_slot(state: dict, session_id: str, owner_id: str, generation: int,
                           mode: str) -> dict | None:
        for slot in state["slots"]:
            if (slot.get("state") == "ready"
                    and not any(slot.get(field) is not None
                                for field in ("session_id", "owner_id", "generation"))):
                slot.update({"state": "booting", "session_id": session_id, "owner_id": owner_id,
                             "generation": generation, "mode": mode, "failure_reason": None})
                return slot
        return None

    def _find_owned(self, state: dict, session_id: str, owner_id: str, generation: int,
                    *, allow_stale: bool = False,
                    states: tuple[str, ...] = ("ready", "active")) -> dict:
        for slot in state["slots"]:
            if (slot.get("session_id") == session_id and slot.get("owner_id") == owner_id
                    and slot.get("generation") == generation
                    and slot.get("state") in states):
                if slot.get("stale_cache_key") and not allow_stale:
                    raise PoolError("slot cache is stale; release is required")
                return slot
        raise PoolError("no ready pool slot matches the session owner and generation")

    def _adopt_warm_slot(self, supervisor, spec: SlotSpec) -> dict:
        receipt_path = spec.output_dir / "receipt.json"
        if receipt_path.is_symlink() or not receipt_path.is_file():
            raise PoolError("warm slot adoption requires a ready receipt")
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PoolError("warm slot receipt is unreadable") from exc
        expected = {"slot_id": spec.slot_id, "run_id": spec.run_id,
                    "container_name": spec.container_name, "adb_port": spec.adb_port}
        if (not isinstance(receipt, dict) or receipt.get("status") != "ready"
                or any(receipt.get(field) != value for field, value in expected.items())):
            raise PoolError("warm slot receipt does not match its persisted identity")
        restore = getattr(supervisor, "reconnect", None)
        if restore is not None:
            restored = self._call(restore)
            if (not isinstance(restored, dict) or restored.get("ready") is not True
                    or restored.get("status") != "ready"
                    or any(restored.get(field) != value for field, value in expected.items())):
                raise PoolError("warm slot reconnect returned an invalid receipt")
            receipt = restored
        elif self.supervisor_factory is None:
            raise PoolError("warm slot adoption requires supervisor reconnect")
        receipt.update(expected)
        receipt.update({"binder_mode": spec.binder_mode, "mode": spec.mode})
        if spec.binder_bootstrap_sha256:
            receipt["binder_bootstrap_sha256"] = spec.binder_bootstrap_sha256
        return receipt

    def acquire(self, session_id: str, owner_id: str, generation: int, mode: str, grant: dict,
                *, _grant_operation: str = "acquire") -> dict:
        _validate_request(session_id, owner_id, generation, mode)
        self._verify_grant(grant, _grant_operation, session_id=session_id, owner_id=owner_id,
                           generation=generation, mode=mode)
        if self._configured_cache_key is not None:
            self.invalidate_cache(self._configured_cache_key)
        if mode in ("restart", "reset"):
            with self._locked() as state:
                owned = self._find_owned(state, session_id, owner_id, generation)
                if mode == "reset":
                    reset_identity = _process_start_identity(os.getpid())
                    if reset_identity == "unavailable":
                        raise PoolError("cannot establish reset owner identity")
                    owned["state"] = "resetting"
                    owned["idle_since"] = None
                    owned["reset_pid"] = os.getpid()
                    owned["reset_start_identity"] = reset_identity
                    self._write_state(state)
                slot = copy.deepcopy(owned)
            if mode == "restart":
                slot["mode"] = mode
                slot["backend_receipt"] = self._backend_receipt(slot, state="ready")
                return slot
            # Reset is an explicit backend contract; never silently clean/fresh.
            supervisor = self._supervisors.get(slot["slot_id"])
            if supervisor is None:
                supervisor = self._supervisor(self._slot_spec(slot, session_id=session_id,
                                                               owner_id=owner_id, generation=generation,
                                                               mode=mode), existing=True)
            try:
                reset = getattr(supervisor, "reset", None)
                if reset is None or self._call(reset, self.app_package) is False:
                    raise PoolError("backend reset contract is unavailable or failed")
                with self._locked() as state:
                    current = self._find_owned(state, session_id, owner_id, generation,
                                               states=("resetting",))
                    current["state"] = "ready"
                    current["mode"] = mode
                    current["idle_since"] = None
                    current.pop("reset_pid", None)
                    current.pop("reset_start_identity", None)
                    self._write_state(state)
                    result = copy.deepcopy(current)
                    result["backend_receipt"] = self._backend_receipt(result, state="ready")
                    return result
            except BaseException as exc:
                self._supervisors.pop(slot["slot_id"], None)
                with self._locked() as state:
                    current = next(item for item in state["slots"] if item["slot_id"] == slot["slot_id"])
                    if current.get("state") == "resetting":
                        current["state"] = "quarantined"
                        current["failure_reason"] = str(exc)
                        current.pop("reset_pid", None)
                        current.pop("reset_start_identity", None)
                        self._quarantine(current, str(exc))
                        self._write_state(state)
                raise PoolError(str(exc)) from exc

        with self._locked() as state:
            refill = _grant_operation == "replenish"
            # A refill adds warm capacity. Adopting a warm slot would add none.
            slot = self._reserve_warm_slot(state, session_id, owner_id, generation, mode) \
                if mode == "clean" and not refill else None
            warm = slot is not None
            if slot is None:
                if (mode == "clean" and self.supervisor_factory is None
                        and not isinstance(state.get("template"), dict)):
                    raise PoolError("clean acquire requires a stopped-clean template")
                slot = self._reserve_free_slot(state)
                slot["session_id"] = session_id
                slot["owner_id"] = owner_id
                slot["generation"] = generation
                slot["mode"] = mode
                slot["run_id"] = str(uuid.uuid4())
                slot["container_name"] = f"ashnazg-redroid-{slot['run_id']}"
            slot.pop("refill", None)
            if refill:
                slot["refill"] = True
            boot_identity = _process_start_identity(os.getpid())
            if boot_identity != "unavailable":
                slot.update({"boot_pid": os.getpid(), "boot_start_identity": boot_identity})
            spec = self._slot_spec(slot, session_id=session_id, owner_id=owner_id, generation=generation,
                                   mode=mode)
            if not warm:
                slot["run_id"] = spec.run_id
                slot["container_name"] = spec.container_name
                slot["adb_port"] = spec.adb_port
                slot["data_root"] = str(spec.data_root)
            self._write_state(state)
            state_for_data = copy.deepcopy(state)

        supervisor = None
        receipt = None
        try:
            if warm:
                supervisor = self._supervisors.get(spec.slot_id)
                if supervisor is None:
                    supervisor = self._supervisor(spec, existing=True)
                receipt = self._adopt_warm_slot(supervisor, spec)
                template_digest = spec.template_digest
            else:
                template_digest = self._prepare_data(spec, mode, state_for_data)
                supervisor = self._supervisor(spec)
                receipt = self._start(supervisor, spec)
            self._supervisors[spec.slot_id] = supervisor
            if template_digest:
                receipt["template_digest"] = template_digest
            with self._locked() as state:
                current = self._owned_transition(
                    state, {"slot_id": spec.slot_id, "run_id": spec.run_id}, "booting")
                _atomic_json(spec.output_dir / "receipt.json", receipt)
                actual_run_id = receipt.get("run_id", spec.run_id)
                actual_container = receipt.get("container_name", spec.container_name)
                current.update({"state": "ready", "run_id": actual_run_id, "container_name": actual_container,
                                "adb_port": receipt.get("adb_port", spec.adb_port),
                                "image_digest": spec.image_digest, "binder_mode": spec.binder_mode,
                                "template_digest": template_digest, "idle_since": self.clock(),
                                "failure_reason": None, "cache_key": self._configured_cache_key,
                                "binder_bootstrap_sha256": spec.binder_bootstrap_sha256})
                self._write_state(state)
                result = copy.deepcopy(current)
                result["backend_receipt"] = self._backend_receipt(result, state="ready")
                return result
        except BaseException as exc:
            interrupted = isinstance(exc, RunSignal)
            self._supervisors.pop(spec.slot_id, None)
            if supervisor is not None:
                try:
                    self._cleanup_supervisor(supervisor, slot_id=spec.slot_id, run_id=spec.run_id)
                except Exception as cleanup_exc:
                    exc = PoolError(f"{exc}; cleanup failed: {cleanup_exc}")
            with self._locked() as state:
                current = next(item for item in state["slots"] if item["slot_id"] == spec.slot_id)
                # Recovery may have given this slot to another run meanwhile.
                if current.get("run_id") == spec.run_id and current.get("state") == "booting":
                    current["state"] = "quarantined"
                    current["failure_reason"] = str(exc)
                    self._quarantine(current, str(exc), receipt)
                    self._write_state(state)
            if interrupted:
                raise  # Replenishment handles ordinary PoolError as a failed refill.
            if isinstance(exc, PoolError):
                raise exc
            raise PoolError(str(exc)) from exc

    def release(self, session_id: str, owner_id: str, generation: int, grant: dict) -> dict:
        _validate_request(session_id, owner_id, generation, "restart")
        self._verify_grant(grant, "release", session_id=session_id, owner_id=owner_id, generation=generation)
        with self._locked() as state:
            owned = self._find_owned(state, session_id, owner_id, generation, allow_stale=True)
            slot = copy.deepcopy(owned)
            owned["state"] = "draining"
            self._write_state(state)
        supervisor = self._supervisors.pop(slot["slot_id"], None)
        if supervisor is None:
            supervisor = self._supervisor(self._slot_spec(slot, session_id=session_id, owner_id=owner_id,
                                                           generation=generation, mode=slot.get("mode") or "restart"),
                                          existing=True)
        try:
            self._cleanup_supervisor(supervisor, slot_id=slot["slot_id"], run_id=slot.get("run_id"))
        except BaseException as exc:
            with self._locked() as state:
                current = self._owned_transition(state, slot, "draining")
                current["state"] = "quarantined"
                current["failure_reason"] = str(exc)
                self._quarantine(current, str(exc))
                self._write_state(state)
            raise PoolError(str(exc)) from exc
        with self._locked() as state:
            current = self._owned_transition(state, slot, "draining")
            try:
                self._retire_slot_data(current)
            except BaseException as exc:
                current["state"] = "quarantined"
                current["failure_reason"] = str(exc)
                self._quarantine(current, str(exc))
                self._write_state(state)
                raise PoolError(str(exc)) from exc
            current.update({"state": "free", "session_id": None, "owner_id": None, "generation": None,
                            "idle_since": None, "failure_reason": None,
                            "cache_key": current.pop("stale_cache_key", None) or current.get("cache_key")})
            self._write_state(state)
            result = copy.deepcopy(current)
            result["backend_receipt"] = self._backend_receipt(
                slot, state="free", session_id=session_id, owner_id=owner_id, generation=generation)
            result["cleanup"] = {"verified": True, "owned": True, "container_removed": True,
                                  "data_retired": True, "consent": "verified_cleanup"}
            return result

    def reconnect(self, session_id: str, owner_id: str, generation: int, grant: dict) -> dict:
        _validate_request(session_id, owner_id, generation, "restart")
        self._verify_grant(grant, "reconnect", session_id=session_id, owner_id=owner_id, generation=generation)
        with self._locked() as state:
            slot = self._find_owned(state, session_id, owner_id, generation)
            if slot.get("state") != "ready":
                raise PoolError("only a ready pool slot can be reconnected")
            snapshot = copy.deepcopy(slot)
        if snapshot.get("stale_cache_key"):
            raise PoolError("stale cache slot cannot be reconnected before release")
        receipt_path = self.root / snapshot["slot_id"] / "receipt.json"
        if receipt_path.is_symlink() or not receipt_path.is_file():
            raise PoolError("reconnect requires a live ready receipt")
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PoolError("reconnect receipt is unreadable") from exc
        if (not isinstance(receipt, dict) or receipt.get("status") != "ready"
                or receipt.get("slot_id") != snapshot["slot_id"]
                or receipt.get("run_id") != snapshot.get("run_id")
                or receipt.get("container_name") != snapshot.get("container_name")
                or receipt.get("adb_port") != snapshot.get("adb_port")):
            raise PoolError("reconnect receipt does not match the live slot")
        supervisor = self._supervisors.get(snapshot["slot_id"])
        if supervisor is None:
            supervisor = self._supervisor(self._slot_spec(snapshot, session_id=session_id,
                                                          owner_id=owner_id, generation=generation,
                                                          mode=snapshot.get("mode") or "restart"), existing=True)
        restore = getattr(supervisor, "reconnect", None)
        if restore is None:
            raise PoolError("reconnect requires a live restore receipt")
        try:
            restored = self._call(restore)
        except BaseException as exc:
            raise PoolError(f"reconnect could not restore the live guest: {exc}") from exc
        if (not isinstance(restored, dict) or restored.get("ready") is not True
                or restored.get("status") != "ready"
                or restored.get("slot_id") != snapshot["slot_id"]
                or restored.get("run_id") != snapshot.get("run_id")
                or restored.get("adb_port") != snapshot.get("adb_port")):
            raise PoolError("reconnect returned an invalid live restore receipt")
        with self._locked() as state:
            slot = self._find_owned(state, session_id, owner_id, generation)
            if (slot.get("state") != "ready"
                    or slot.get("slot_id") != snapshot.get("slot_id")
                    or slot.get("run_id") != snapshot.get("run_id")
                    or slot.get("container_name") != snapshot.get("container_name")
                    or slot.get("adb_port") != snapshot.get("adb_port")):
                raise PoolError("slot changed before reconnect")
            _atomic_json(receipt_path, restored)
            slot["state"] = "active"
            slot["idle_since"] = None
            self._supervisors[snapshot["slot_id"]] = supervisor
            self._write_state(state)
            result = copy.deepcopy(slot)
            result["backend_receipt"] = self._backend_receipt(result, state="active")
            return result

    def repair(self, slot_id: str, grant: dict) -> dict:
        """Release a quarantined slot only after its owned supervisor cleans up."""
        self._verify_grant(grant, "repair")
        _opaque(slot_id, "slot_id")
        with self._locked() as state:
            slot = next((item for item in state["slots"] if item["slot_id"] == slot_id), None)
            if slot is None or slot.get("state") != "quarantined":
                raise PoolError("only a quarantined slot can be repaired")
            snapshot = copy.deepcopy(slot)
        for field in ("session_id", "owner_id", "generation"):
            if grant.get(field) != snapshot.get(field):
                raise PoolError(f"quarantine repair grant {field} does not match the slot")
        run_id = snapshot.get("run_id")
        if not isinstance(run_id, str):
            raise PoolError("quarantined slot has no supervisor run identity")
        receipt_path = _path_below(
            self.root,
            self.quarantine / run_id / "receipt.json",
            "quarantine repair receipt",
        )
        if receipt_path.is_symlink() or not receipt_path.is_file():
            raise PoolError("quarantine repair requires a supervisor receipt")
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PoolError("quarantine repair receipt is unreadable") from exc
        if (not isinstance(receipt, dict)
                or receipt.get("status") != "quarantined"
                or receipt.get("slot_id") not in (None, slot_id)
                or receipt.get("run_id") not in (None, snapshot.get("run_id"))
                or receipt.get("container_name") not in (None, snapshot.get("container_name"))):
            raise PoolError("quarantine repair receipt does not match the slot identity")
        supervisor = self._supervisor(self._slot_spec(snapshot, session_id=snapshot.get("session_id") or "repair",
                                                       owner_id=snapshot.get("owner_id") or "repair",
                                                       generation=snapshot.get("generation") or 1,
                                                       mode=snapshot.get("mode") or "fresh"), existing=True)
        try:
            self._cleanup_supervisor(supervisor, slot_id=snapshot["slot_id"], run_id=snapshot.get("run_id"))
        except BaseException as exc:
            raise PoolError(f"quarantine repair refused: {exc}") from exc
        with self._locked() as state:
            current = self._owned_transition(state, snapshot, "quarantined")
            self._retire_slot_data(current)
            current.update({"state": "free", "session_id": None, "owner_id": None,
                            "generation": None, "idle_since": None, "failure_reason": None})
            self._write_state(state)
            result = copy.deepcopy(current)
            result["backend_receipt"] = self._backend_receipt(
                snapshot, state="free", session_id=snapshot.get("session_id") or "repair",
                owner_id=snapshot.get("owner_id") or "repair", generation=snapshot.get("generation") or 1)
            return result

    def recover_stale(self, slot_id: str, grant: dict) -> dict:
        """Recover an interrupted boot/reset/drain only through label-checked cleanup."""
        self._verify_grant(grant, "recover")
        if grant.get("consent") not in (None, "operator_recovery"):
            raise PoolError("stale recovery requires operator_recovery consent")
        if (grant.get("schema") != 1
                or grant.get("authority") != "ashnazg-lease-authority-v1"
                or grant.get("channel") != "inherited-pipe-v1"
                or not isinstance(grant.get("worker_id"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", grant["worker_id"])
                or not isinstance(grant.get("nonce"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", grant["nonce"])):
            raise PoolError("stale recovery grant is not bound to the private authority channel")
        _opaque(slot_id, "slot_id")
        with self._locked() as state:
            slot = next((item for item in state["slots"] if item["slot_id"] == slot_id), None)
            if slot is None or slot.get("state") not in ("booting", "resetting", "draining"):
                raise PoolError("only a stale booting, resetting or draining slot can be recovered")
            snapshot = copy.deepcopy(slot)
        for field in ("session_id", "owner_id", "generation"):
            if grant.get(field) != snapshot.get(field):
                raise PoolError(f"stale recovery grant {field} does not match the slot")
        if snapshot.get("state") == "resetting":
            reset_pid = snapshot.get("reset_pid")
            reset_identity = snapshot.get("reset_start_identity")
            if (isinstance(reset_pid, int) and isinstance(reset_identity, str)
                    and _process_start_identity(reset_pid) == reset_identity):
                raise PoolError("reset owner is still active")
        if snapshot.get("state") == "booting":
            boot_pid = snapshot.get("boot_pid")
            if boot_pid is not None and _process_start_identity(boot_pid) == snapshot.get("boot_start_identity"):
                raise PoolError("boot owner is still active")
        supervisor = self._supervisors.pop(slot_id, None)
        if supervisor is None:
            supervisor = self._supervisor(self._slot_spec(snapshot, session_id=snapshot.get("session_id") or "recover",
                                                           owner_id=snapshot.get("owner_id") or "recover",
                                                           generation=snapshot.get("generation") or 1,
                                                           mode=snapshot.get("mode") or "fresh"), existing=True)
        try:
            self._cleanup_supervisor(supervisor, slot_id=snapshot["slot_id"], run_id=snapshot.get("run_id"))
            with self._locked() as state:
                current = self._owned_transition(state, snapshot, snapshot["state"])
                self._retire_slot_data(current)
                current.update({"state": "free", "session_id": None, "owner_id": None,
                                "generation": None, "idle_since": None, "failure_reason": None})
                current.pop("reset_pid", None)
                current.pop("reset_start_identity", None)
                self._write_state(state)
                result = copy.deepcopy(current)
                result["backend_receipt"] = self._backend_receipt(
                    snapshot, state="free", session_id=snapshot.get("session_id") or "recover",
                    owner_id=snapshot.get("owner_id") or "recover", generation=snapshot.get("generation") or 1)
                result["recovery"] = {"verified": True, "consent": "operator_recovery",
                                       "slot_id": slot_id}
                return result
        except BaseException as exc:
            with self._locked() as state:
                current = self._owned_transition(state, snapshot, snapshot["state"])
                current["state"] = "quarantined"
                current["failure_reason"] = f"stale recovery failed: {exc}"
                current.pop("reset_pid", None)
                current.pop("reset_start_identity", None)
                self._quarantine(current, current["failure_reason"])
                self._write_state(state)
            raise PoolError(str(exc)) from exc

    def create_template(self, *, grant: dict | None = None, source_sha: str | None = None,
                        app_sha: str | None = None, asset_digests=(), agent_sha: str | None = None,
                        fixture_sha: str | None = None) -> dict:
        if grant is not None:
            self._verify_grant(grant, "template")
        elif self.supervisor_factory is None:
            raise PoolError("template creation requires an authority grant")
        if (self.supervisor_factory is None and self.artifact is None
                and not (isinstance(app_sha, str) and isinstance(source_sha, str))):
            raise PoolError("template creation requires verified app and source identities")
        template_dir = self.root / "template"
        manifest_path = template_dir / "manifest.json"
        if (_path_below(self.root, template_dir, "pool template directory")
                != template_dir.resolve(strict=False)
                or template_dir.is_symlink()
                or (template_dir.exists() and not template_dir.is_dir())
                or manifest_path.is_symlink()):
            raise PoolError("pool template paths are unsafe")
        stage_dir = self.root / f".template-stage-{uuid.uuid4()}"
        stage_data = stage_dir / "data"
        stage_manifest = stage_dir / "manifest.json"
        stage_dir.mkdir(mode=0o700)
        stage_data.mkdir(mode=0o700)
        # The published manifest always names the stable template path.  The
        # staged data directory is moved into that location only after the
        # supervisor has stopped and all bytes have been measured.
        published_data = template_dir / "data"
        spec = SlotSpec("template", str(uuid.uuid4()), "ashnazg-redroid-template", self.base_port,
                        self.profile, IMAGE_PROFILES[self.profile]["index"], PRIVATE_MODE,
                        stage_data, stage_dir, "clean", "template", "template", 1,
                        self.binder_bootstrap)
        supervisor = None
        cleanup_done = False
        try:
            supervisor = self._supervisor(spec)
            create = getattr(supervisor, "create", None)
            if create is not None:
                self._call(create)
            receipt = self._start(supervisor, spec)
            self._cleanup_supervisor(supervisor, slot_id=spec.slot_id, run_id=spec.run_id)
            cleanup_done = True
            digest, count, total = _tree_digest(stage_data)
            document = {"schema": 1, "state": "stopped-clean", "profile": self.profile,
                        "image_digest": spec.image_digest, "data_root": str(published_data),
                        "data_digest": digest, "file_count": count, "bytes": total,
                        "source_sha": source_sha, "app_sha256": app_sha,
                        "agent_sha256": agent_sha, "fixture_sha256": fixture_sha,
                        "assets": list(asset_digests), "cache_key": self._configured_cache_key,
                        "package": (self.artifact.get("package")
                                    if isinstance(self.artifact, dict) else None),
                        "version_code": (self.artifact.get("version_code")
                                         if isinstance(self.artifact, dict) else None),
                        "receipt": receipt}
            _atomic_json(stage_manifest, document)

            # Publish by directory rename, preserving the prior verified
            # template in quarantine until the new state is durable.  A
            # failed boot or state write therefore cannot strand a pointer to
            # a missing old manifest.
            # The pool lock covers both renames: a clone holds the same lock, so
            # it sees either the old template or the new one, never a gap.
            self.quarantine.mkdir(mode=0o700, exist_ok=True)
            old_dir = None
            with self._locked() as state:
                if template_dir.exists():
                    old_dir = self.quarantine / f"template-{uuid.uuid4()}"
                    template_dir.replace(old_dir)
                try:
                    stage_dir.replace(template_dir)
                    state["template"] = {"manifest": str(manifest_path), "digest": digest,
                                         "profile": self.profile, "state": "stopped-clean"}
                    self._write_state(state)
                except BaseException:
                    # Keep the completed new snapshot for inspection and restore
                    # the previous directory when publication did not complete.
                    failed = self.quarantine / f"template-publish-failed-{uuid.uuid4()}"
                    if template_dir.exists() and not template_dir.is_symlink():
                        template_dir.replace(failed)
                    if old_dir is not None and old_dir.exists():
                        old_dir.replace(template_dir)
                    raise
            return document
        except BaseException as exc:
            if supervisor is not None and not cleanup_done:
                try:
                    self._cleanup_supervisor(supervisor, slot_id=spec.slot_id, run_id=spec.run_id)
                except Exception:
                    pass
            if stage_dir.exists() and not stage_dir.is_symlink():
                self.quarantine.mkdir(mode=0o700, exist_ok=True)
                failed = self.quarantine / f"template-failed-{uuid.uuid4()}"
                try:
                    stage_dir.replace(failed)
                except OSError:
                    pass
            if isinstance(exc, RunSignal):
                raise
            raise PoolError(str(exc)) from exc

    def invalidate_cache(self, current_key: str) -> list[str]:
        if not isinstance(current_key, str) or not re.fullmatch(r"[0-9a-f]{64}", current_key):
            raise PoolError("cache key must be a SHA-256 digest")
        stale = []
        live = []
        with self._locked() as state:
            for slot in state["slots"]:
                if slot.get("cache_key") in (None, current_key):
                    continue
                slot_id = slot["slot_id"]
                stale.append(slot_id)
                if slot.get("session_id") or slot.get("owner_id") or slot.get("state") in ("active", "booting"):
                    slot["stale_cache_key"] = current_key
                    slot["failure_reason"] = "stale cache pending release"
                    continue
                if slot.get("state") == "ready":
                    slot["state"] = "draining"
                    live.append(copy.deepcopy(slot))
                    continue
                slot["state"] = "free"
                slot["failure_reason"] = "stale cache key"
                data = Path(slot["data_root"])
                if data.exists() and not data.is_symlink():
                    destination = self.quarantine / f"cache-{slot['cache_key']}-{slot_id}"
                    destination.parent.mkdir(mode=0o700, exist_ok=True)
                    data.replace(destination)
                slot["cache_key"] = current_key
                slot["idle_since"] = None
            self._write_state(state)
        for slot in live:
            try:
                supervisor = self._supervisors.pop(slot["slot_id"], None)
                if supervisor is None:
                    supervisor = self._supervisor(self._slot_spec(slot, session_id=slot.get("session_id") or "cache",
                                                                   owner_id=slot.get("owner_id") or "cache",
                                                                   generation=slot.get("generation") or 1,
                                                                   mode=slot.get("mode") or "restart"), existing=True)
                self._cleanup_supervisor(supervisor, slot_id=slot["slot_id"], run_id=slot.get("run_id"))
                with self._locked() as state:
                    current = next(item for item in state["slots"] if item["slot_id"] == slot["slot_id"])
                    data = Path(current["data_root"])
                    if data.exists() and not data.is_symlink():
                        destination = self.quarantine / f"cache-{slot['cache_key']}-{slot['slot_id']}"
                        data.replace(destination)
                    current.update({"state": "free", "session_id": None, "owner_id": None,
                                    "generation": None, "failure_reason": "stale cache key",
                                    "cache_key": current_key, "stale_cache_key": None, "idle_since": None})
                    self._write_state(state)
            except Exception as exc:
                with self._locked() as state:
                    current = next(item for item in state["slots"] if item["slot_id"] == slot["slot_id"])
                    current["state"] = "quarantined"
                    current["failure_reason"] = f"stale cache cleanup failed: {exc}"
                    self._quarantine(current, current["failure_reason"])
                    self._write_state(state)
        return stale

    def shrink_idle(self, sample: dict | None = None, *, min_ready: int = 0) -> dict:
        sample = sample if sample is not None else PressureMonitor().sample()
        if not isinstance(min_ready, int) or isinstance(min_ready, bool) or min_ready < 0 or min_ready > self.size:
            raise PoolError("min_ready is outside the pool size")
        if not isinstance(sample, dict) or sample.get("pressure") not in (True, False):
            return {"status": "pressure_unknown", "evicted": []}
        if not sample.get("pressure"):
            return {"status": "normal", "evicted": []}
        with self._locked() as state:
            ready = [slot for slot in state["slots"]
                     if slot.get("state") == "ready"
                     and not (slot.get("session_id") or slot.get("owner_id") or slot.get("generation"))]
            ready.sort(key=lambda item: (item.get("idle_since")
                                        if item.get("idle_since") is not None else float("inf")))
            count = max(0, len(ready) - min_ready)
            selected = [copy.deepcopy(slot) for slot in ready[:count]]
            for slot in selected:
                current = next(item for item in state["slots"] if item["slot_id"] == slot["slot_id"])
                current["state"] = "draining"
            self._write_state(state)
        evicted = []
        for slot in selected:
            try:
                supervisor = self._supervisors.pop(slot["slot_id"], None)
                if supervisor is None:
                    supervisor = self._supervisor(self._slot_spec(slot, session_id=slot.get("session_id") or "shrink",
                                                                   owner_id=slot.get("owner_id") or "shrink",
                                                                   generation=slot.get("generation") or 1,
                                                                   mode=slot.get("mode") or "restart"), existing=True)
                self._cleanup_supervisor(supervisor, slot_id=slot["slot_id"], run_id=slot.get("run_id"))
            except Exception as exc:
                with self._locked() as state:
                    current = next(item for item in state["slots"] if item["slot_id"] == slot["slot_id"])
                    current["state"] = "quarantined"
                    current["failure_reason"] = str(exc)
                    self._quarantine(current, str(exc))
                    self._write_state(state)
                continue
            with self._locked() as state:
                current = next(item for item in state["slots"] if item["slot_id"] == slot["slot_id"])
                try:
                    self._retire_slot_data(current)
                except BaseException as exc:
                    current["state"] = "quarantined"
                    current["failure_reason"] = str(exc)
                    self._quarantine(current, str(exc))
                    self._write_state(state)
                    continue
                current.update({"state": "free", "session_id": None, "owner_id": None, "generation": None,
                                "idle_since": None, "cache_key": current.pop("stale_cache_key", None)
                                or current.get("cache_key")})
                self._write_state(state)
            evicted.append(slot["slot_id"])
        return {"status": "pressure", "evicted": evicted}

    def _detach_replenished_slot(self, slot_id: str, session_id: str, owner_id: str,
                                 generation: int) -> dict:
        with self._locked() as state:
            current = next((item for item in state["slots"] if item.get("slot_id") == slot_id), None)
            if (current is None or current.get("state") != "ready"
                    or current.get("session_id") != session_id
                    or current.get("owner_id") != owner_id
                    or current.get("generation") != generation):
                raise PoolError("replenished slot changed before its lease was detached")
            current.update({"session_id": None, "owner_id": None, "generation": None,
                            "idle_since": self.clock()})
            current.pop("refill", None)
            self._write_state(state)
            result = copy.deepcopy(current)
            result["warm"] = True
            return result

    def status(self) -> dict:
        with self._locked() as state:
            slots = copy.deepcopy(state["slots"])
            template = copy.deepcopy(state.get("template"))
        active = sum(slot.get("state") in ("ready", "active", "booting", "resetting", "draining") for slot in slots)
        ready = sum(slot.get("state") == "ready" for slot in slots)
        return {"schema": 1, "size": self.size, "profile": self.profile, "active": active,
                "ready": ready, "slots": slots, "template": template}


class Replenisher:
    """A bounded, single-threaded refill helper for an authority-owned grant."""

    def __init__(self, pool: RedroidPool, *, clock: Callable[[], float] = time.monotonic):
        self.pool = pool
        self.clock = clock
        self.heartbeat = None

    @staticmethod
    def _start_identity(pid: int) -> str:
        return _process_start_identity(pid)

    def _reclaim_slots(self, state: dict, dead: dict) -> None:
        """Quarantine only slots the exited refill still held; never a user lease."""
        lease = tuple(dead.get(field) for field in ("session_id", "owner_id", "generation"))
        if any(value is None for value in lease):
            return
        reason = "replenisher owner exited before publishing its slot"
        for slot in state["slots"]:
            if (slot.get("refill") is True and slot.get("state") in ("booting", "ready")
                    and tuple(slot.get(field) for field in ("session_id", "owner_id", "generation")) == lease):
                slot.update({"state": "quarantined", "failure_reason": reason, "idle_since": None})
                self.pool._quarantine(slot, reason)

    def _claim_owner(self, session_id: str, owner_id: str, generation: int) -> None:
        pid = os.getpid()
        owner_start_identity = self._start_identity(pid)
        if owner_start_identity == "unavailable":
            raise PoolError("cannot establish replenisher owner identity")
        self.heartbeat = self.clock()
        with self.pool._locked() as state:
            existing = state.get("replenisher")
            if isinstance(existing, dict) and existing.get("active"):
                old_pid = existing["pid"]
                old_identity = existing["owner_start_identity"]
                if old_pid == pid:
                    if old_identity == owner_start_identity:
                        raise PoolError("replenisher owner is already active")
                    raise PoolError("replenisher owner identity changed for this process")
                current_identity = self._start_identity(old_pid)
                if current_identity == old_identity and current_identity != "unavailable":
                    raise PoolError("replenisher owner is already active")
                if current_identity == "unavailable" and old_identity == "unavailable":
                    raise PoolError("replenisher owner identity could not be verified")
                self._reclaim_slots(state, existing)
            state["replenisher"] = {
                "pid": pid,
                "owner_start_identity": owner_start_identity,
                "heartbeat": self.heartbeat,
                "active": True,
                "session_id": session_id,
                "owner_id": owner_id,
                "generation": generation,
            }
            self.pool._write_state(state)

    def replenish(self, target_ready: int, *, session_id: str, owner_id: str,
                  generation: int, grant: dict) -> list[dict]:
        if type(target_ready) is not int or target_ready < 0 or target_ready > self.pool.size:
            raise PoolError("target_ready is outside the pool size")
        self.pool._verify_grant(grant, "replenish", session_id=session_id, owner_id=owner_id,
                                generation=generation)
        self._claim_owner(session_id, owner_id, generation)
        created = []
        try:
            while self.pool.status()["ready"] < target_ready:
                snapshot = self.pool.status()
                if not any(slot.get("state") == "free" for slot in snapshot["slots"]):
                    break
                try:
                    acquired = self.pool.acquire(session_id, owner_id, generation, "clean", grant,
                                                 _grant_operation="replenish")
                    created.append(self.pool._detach_replenished_slot(
                        acquired["slot_id"], session_id, owner_id, generation))
                except PoolError:
                    # acquire has already persisted a quarantined slot and
                    # receipt.  Do not turn one failed refill into an
                    # unbounded retry loop or disturb existing leases.
                    break
                self.heartbeat = self.clock()
                with self.pool._locked() as state:
                    state["replenisher"].update({"heartbeat": self.heartbeat})
                    self.pool._write_state(state)
        finally:
            with self.pool._locked() as state:
                record = state.get("replenisher") or {}
                record.update({"heartbeat": self.heartbeat, "active": False})
                state["replenisher"] = record
                self.pool._write_state(state)
        return created

    run = replenish


def read_grant(stream) -> dict:
    try:
        value = json.load(stream)
    except (ValueError, TypeError, OSError) as exc:
        raise PoolError("pool authority grant is not valid JSON") from exc
    if not isinstance(value, dict):
        raise PoolError("pool authority grant must be an object")
    return value


class GrantChannel:
    """Redeem exactly one grant read from an inherited private pipe.

    ``verifier`` is supplied by the lease authority integration.  This class
    intentionally has no fallback to a JSON boolean or an environment flag.
    """

    def __init__(self, stream, verifier: Callable[[dict], bool], *, clock: Callable[[], float] = time.time):
        self.stream = stream
        self.verifier = verifier
        self.clock = clock
        self.redeemed = False

    def redeem(self) -> dict:
        if self.redeemed:
            raise PoolError("pool grant was already redeemed")
        grant = read_grant(self.stream)
        self.redeemed = True
        _validate_grant_expiry(grant, self.clock())
        if not self.verifier(grant):
            raise PoolError("pool authority rejected the private-channel grant")
        return grant


def private_channel_grant_verifier(grant: dict) -> bool:
    """Verify the Rust-owned inherited-pipe envelope, never a lease proof.

    Rust authenticates the proof and derives a nonce from it before spawning
    this embedded runner.  The nonce is supplied through the child's private
    environment and the grant itself through stdin.  A standalone invocation
    without that process binding remains fail-closed.
    """
    expected = os.environ.get("ASHNAZG_POOL_CHANNEL_NONCE")
    expected_worker = os.environ.get("ASHNAZG_POOL_WORKER_ID")
    if not expected or not re.fullmatch(r"[0-9a-f]{64}", expected):
        return False
    if not expected_worker or not re.fullmatch(r"[0-9a-f]{64}", expected_worker):
        return False
    if not isinstance(grant, dict):
        return False
    try:
        _validate_grant_expiry(grant, time.time())
        operation = grant.get("operation")
        if (grant.get("schema") != 1
                or grant.get("backend") != "redroid"
                or operation not in GRANT_CONSENTS
                or grant.get("consent") != GRANT_CONSENTS[operation]
                or grant.get("worker_id") != expected_worker
                or not isinstance(grant.get("session_id"), str)
                or not isinstance(grant.get("owner_id"), str)
                or type(grant.get("generation")) is not int
                or grant.get("generation") < 1):
            return False
        _opaque(grant["session_id"], "session_id")
        _opaque(grant["owner_id"], "owner_id")
        if operation == "acquire" and grant.get("mode") not in MODES:
            return False
    except PoolError:
        return False
    return (
        grant.get("authority") == "ashnazg-lease-authority-v1"
        and grant.get("channel") == "inherited-pipe-v1"
        and grant.get("nonce") == expected
        and grant.get("worker_id") == expected_worker
    )


def build_parser():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--size", type=int, default=1)
    parser.add_argument("--profile", choices=tuple(IMAGE_PROFILES), default="android15-64only")
    parser.add_argument("--base-port", type=int, default=DEFAULT_BASE_PORT)
    parser.add_argument("--binder-bootstrap", type=Path)
    parser.add_argument("--app-package")
    parser.add_argument("--grant-stdin", action="store_true")
    sub = parser.add_subparsers(dest="operation", required=True)
    status = sub.add_parser("status")
    status.set_defaults(operation="status")
    acquire = sub.add_parser("acquire")
    release = sub.add_parser("release")
    reconnect = sub.add_parser("reconnect")
    replenish = sub.add_parser("replenish")
    for command in (acquire, release, reconnect, replenish):
        command.add_argument("--session-id", required=True)
        command.add_argument("--owner-id", required=True)
        command.add_argument("--generation", type=int, required=True)
    acquire.add_argument("--mode", choices=tuple(MODES), required=True)
    replenish.add_argument("--target-ready", type=int, required=True)
    repair = sub.add_parser("repair")
    repair.add_argument("--slot-id", required=True)
    recover = sub.add_parser("recover")
    recover.add_argument("--slot-id", required=True)
    recover.add_argument("--consent", required=True)
    template = sub.add_parser("template")
    template.add_argument("--source-sha")
    template.add_argument("--app-sha")
    template.add_argument("--agent-sha")
    template.add_argument("--fixture-sha")
    shrink = sub.add_parser("shrink")
    shrink.add_argument("--min-ready", type=int, default=0)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.operation == "status":
            pool = RedroidPool(args.state_dir, size=args.size, profile=args.profile,
                               base_port=args.base_port, binder_bootstrap=args.binder_bootstrap,
                               app_package=args.app_package, readonly=True)
            print(json.dumps(pool.status(), sort_keys=True))
            return 0
        if not args.grant_stdin:
            raise PoolError("mutating pool operations require --grant-stdin")
        if args.operation == "recover" and args.consent != "operator_recovery":
            raise PoolError("recover requires --consent operator_recovery")
        verifier = private_channel_grant_verifier
        # Redeem before constructing the pool: even the state directory is not
        # touched by a process whose inherited channel was not authenticated.
        grant = GrantChannel(__import__("sys").stdin, verifier).redeem()
        if (grant.get("operation") != args.operation
                or (GRANT_CONSENTS.get(args.operation) is not None
                    and grant.get("consent") != GRANT_CONSENTS[args.operation])):
            raise PoolError("pool authority grant operation or consent does not match the CLI request")
        pool = RedroidPool(args.state_dir, size=args.size, profile=args.profile,
                           base_port=args.base_port, binder_bootstrap=args.binder_bootstrap,
                           app_package=args.app_package, grant_verifier=verifier)
        pool._verify_grant(grant, args.operation)
        if args.operation == "acquire":
            result = pool.acquire(args.session_id, args.owner_id, args.generation, args.mode, grant)
        elif args.operation == "release":
            result = pool.release(args.session_id, args.owner_id, args.generation, grant)
        elif args.operation == "reconnect":
            result = pool.reconnect(args.session_id, args.owner_id, args.generation, grant)
        elif args.operation == "replenish":
            result = Replenisher(pool).replenish(args.target_ready, session_id=args.session_id,
                                                 owner_id=args.owner_id, generation=args.generation,
                                                 grant=grant)
        elif args.operation == "repair":
            result = pool.repair(args.slot_id, grant)
        elif args.operation == "recover":
            result = pool.recover_stale(args.slot_id, grant)
        elif args.operation == "template":
            result = pool.create_template(grant=grant, source_sha=args.source_sha, app_sha=args.app_sha,
                                          agent_sha=args.agent_sha, fixture_sha=args.fixture_sha)
        else:
            result = pool.shrink_idle(min_ready=args.min_ready)
        print(json.dumps(result, sort_keys=True))
        return 0
    except RunSignal as exc:
        return 128 + exc.signum
    except (PoolError, OSError, ValueError) as exc:
        print(f"redroid-pool: {exc}", file=__import__("sys").stderr)
        return 1


def authorized_main(argv, grant_stream, grant_verifier: Callable[[dict], bool]) -> int:
    """Gateway used by the lease owner after binding the inherited pipe.

    Unlike ``main``, this entrypoint receives the authority verifier directly;
    it still redeems the stream exactly once and never trusts a JSON marker.
    """
    args = build_parser().parse_args(argv)
    if args.operation == "status":
        pool = RedroidPool(args.state_dir, size=args.size, profile=args.profile,
                           base_port=args.base_port, binder_bootstrap=args.binder_bootstrap,
                           grant_verifier=grant_verifier, app_package=args.app_package,
                           readonly=True)
        print(json.dumps(pool.status(), sort_keys=True))
        return 0
    if not args.grant_stdin:
        raise PoolError("authorized mutating operations require --grant-stdin")
    if args.operation == "recover" and args.consent != "operator_recovery":
        raise PoolError("recover requires --consent operator_recovery")
    grant = GrantChannel(grant_stream, grant_verifier).redeem()
    if (grant.get("operation") != args.operation
            or (GRANT_CONSENTS.get(args.operation) is not None
                and grant.get("consent") != GRANT_CONSENTS[args.operation])):
        raise PoolError("pool authority grant operation or consent does not match the CLI request")
    pool = RedroidPool(args.state_dir, size=args.size, profile=args.profile,
                       base_port=args.base_port, binder_bootstrap=args.binder_bootstrap,
                       grant_verifier=grant_verifier, app_package=args.app_package)
    if args.operation == "acquire":
        result = pool.acquire(args.session_id, args.owner_id, args.generation, args.mode, grant)
    elif args.operation == "release":
        result = pool.release(args.session_id, args.owner_id, args.generation, grant)
    elif args.operation == "reconnect":
        result = pool.reconnect(args.session_id, args.owner_id, args.generation, grant)
    elif args.operation == "replenish":
        result = Replenisher(pool).replenish(args.target_ready, session_id=args.session_id,
                                             owner_id=args.owner_id, generation=args.generation,
                                             grant=grant)
    elif args.operation == "repair":
        result = pool.repair(args.slot_id, grant)
    elif args.operation == "recover":
        result = pool.recover_stale(args.slot_id, grant)
    elif args.operation == "template":
        result = pool.create_template(grant=grant, source_sha=args.source_sha, app_sha=args.app_sha,
                                      agent_sha=args.agent_sha, fixture_sha=args.fixture_sha)
    else:
        result = pool.shrink_idle(min_ready=args.min_ready)
    print(json.dumps(result, sort_keys=True))
    return 0


__all__ = ["MODES", "PoolError", "PoolState", "SlotSpec", "CloneEngine", "CloneResult", "PressureMonitor",
           "RedroidPool", "Replenisher", "GrantChannel", "artifact_key", "validate_request", "read_grant",
           "authorized_main", "private_channel_grant_verifier"]


if __name__ == "__main__":
    raise SystemExit(main())
