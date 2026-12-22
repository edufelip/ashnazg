"""Read-only status bridge for an already-owned Linux x86Sim session.

The Rust MCP provider owns UI actions.  This small Python boundary owns only
the compatibility harness' two read-only commands (``session status`` and
``session tree``) and projects their observations through the schema-1 status
contract.  It never starts, stops, installs, launches, taps, types, or
screenshots a session.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
from typing import Any, Mapping

try:
    from .session_status import (
        StatusError,
        produce_x86sim_session_status,
        serialize_status,
    )
except ImportError:  # pragma: no cover - direct script execution
    from session_status import StatusError, produce_x86sim_session_status, serialize_status


MAX_OUTPUT_BYTES = 64 * 1024
DEFAULT_TIMEOUT_SECONDS = 60.0
READ_ONLY_COMMANDS = frozenset({"status", "tree"})
MODES = ("fresh", "retained", "quickboot", "pool", "relaunch", "reuse", "interactive")
SIGNED_OUT_ENVIRONMENT = frozenset(
    {"ASHNAZG_TOKEN", "ANDROID_SERIAL", "ASHNAZG_ADB", "ADB", "AUTH_TOKEN", "ACCESS_TOKEN", "TOKEN"}
)


class LinuxIosError(ValueError):
    """The read-only x86Sim boundary could not produce a safe observation."""


def _private_directory(path: Path, label: str) -> Path:
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise LinuxIosError(f"{label} is unavailable") from exc
    if stat.S_ISLNK(metadata.st_mode):
        raise LinuxIosError(f"{label} must not be a symlink")
    if not stat.S_ISDIR(metadata.st_mode):
        raise LinuxIosError(f"{label} must be a directory")
    if metadata.st_uid != os.getuid() or stat.S_IMODE(metadata.st_mode) != 0o700:
        raise LinuxIosError(f"{label} must be owned by the current user with mode 0700")
    try:
        return path.resolve(strict=True)
    except OSError as exc:
        raise LinuxIosError(f"{label} cannot be resolved") from exc


def _controller_path(value: str | Path) -> Path:
    requested = str(value)
    candidate = Path(requested)
    if not candidate.is_absolute() and candidate.parent == Path(".") and requested == candidate.name:
        found = shutil.which(requested)
        if found is None:
            raise LinuxIosError("x86Sim controller is unavailable")
        candidate = Path(found)
    try:
        metadata = candidate.lstat()
    except OSError as exc:
        raise LinuxIosError("x86Sim controller is unavailable") from exc
    if stat.S_ISLNK(metadata.st_mode):
        raise LinuxIosError("x86Sim controller must not be a symlink")
    if not stat.S_ISREG(metadata.st_mode) or not os.access(candidate, os.X_OK):
        raise LinuxIosError("x86Sim controller must be an executable regular file")
    try:
        return candidate.resolve(strict=True)
    except OSError as exc:
        raise LinuxIosError("x86Sim controller cannot be resolved") from exc


class X86SimSessionController:
    """Invoke only the existing x86Sim ``session status/tree`` interface."""

    def __init__(
        self,
        controller: str | Path,
        root: str | Path,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 300:
            raise LinuxIosError("x86Sim command timeout is out of bounds")
        self.controller = _controller_path(controller)
        self.root = _private_directory(Path(root), "x86Sim trial root")
        self.timeout = float(timeout)

    def _read_only(self, command: str) -> Mapping[str, Any]:
        if command not in READ_ONLY_COMMANDS:
            raise LinuxIosError("unsupported Linux iOS status command")
        argv = [
            str(self.controller),
            "x86sim",
            "--root",
            str(self.root),
            "session",
            command,
        ]
        environment = os.environ.copy()
        for key in SIGNED_OUT_ENVIRONMENT:
            environment.pop(key, None)
        environment["X86SIM_TRIAL_ROOT"] = str(self.root)
        try:
            process = subprocess.Popen(
                argv,
                cwd=self.root,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            stdout, _stderr = process.communicate(timeout=self.timeout)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            process.communicate()
            raise LinuxIosError("x86Sim read-only command exceeded its deadline") from exc
        except OSError as exc:
            raise LinuxIosError("x86Sim read-only command could not start") from exc
        if len(stdout) > MAX_OUTPUT_BYTES:
            raise LinuxIosError("x86Sim read-only output exceeds the limit")
        if process.returncode != 0:
            raise LinuxIosError("x86Sim read-only command failed")
        try:
            value = json.loads(stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LinuxIosError("x86Sim read-only output was not valid JSON") from exc
        if not isinstance(value, Mapping):
            raise LinuxIosError("x86Sim read-only output must be an object")
        return value

    def status(self) -> Mapping[str, Any]:
        return self._read_only("status")

    def tree(self) -> Mapping[str, Any]:
        return self._read_only("tree")


def _lease_projection(lease: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(lease, Mapping):
        raise LinuxIosError("lease identity must be an object")
    required = ("session_id", "generation", "owner_id", "mode")
    if any(key not in lease for key in required):
        raise LinuxIosError("lease identity is missing a required field")
    if "backend" in lease and lease["backend"] != "x86sim":
        raise LinuxIosError("Linux iOS status requires an x86sim lease")
    projection = {key: lease[key] for key in required}
    if "expires_at" in lease:
        projection["expires_at"] = lease["expires_at"]
    return projection


def read_status(
    controller: X86SimSessionController,
    lease: Mapping[str, Any],
    *,
    target: str | None = None,
    reserve: Mapping[str, Any] | None = None,
    cleanup: Mapping[str, Any] | None = None,
    build: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Read and normalize one existing session without causing side effects."""

    lease = _lease_projection(lease)
    if reserve is None:
        # Admission is intentionally not inferred from a successful session
        # command.  ``False`` is an explicit unknown/not-admitted observation.
        reserve = {"admitted": False}
    if cleanup is None:
        cleanup = {"state": "pending"}
    # Validate all caller-owned contract values before touching the existing
    # session interface.  The synthetic unknown observation is never returned;
    # it only exercises the same strict producer/serializer boundary.
    try:
        produce_x86sim_session_status(
            lease,
            session={"state": "unknown"},
            reserve=reserve,
            cleanup=cleanup,
            target=target,
            build=build,
        )
    except StatusError as exc:
        raise LinuxIosError(str(exc)) from exc
    session = controller.status()
    state = session.get("state") if isinstance(session, Mapping) else None
    tree = (
        controller.tree()
        if target is not None and isinstance(state, str) and state.lower() == "running"
        else None
    )
    try:
        return produce_x86sim_session_status(
            lease,
            session=session,
            reserve=reserve,
            cleanup=cleanup,
            tree=tree,
            target=target,
            build=build,
        )
    except StatusError as exc:
        raise LinuxIosError(str(exc)) from exc


def read_tree(controller: X86SimSessionController) -> dict[str, Any]:
    """Return the raw bounded tree for callers that explicitly request it."""

    tree = dict(controller.tree())
    elements = tree.get("elements")
    if not isinstance(elements, list):
        raise LinuxIosError("x86Sim tree observation omitted elements")
    if len(elements) > 4096:
        raise LinuxIosError("x86Sim tree contains too many elements")
    return tree


def _json_object(value: str | None, label: str) -> dict[str, Any] | None:
    if value is None:
        return None
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError as exc:
        raise LinuxIosError(f"{label} is not valid JSON") from exc
    if not isinstance(decoded, Mapping):
        raise LinuxIosError(f"{label} must be a JSON object")
    return dict(decoded)


def _status_from_args(args: argparse.Namespace, controller: X86SimSessionController) -> dict[str, Any]:
    lease: dict[str, Any] = {
        "session_id": args.session_id,
        "generation": args.generation,
        "owner_id": args.owner_id,
        "mode": args.mode,
    }
    if args.expires_at is not None:
        lease["expires_at"] = args.expires_at
    build = _json_object(args.build_json, "build")
    reserve = _json_object(args.reserve_json, "reserve")
    cleanup = _json_object(args.cleanup_json, "cleanup")
    return read_status(
        controller,
        lease,
        target=args.target,
        reserve=reserve,
        cleanup=cleanup,
        build=build,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="read and normalize session status")
    status.add_argument("--controller", default="ashnazg")
    status.add_argument("--root", type=Path, required=True)
    status.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    status.add_argument("--session-id", required=True)
    status.add_argument("--generation", type=int, required=True)
    status.add_argument("--owner-id", required=True)
    status.add_argument("--mode", choices=MODES, default="interactive")
    status.add_argument("--target")
    status.add_argument("--expires-at")
    status.add_argument("--build-json")
    status.add_argument("--reserve-json")
    status.add_argument("--cleanup-json")

    tree = sub.add_parser("tree", help="read the bounded raw accessibility tree")
    tree.add_argument("--controller", default="ashnazg")
    tree.add_argument("--root", type=Path, required=True)
    tree.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        controller = X86SimSessionController(args.controller, args.root, timeout=args.timeout)
        if args.command == "status":
            result = _status_from_args(args, controller)
            print(serialize_status(result))
        else:
            result = read_tree(controller)
            print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        return 0
    except (LinuxIosError, StatusError) as exc:
        parser.error(str(exc))
    return 2


if __name__ == "__main__":  # pragma: no cover - exercised through the CLI tests
    raise SystemExit(main())
