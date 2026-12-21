"""Read-only shared cache policy for private iOS/x86Sim sessions.

The shared directory is input only.  Every session receives a new 0700 upper
directory and this module copies regular, allowlisted files with no-follow
opens while checking that a source did not change during the copy.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any, Mapping


class CacheError(ValueError):
    """The cache is unsafe, unmarked, or does not match the requested input."""


MAX_JSON_BYTES = 64 * 1024
COPY_CHUNK = 64 * 1024
MARKER_KEYS = frozenset(
    {"source_sha", "lockfile_digest", "toolchain", "platform", "x86sim_version", "artifacts"}
)
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_HEX = re.compile(r"[0-9a-fA-F]+\Z")
_DIGEST = re.compile(r"[0-9a-fA-F]{64}\Z")


def _validate_regular(info: os.stat_result, *, label: str) -> os.stat_result:
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise CacheError(f"{label} must be a regular file")
    if info.st_uid != os.getuid():
        raise CacheError(f"{label} is not owned by the current user")
    if info.st_mode & 0o022:
        raise CacheError(f"{label} is writable by group or other users")
    return info


def _regular(path: Path, *, label: str) -> os.stat_result:
    try:
        info = path.lstat()
    except OSError as exc:
        raise CacheError(f"{label} is unavailable") from exc
    return _validate_regular(info, label=label)


def _directory(path: Path, *, label: str, create: bool = False, empty: bool = False) -> None:
    if path.is_symlink():
        raise CacheError(f"{label} must not be a symlink")
    if create and not path.exists():
        path.mkdir(mode=0o700, parents=True)
    if not path.is_dir():
        raise CacheError(f"{label} must be a directory")
    info = path.stat()
    if info.st_uid != os.getuid() or (info.st_mode & 0o777) != 0o700:
        raise CacheError(f"{label} must be a mode 0700 directory owned by the current user")
    if empty and any(path.iterdir()):
        raise CacheError(f"{label} must be empty")


def read_private_json(path: Path) -> dict[str, Any]:
    """Read a bounded, owned, non-symlink JSON object without following races."""

    path = Path(path)
    info = _regular(path, label="JSON file")
    if info.st_size > MAX_JSON_BYTES:
        raise CacheError("JSON file exceeds the size limit")

    class _Pairs(list):
        pass

    def pairs(items):
        keys = [key for key, _ in items]
        if len(set(keys)) != len(keys):
            raise CacheError("JSON object contains duplicate keys")
        return dict(items)

    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        opened = os.fstat(fd)
        if _identity(opened) != _identity(info):
            raise CacheError("JSON file changed before read")
        with os.fdopen(fd, "rb") as stream:
            fd = None
            raw = stream.read(MAX_JSON_BYTES + 1)
        if len(raw) > MAX_JSON_BYTES:
            raise CacheError("JSON file exceeds the size limit")
        final = _regular(path, label="JSON file")
        if _identity(final) != _identity(info):
            raise CacheError("JSON file changed during read")
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    except CacheError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CacheError("JSON file is malformed") from exc
    finally:
        if fd is not None:
            os.close(fd)
    if not isinstance(value, dict):
        raise CacheError("JSON marker must be an object")
    return value


def _marker(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != MARKER_KEYS:
        raise CacheError("cache marker has missing or unknown fields")
    source_sha = value["source_sha"]
    if (
        not isinstance(source_sha, str)
        or len(source_sha) not in {40, 64}
        or not _HEX.fullmatch(source_sha)
    ):
        raise CacheError("cache marker source_sha is invalid")
    lockfile_digest = value["lockfile_digest"]
    if not isinstance(lockfile_digest, str) or not _DIGEST.fullmatch(lockfile_digest):
        raise CacheError("cache marker lockfile_digest is invalid")
    for key in ("toolchain", "platform", "x86sim_version"):
        item = value[key]
        if not isinstance(item, str) or not item or len(item) > 256:
            raise CacheError(f"cache marker {key} is invalid")
    artifacts = value["artifacts"]
    if not isinstance(artifacts, Mapping):
        raise CacheError("cache marker artifacts must be an object")
    clean_artifacts: dict[str, str] = {}
    for name, digest in artifacts.items():
        if not isinstance(name, str) or not _NAME.fullmatch(name) or name == "CACHE.json":
            raise CacheError("cache marker contains an unsafe artifact name")
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise CacheError(f"cache marker digest for {name!r} is invalid")
        clean_artifacts[name] = digest.lower()
    return {
        "source_sha": source_sha.lower(),
        "lockfile_digest": lockfile_digest.lower(),
        "toolchain": value["toolchain"],
        "platform": value["platform"],
        "x86sim_version": value["x86sim_version"],
        "artifacts": clean_artifacts,
    }


def _identity(info: os.stat_result) -> tuple[int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def copy_no_follow(source: Path, destination: Path) -> None:
    """Copy one regular file in bounded chunks while detecting source changes."""

    source = Path(source)
    destination = Path(destination)
    initial = _regular(source, label="cache source")
    parent = destination.parent
    _directory(parent, label="cache destination parent")
    if destination.exists() or destination.is_symlink():
        raise CacheError("cache destination already exists")
    source_fd = None
    destination_fd = None
    copied = False
    copied_digest = hashlib.sha256()
    try:
        source_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        source_fd = os.open(source, source_flags)
        opened = os.fstat(source_fd)
        if _identity(opened) != _identity(initial):
            raise CacheError("cache source changed before copy")
        destination_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        destination_fd = os.open(destination, destination_flags, 0o600)
        with os.fdopen(source_fd, "rb") as src:
            source_fd = None
            with os.fdopen(destination_fd, "wb") as dst:
                destination_fd = None
                while True:
                    chunk = src.read(COPY_CHUNK)
                    if not chunk:
                        break
                    dst.write(chunk)
                    copied_digest.update(chunk)
                dst.flush()
                os.fsync(dst.fileno())
        final = _regular(source, label="cache source")
        if _identity(final) != _identity(initial):
            raise CacheError("cache source changed during copy")
        if _sha256(source) != copied_digest.hexdigest():
            raise CacheError("cache source content changed during copy")
        copied = True
    except OSError as exc:
        raise CacheError("cache copy failed") from exc
    finally:
        if source_fd is not None:
            os.close(source_fd)
        if destination_fd is not None:
            os.close(destination_fd)
        if not copied and destination.exists() and destination.is_file():
            try:
                # A failed source-change check must not leave an artifact that
                # a later operation could mistake for complete.
                destination.unlink()
            except OSError:
                pass


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(COPY_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def stage_read_only_cache(shared: Path, private: Path, expected: Mapping[str, Any]) -> dict[str, Any]:
    """Stage a verified shared cache into a new private writable directory."""

    shared = Path(shared)
    private = Path(private)
    _directory(shared, label="shared cache")
    _directory(private, label="private cache", empty=True)
    expected_marker = _marker(expected)
    marker_path = shared / "CACHE.json"
    actual_marker = _marker(read_private_json(marker_path))
    if actual_marker != expected_marker:
        raise CacheError("cache identity mismatch")

    names = {path.name for path in shared.iterdir()}
    expected_names = {"CACHE.json", *actual_marker["artifacts"]}
    if names != expected_names:
        raise CacheError("cache contains an unknown or missing entry")
    for path in sorted(shared.iterdir(), key=lambda item: item.name):
        if path.name == "CACHE.json":
            continue
        _regular(path, label=f"cache entry {path.name}")
        if _sha256(path) != actual_marker["artifacts"][path.name]:
            raise CacheError(f"cache artifact digest mismatch for {path.name!r}")

    copy_no_follow(marker_path, private / "CACHE.json")
    copied: dict[str, str] = {}
    for name in sorted(actual_marker["artifacts"]):
        copy_no_follow(shared / name, private / name)
        copied[name] = _sha256(private / name)
    digest = hashlib.sha256()
    copied["CACHE.json"] = _sha256(private / "CACHE.json")
    for name in sorted(copied):
        digest.update(name.encode("utf-8"))
        digest.update(bytes.fromhex(copied[name]))
    return {
        "source_sha": actual_marker["source_sha"],
        "shared_read_only": True,
        "private_sha256": digest.hexdigest(),
    }

