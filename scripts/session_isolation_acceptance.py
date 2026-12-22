"""Synthetic lease-root and bundle-identity fixture for session acceptance tests.

This module intentionally has no device, ADB, network, credential, or process
discovery behavior.  It models the private roots and safe app marker that a
backend receives after the Rust lease authority has admitted a session.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat


class IsolationError(RuntimeError):
    pass


_BUNDLE_RE = re.compile(r"^[A-Za-z0-9_.-]{3,255}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_ROOT_NAMES = ("app", "metro", "mock", "reverse", "evidence")


@dataclass(frozen=True)
class SessionRoots:
    base: Path
    app: Path
    metro: Path
    mock: Path
    reverse: Path
    evidence: Path


def _private_directory(path: Path, *, create: bool = True) -> Path:
    if create:
        path.mkdir(mode=0o700, parents=False, exist_ok=True)
    try:
        info = path.lstat()
    except OSError as exc:
        raise IsolationError(f"missing lease root: {path}") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise IsolationError("lease data root is not a directory")
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise IsolationError("lease data root is not private")
    return path


def roots(lease_root: Path) -> SessionRoots:
    """Create the five owned development roots below one lease root."""

    base = Path(lease_root).absolute()
    _private_directory(base)
    children = {name: _private_directory(base / name) for name in _ROOT_NAMES}
    return SessionRoots(base=base, **children)


def _validate_identity(bundle_id: str, digest: str) -> None:
    if not _BUNDLE_RE.fullmatch(bundle_id) or "." not in bundle_id:
        raise IsolationError("bundle identity is invalid")
    if not _DIGEST_RE.fullmatch(digest):
        raise IsolationError("bundle digest is invalid")


def bind_bundle_identity(session: SessionRoots, *, bundle_id: str, digest: str) -> dict[str, str]:
    """Bind one synthetic branch/build marker without overwriting another."""

    _validate_identity(bundle_id, digest)
    marker = session.app / "identity.json"
    identity = {"bundle_id": bundle_id, "digest": digest}
    if marker.exists() or marker.is_symlink():
        if marker.is_symlink() or not marker.is_file():
            raise IsolationError("bundle identity marker is not a private file")
        info = marker.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise IsolationError("bundle identity marker is not private")
        try:
            observed = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise IsolationError("bundle identity marker is invalid") from exc
        if observed != identity:
            raise IsolationError("bundle identity differs from the session plan")
        return identity

    payload = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(marker, flags, 0o600)
    except FileExistsError as exc:
        raise IsolationError("bundle identity marker was concurrently created") from exc
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        marker.unlink(missing_ok=True)
        raise
    return identity


def assert_bundle_identity(session: SessionRoots, *, expected: str, observed: str) -> None:
    _validate_identity(expected, hashlib.sha256(b"synthetic").hexdigest())
    _validate_identity(observed, hashlib.sha256(b"synthetic").hexdigest())
    marker = session.app / "identity.json"
    if not marker.is_file() or marker.is_symlink():
        raise IsolationError("bundle identity has not been bound")
    try:
        identity = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise IsolationError("bundle identity marker is invalid") from exc
    if (
        not isinstance(identity, dict)
        or not isinstance(identity.get("bundle_id"), str)
        or not isinstance(identity.get("digest"), str)
    ):
        raise IsolationError("bundle identity marker is invalid")
    _validate_identity(identity["bundle_id"], identity["digest"])
    if identity.get("bundle_id") != expected or observed != expected:
        raise IsolationError("bundle identity differs from the session plan")


def write_mock_epoch(session: SessionRoots, epoch: str) -> Path:
    """Write a synthetic mock epoch; no auth material is accepted or stored."""

    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", epoch):
        raise IsolationError("mock epoch is invalid")
    marker = session.mock / "epoch"
    if marker.exists() or marker.is_symlink():
        raise IsolationError("mock epoch already exists")
    marker.write_text(epoch, encoding="ascii")
    marker.chmod(0o600)
    return marker
