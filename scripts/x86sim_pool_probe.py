"""Private, help-derived x86Sim pool probe.

The probe first attests the pinned binary, help, command spelling, and private
paths.  Unit tests use a fake executable; a live invocation never selects an
existing interactive x86Sim namespace.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import time
from pathlib import Path
from typing import Any, Mapping

if __package__:
    from .session_status import produce_x86sim_status
else:
    from session_status import produce_x86sim_status


class PoolProbeError(ValueError):
    """The pool command or isolation precondition was not safe to run."""


COMMANDS = ("up", "take", "status", "release_reset_erase", "down_delete")
MAX_OUTPUT_BYTES = 64 * 1024
DEFAULT_VERSION = "0.13.1"
_SHELL_META = frozenset(";|&`$><")


def _private_directory(path: Path, *, create: bool = False) -> None:
    if path.is_symlink():
        raise PoolProbeError("pool root must not be a symlink")
    if create and not path.exists():
        path.mkdir(mode=0o700, parents=True)
    if not path.is_dir():
        raise PoolProbeError("pool root must be a directory")
    info = path.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise PoolProbeError("pool root must be owned by current user with mode 0700")


def private_pool_environment(root: Path) -> dict[str, str]:
    """Return only fresh mutable paths below ``root``."""

    root = Path(root)
    if root.is_symlink():
        raise PoolProbeError("pool root must not be a symlink")
    root = root.resolve(strict=True)
    _private_directory(root)
    paths = {
        "HOME": root / "home",
        "XDG_DATA_HOME": root / "xdg-data",
        "XDG_CONFIG_HOME": root / "xdg-config",
        "XDG_CACHE_HOME": root / "xdg-cache",
        "X86SIM_DATA": root / "engine" / "data",
        "X86SIM_CACHE": root / "engine" / "cache",
    }
    engine = root / "engine"
    engine.mkdir(mode=0o700, exist_ok=True)
    if engine.is_symlink() or stat.S_IMODE(engine.stat().st_mode) != 0o700:
        raise PoolProbeError("pool engine root is not private")
    for path in paths.values():
        if path.is_symlink():
            raise PoolProbeError("pool environment path is not private")
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.stat().st_uid != os.getuid() or stat.S_IMODE(path.stat().st_mode) != 0o700:
            raise PoolProbeError("pool environment path is not private")
    # Do not inherit caller credentials, PATH, or the interactive namespace.
    return {key: str(path) for key, path in paths.items()}


def _validate_argv(argv: list[str] | tuple[str, ...]) -> list[str]:
    if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(item, str) and item for item in argv):
        raise PoolProbeError("pool command must be a non-empty argv list")
    if any(any(char in item for char in _SHELL_META) for item in argv):
        raise PoolProbeError("pool command contains a shell metacharacter")
    return list(argv)


def _validate_documented(documented: Mapping[str, Any]) -> dict[str, list[str]]:
    if not isinstance(documented, Mapping) or set(documented) != set(COMMANDS):
        raise PoolProbeError("documented pool commands are incomplete")
    paths = {
        "up": ("pool", "up"),
        "take": ("pool", "take"),
        "status": ("pool", "status"),
        "release_reset_erase": ("pool", "release"),
        "down_delete": ("pool", "down"),
    }
    result: dict[str, list[str]] = {}
    for name in COMMANDS:
        argv = _validate_argv(documented[name])
        if tuple(argv[:2]) != paths[name]:
            raise PoolProbeError(f"documented {name} command has an unexpected path")
        if name in {"up", "take", "status"} and "--json" not in argv:
            raise PoolProbeError(f"documented {name} command must request the schema-1 JSON receipt")
        if name == "down_delete" and "--delete" not in argv:
            raise PoolProbeError("documented down command must include --delete")
        suffix = (["--json"] if name in {"up", "take", "status"}
                  else ["--delete"] if name == "down_delete" else [])
        if argv != [*paths[name], *suffix]:
            raise PoolProbeError(f"unexpected flags for pinned {name} command")
        result[name] = argv
    return result


def _json_shape(stdout: str) -> dict[str, Any]:
    if len(stdout.encode("utf-8", errors="replace")) > MAX_OUTPUT_BYTES:
        return {"kind": "oversized"}
    if not stdout.strip():
        return {"kind": "empty"}
    try:
        value = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return {"kind": "text"}
    if isinstance(value, dict):
        return {"kind": "object", "keys": sorted(str(key) for key in value)}
    if isinstance(value, list):
        return {"kind": "array", "length": len(value)}
    return {"kind": type(value).__name__}


def record_pool_command(argv: list[str], completed: Any) -> dict[str, Any]:
    """Project a completed subprocess into bounded receipt metadata."""

    argv = _validate_argv(argv)
    stdout = getattr(completed, "stdout", "")
    if not isinstance(stdout, str):
        stdout = ""
    elapsed = getattr(completed, "elapsed_ms", getattr(completed, "duration_ms", 0))
    if isinstance(elapsed, bool) or not isinstance(elapsed, (int, float)) or elapsed < 0:
        elapsed = 0
    return {"argv": argv, "exit_code": int(getattr(completed, "returncode", 1)), "duration_ms": round(elapsed), "json_shape": _json_shape(stdout)}


def _journal(root: Path, record: dict[str, Any]) -> None:
    """Retain private command metadata even on a later malformed response."""
    flags = os.O_APPEND | os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(root / "commands.jsonl", flags, 0o600), "a") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise PoolProbeError("unsafe command journal")
        stream.write(json.dumps(record, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def _invoke(cli: Path, argv: list[str], *, root: Path, timeout: float = 120.0) -> tuple[dict[str, Any], Any, str, str]:
    argv = _validate_argv(argv)
    root = Path(root)
    if root.is_symlink():
        raise PoolProbeError("pool root must not be a symlink")
    root = root.resolve(strict=True)
    _private_directory(root)
    cli = Path(cli)
    if cli.is_symlink() or not cli.is_file():
        raise PoolProbeError("x86sim binary must be a regular file")
    started = time.monotonic()
    try:
        completed = subprocess.run(
            [str(cli.resolve(strict=True)), *argv],
            cwd=root,
            env={**private_pool_environment(root), "X86SIM_MIN_FREE_MEM": "6G", "X86SIM_MAX_DEVICES": "1",
                 "X86SIM_MEM_MAX": "12G", "X86SIM_DEVICE_SWAP": "off",
                 "X86SIM_DARLING_MODE": "userns"},
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        _journal(root, {"argv": argv, "failure": type(exc).__name__})
        raise PoolProbeError(f"pool command failed: {type(exc).__name__}") from exc
    stdout, stderr = completed.stdout, completed.stderr
    if len(stdout.encode("utf-8", errors="replace")) > MAX_OUTPUT_BYTES or len(stderr.encode("utf-8", errors="replace")) > MAX_OUTPUT_BYTES:
        _journal(root, {"argv": argv, "failure": "output-limit", "exit_code": completed.returncode})
        raise PoolProbeError("pool command output exceeds the limit")
    record = {
        "argv": argv,
        "exit_code": completed.returncode,
        "duration_ms": round(max(time.monotonic() - started, 0.0) * 1000),
        "json_shape": _json_shape(stdout),
    }
    _journal(root, record)
    try:
        output = json.loads(stdout) if stdout.strip() else None
    except json.JSONDecodeError:
        output = None
    return record, output, stdout, stderr


def run_pool(cli: Path, argv: list[str], *, root: Path, timeout: float = 120.0) -> dict[str, Any]:
    record, _, _, _ = _invoke(cli, argv, root=root, timeout=timeout)
    return record


def _command(cli: Path, root: Path, prefix: list[str], *, extra: list[str] = ()) -> tuple[dict[str, Any], Any]:
    record, output, _, _ = _invoke(cli, [*prefix, *extra], root=root)
    if record["exit_code"] != 0:
        raise PoolProbeError("pool command exited nonzero")
    if output is None:
        raise PoolProbeError("pool command did not return bounded JSON")
    return record, output


def _marker_absent(output: Mapping[str, Any]) -> bool:
    return output.get("marker_present") is False or output.get("marker_absent") is True or output.get("reset_marker_absent") is True


def _take(cli: Path, root: Path, prefix: list[str]) -> tuple[dict[str, Any], str, str, str, str | None]:
    record, output = _command(cli, root, prefix)
    if not isinstance(output, Mapping):
        raise PoolProbeError("pool take did not return a lease object")
    member_id = output.get("id")
    lease_token = output.get("lease_id", output.get("lease"))
    identity = member_id if member_id is not None else lease_token
    phone = output.get("phone", output.get("device"))
    path = output.get("path")
    if not isinstance(identity, str) or not identity or not isinstance(phone, str) or not phone or not isinstance(path, str) or not path:
        raise PoolProbeError("pool take returned incomplete lease identity or path")
    try:
        # The real 0.13.1 receipt reports the member directory. It has
        # no marker field. Require an existing, private, non-aliased child.
        member = Path(path)
        resolved = member.resolve(strict=True)
        inside = resolved.relative_to(root.resolve(strict=True) / "engine" / "data")
        if (not inside.parts or resolved != member or not resolved.is_dir()
                or resolved.stat().st_uid != os.getuid() or resolved.stat().st_mode & 0o022):
            raise PoolProbeError("unsafe member directory")
    except (OSError, ValueError) as exc:
        raise PoolProbeError("pool take returned a path outside the private scenario root") from exc
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", phone):
        raise PoolProbeError("unsafe phone name")
    if output.get("marker_present", False) is not False:
        raise PoolProbeError("pool take reported a retained marker")
    if member_id is not None and lease_token is not None and not isinstance(lease_token, str):
        raise PoolProbeError("pool take returned an invalid lease token")
    return record, identity, phone, path, lease_token if isinstance(lease_token, str) else None


def _release(cli: Path, root: Path, prefix: list[str], phone: str) -> dict[str, Any]:
    # x86Sim's release has no JSON schema: the action is acknowledged on
    # stderr and pool-status --json is the independent reset/marker receipt.
    extra = [phone] if "--reset" in prefix else [phone, "--reset", "erase"]
    record, output, _, _ = _invoke(cli, [*prefix, *extra], root=root)
    if record["exit_code"] != 0:
        raise PoolProbeError("pool release exited nonzero")
    if output is not None and isinstance(output, Mapping) and not _marker_absent(output):
        raise PoolProbeError("pool release reported a retained marker")
    return record


def _down(cli: Path, root: Path, prefix: list[str]) -> dict[str, Any]:
    _check_owner(root)
    record, _, _, _ = _invoke(cli, prefix, root=root)
    if record["exit_code"] != 0:
        raise PoolProbeError("pool down --delete exited nonzero")
    return record


def _status_entries(output: Mapping[str, Any]) -> tuple[str, list[Mapping[str, Any]]]:
    for key in ("active_leases", "active", "leases", "members"):
        value = output.get(key)
        if value is not None:
            if not isinstance(value, list) or not all(isinstance(item, Mapping) for item in value):
                raise PoolProbeError("pool status has an invalid lease list")
            return key, list(value)
    raise PoolProbeError("pool status did not expose an inspectable lease list")


def _entry_active(entry: Mapping[str, Any], source: str) -> bool:
    for key in ("active", "held", "leased"):
        if key in entry:
            if not isinstance(entry[key], bool):
                raise PoolProbeError("pool status active marker is not boolean")
            return entry[key]
    state = entry.get("state", entry.get("status"))
    if isinstance(state, str):
        normalized = state.lower()
        if normalized in {"free", "idle", "released", "ready"}:
            return False
        if normalized in {"active", "held", "leased", "taken", "busy"}:
            return True
    if source in {"active_leases", "active"}:
        return True
    return any(key in entry for key in ("lease_id", "lease", "holder", "owner"))


def _entry_identifiers(entry: Mapping[str, Any]) -> set[str]:
    result: set[str] = set()
    for key in ("id", "lease_id", "lease", "handle", "phone", "device"):
        value = entry.get(key)
        if isinstance(value, str) and value:
            result.add(value)
    return result


def _active_entries(output: Mapping[str, Any]) -> tuple[str, list[Mapping[str, Any]]]:
    source, entries = _status_entries(output)
    return source, [entry for entry in entries if _entry_active(entry, source)]


def _status(cli: Path, root: Path, prefix: list[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    record, output = _command(cli, root, prefix)
    if not isinstance(output, Mapping):
        raise PoolProbeError("pool status did not return an object")
    return record, dict(output)


def _assert_active_status(output: Mapping[str, Any], *, phone: str, identity: str, ready: bool = False) -> None:
    _, entries = _active_entries(output)
    matches = [entry for entry in entries if {phone, identity} & _entry_identifiers(entry)]
    if (len(matches) != 1 or matches[0].get("phone", matches[0].get("device")) != phone
            or matches[0].get("id", matches[0].get("lease_id", matches[0].get("lease"))) != identity):
        raise PoolProbeError("pool status did not show the expected active lease")
    match = matches[0]
    if ready:
        state = match.get("state", match.get("status"))
        if (match.get("hung", False) is not False or match.get("parked", False) is not False or
                match.get("ready", match.get("input_ready", state in {"ready", "home", "booted"})) is not True):
            raise PoolProbeError("remaining pool lease did not report readiness")


def _assert_no_active_status(output: Mapping[str, Any], stale: set[str] = frozenset()) -> None:
    _, entries = _active_entries(output)
    if any(stale & _entry_identifiers(entry) for entry in entries):
        raise PoolProbeError("pool status retained a stale lease handle")
    if entries:
        raise PoolProbeError("pool status still reports an active lease")


def _assert_reset_complete(output: Mapping[str, Any], stale: set[str]) -> None:
    """Check a released member's explicit free/reset state when members exist."""

    source, entries = _status_entries(output)
    matches = [entry for entry in entries if stale & _entry_identifiers(entry)]
    if source == "members" and not stale.issubset(set().union(*map(_entry_identifiers, matches))):
        raise PoolProbeError("released pool member is missing")
    if not matches:
        return  # active_leases-only producers already proved the stale handle absent
    for entry in matches:
        if entry.get("state") != "free" or entry.get("holder") not in {None, ""} or entry.get("reset") not in {None, ""}:
            raise PoolProbeError("released pool member still has a stale handle or reset marker")
        if entry.get("ready") is not True:
            raise PoolProbeError("released pool member is not ready after reset")


def _wait_released(
    cli: Path,
    root: Path,
    prefix: list[str],
    stale: set[str],
    records: list[dict[str, Any]],
    *,
    remaining: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """Poll bounded status until a background release reset is complete."""

    deadline = time.monotonic() + 120.0
    last_error: PoolProbeError | None = None
    while True:
        record, status = _status(cli, root, prefix)
        records.append(record)
        try:
            _, entries = _active_entries(status)
            if any(stale & _entry_identifiers(entry) for entry in entries):
                raise PoolProbeError("pool status retained a stale lease handle")
            if remaining is None:
                _assert_no_active_status(status, stale)
            else:
                _assert_active_status(status, phone=remaining[1], identity=remaining[0], ready=True)
            _assert_reset_complete(status, stale)
            return status
        except PoolProbeError as exc:
            last_error = exc
            if time.monotonic() >= deadline:
                raise last_error
            time.sleep(0.5)


def _check_owner(root: Path) -> str:
    _private_directory(root)
    marker = root / ".owner.json"
    if (marker.is_symlink() or not marker.is_file() or marker.stat().st_nlink != 1
            or marker.stat().st_uid != os.getuid() or stat.S_IMODE(marker.stat().st_mode) != 0o600
            or marker.stat().st_size > 128):
        raise PoolProbeError("missing or invalid private scenario owner")
    owner = marker.read_text(encoding="ascii")
    if not re.fullmatch(r"ashnazg-x86sim-pool-v1-[0-9a-f]{32}", owner):
        raise PoolProbeError("scenario owner mismatch")
    return owner


def _prepare_scenario(root: Path) -> None:
    _private_directory(root, create=True)
    allowed = {"home", "xdg-data", "xdg-config", "xdg-cache", "engine", "ios-cache", ".owner.json"}
    unknown = {item.name for item in root.iterdir()} - allowed
    if unknown:
        raise PoolProbeError("pool root contains an unknown entry")
    marker = root / ".owner.json"
    if marker.exists() or marker.is_symlink():
        raise PoolProbeError("scenario owner already exists")
    with marker.open("x", encoding="ascii") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write("ashnazg-x86sim-pool-v1-" + secrets.token_hex(16))


def _stage_cache(shared: Path | None, expected: Mapping[str, Any] | None, root: Path) -> dict[str, Any] | None:
    if (shared is None) != (expected is None):
        raise PoolProbeError("shared cache and cache marker must be supplied together")
    if shared is None:
        return None
    from scripts.ios_cache_policy import CacheError, stage_read_only_cache

    destination = root / "ios-cache"
    destination.mkdir(mode=0o700, exist_ok=True)
    try:
        receipt = stage_read_only_cache(shared, destination, expected)  # type: ignore[arg-type]
    except CacheError as exc:
        raise PoolProbeError("private iOS cache staging failed") from exc
    return {**receipt, "private_path": "ios-cache"}


def _scenario_ready(report: Any, count: int) -> bool:
    """Require the pinned engine's live preflight for this specific private root."""
    if (not isinstance(report, Mapping) or type(report.get("schema")) is not int
            or report["schema"] != 1 or report.get("ready") is not True or report.get("phones") != []):
        return False
    checks = report.get("checks")
    if not isinstance(checks, list) or any(
        not isinstance(row, Mapping) or row.get("level") not in ("ok", "warn") for row in checks
    ):
        return False
    status = report.get("limits")
    if not isinstance(status, Mapping) or status.get("can_boot") is not True:
        return False
    limits, usage = status.get("limits"), status.get("usage")
    if not isinstance(limits, Mapping) or not isinstance(usage, Mapping):
        return False
    reserve, limit, devices = limits.get("min_free_mb"), limits.get("max_devices"), usage.get("devices")
    return (type(reserve) is int and reserve >= 6144
            and type(limit) is int and limit >= count
            and type(devices) is int and devices == 0)


def _check_scenario(cli: Path, root: Path, count: int) -> dict[str, Any]:
    # Check the binary's effective paths in the actual scenario directory,
    # not only the environment we requested during the help preflight.
    record, _, stdout, stderr = _invoke(cli, ["--version"], root=root)
    if record["exit_code"] != 0:
        raise PoolProbeError("cannot verify scenario paths")
    _verify_effective_paths(root, stdout + "\n" + stderr)
    check, report, _, _ = _invoke(cli, ["check", "--json"], root=root)
    if check["exit_code"] != 0 or not _scenario_ready(report, count):
        raise PoolProbeError("private runtime, reserve or device preflight failed before pool allocation")
    return check


def _pool_up(cli: Path, root: Path, prefix: list[str], count: int) -> tuple[dict[str, Any], Any]:
    if any(item.isdigit() for item in prefix[2:]):
        return _command(cli, root, prefix)
    if "--json" in prefix:
        position = prefix.index("--json")
        return _command(cli, root, [*prefix[:position], str(count), *prefix[position:]])
    return _command(cli, root, prefix, extra=[str(count)])


class _Trial:
    """Local lease generations fence operations even when the engine reuses its member ID."""

    def __init__(self, root: Path):
        self.root = root
        self.owner = _check_owner(root)
        self.handles: dict[str, int] = {}
        self.statuses: list[dict[str, Any]] = []

    def observe(self, status, identity, phone):
        _assert_active_status(status, phone=phone, identity=identity, ready=True)
        if phone in self.handles:
            raise PoolProbeError("member is already held")
        generation = len(self.statuses) + 1
        session = hashlib.sha256((self.owner + ":" + identity).encode()).hexdigest()
        reserve = {"admitted": True}
        available = status.get("mem_available_mb")
        if type(available) is int and available >= 0:
            reserve["available_bytes"] = available * 1024**2
        self.statuses.append(produce_x86sim_status(
            {"session_id": session, "owner_id": self.owner, "generation": generation, "mode": "pool"},
            host={"state": "ready", "target": phone}, reserve=reserve, cleanup={"state": "pending"}))
        self.handles[phone] = generation
        return phone, generation

    def current(self, handle):
        return self.owner == _check_owner(self.root) and self.handles.get(handle[0]) == handle[1]

    def release(self, cli, commands, handle):
        if not self.current(handle):
            raise PoolProbeError("refusing to release with a stale pool handle")
        del self.handles[handle[0]]
        return _release(cli, self.root, commands["release_reset_erase"], handle[0])

    def down(self, cli, commands):
        if self.handles or self.owner != _check_owner(self.root):
            raise PoolProbeError("pool identity changed or members still held")
        return _down(cli, self.root, commands["down_delete"])


def _one(cli: Path, root: Path, commands: Mapping[str, list[str]], *, shared_cache: Path | None, cache_expected: Mapping[str, Any] | None) -> dict[str, Any]:
    _prepare_scenario(root)
    trial = _Trial(root)
    records = [_check_scenario(cli, root, 1)]
    cache_receipt = _stage_cache(shared_cache, cache_expected, root)
    if cache_receipt is not None:
        records.append(_check_scenario(cli, root, 1))
    record, _ = _pool_up(cli, root, commands["up"], 1)
    records.append(record)
    record, first_id, first_phone, first_path, first_token = _take(cli, root, commands["take"])
    records.append(record)
    record, status = _status(cli, root, commands["status"])
    records.append(record)
    first = trial.observe(status, first_id, first_phone)
    if not trial.current(first):
        raise PoolProbeError("first handle is no longer current")
    marker = Path(first_path) / (".ashnazg-trial-" + secrets.token_hex(16))
    with marker.open("xb") as stream:
        stream.write(b"previous-generation")
        stream.flush()
        os.fsync(stream.fileno())
    if marker.read_bytes() != b"previous-generation":
        raise PoolProbeError("failed to establish the erase marker")
    records.append(trial.release(cli, commands, first))
    status = _wait_released(cli, root, commands["status"], {first_id, first_phone}, records)
    record, second_id, second_phone, second_path, second_token = _take(cli, root, commands["take"])
    records.append(record)
    if ((first_phone, first_id, first_path) != (second_phone, second_id, second_path)
            or (first_token is not None and first_token == second_token)):
        raise PoolProbeError("reacquired pool member did not get a new lease on the same device")
    record, status = _status(cli, root, commands["status"])
    records.append(record)
    second = trial.observe(status, second_id, second_phone)
    if trial.current(first) or not trial.current(second):
        raise PoolProbeError("first handle survived reacquisition")
    try:
        marker.lstat()
    except FileNotFoundError:
        pass
    else:
        raise PoolProbeError("previous generation marker survived erase")
    records.append(trial.release(cli, commands, second))
    status = _wait_released(cli, root, commands["status"], {first_id, first_phone, second_id, second_phone}, records)
    records.append(trial.down(cli, commands))
    result = {"leases": 1, "reacquired": True, "stale_handle_absent": True, "marker_erased": True,
              "session_status": trial.statuses, "cleanup": "verified", "commands": records}
    if cache_receipt is not None:
        result["cache"] = cache_receipt
    return result


def _two(cli: Path, root: Path, commands: Mapping[str, list[str]], *, shared_cache: Path | None, cache_expected: Mapping[str, Any] | None) -> dict[str, Any]:
    _prepare_scenario(root)
    trial = _Trial(root)
    records = [_check_scenario(cli, root, 2)]
    cache_receipt = _stage_cache(shared_cache, cache_expected, root)
    if cache_receipt is not None:
        records.append(_check_scenario(cli, root, 2))
    record, _ = _pool_up(cli, root, commands["up"], 2)
    records.append(record)
    taken: list[tuple[str, str]] = []
    for _ in range(2):
        record, identity, phone, _, _ = _take(cli, root, commands["take"])
        records.append(record)
        taken.append((identity, phone))
    if len({identity for identity, _ in taken}) != 2 or len({phone for _, phone in taken}) != 2:
        raise PoolProbeError("two-device pool returned duplicate lease or device identities")
    record, status = _status(cli, root, commands["status"])
    records.append(record)
    first, second = [trial.observe(status, identity, phone) for identity, phone in taken]
    first_id, first_phone = taken[0]
    second_id, second_phone = taken[1]
    records.append(trial.release(cli, commands, first))
    record, status = _status(cli, root, commands["status"])
    records.append(record)
    _assert_active_status(status, phone=second_phone, identity=second_id, ready=True)
    # The released member may report ``resetting`` briefly.  Keep polling
    # while requiring the other lease to remain live and ready.
    status = _wait_released(cli, root, commands["status"], {first_id, first_phone}, records, remaining=(second_id, second_phone))
    if any({first_id, first_phone} & _entry_identifiers(entry) for entry in _active_entries(status)[1]):
        raise PoolProbeError("released two-device lease remains active")
    records.append(trial.release(cli, commands, second))
    status = _wait_released(cli, root, commands["status"], {first_id, first_phone, second_id, second_phone}, records)
    records.append(trial.down(cli, commands))
    result = {"leases": 2, "distinct": True, "remaining_ready": True, "stale_handle_absent": True,
              "session_status": trial.statuses, "cleanup": "verified", "commands": records}
    if cache_receipt is not None:
        result["cache"] = cache_receipt
    return result


def _usage_attestation(upstream: Path) -> str:
    usage = Path(upstream) / "docs" / "USAGE.md"
    if usage.is_symlink() or not usage.is_file():
        raise PoolProbeError("pinned upstream docs/USAGE.md is missing or unsafe")
    try:
        return hashlib.sha256(usage.read_bytes()).hexdigest()
    except OSError as exc:
        raise PoolProbeError("pinned upstream USAGE.md cannot be read") from exc


def _private_paths_receipt(root: Path) -> dict[str, str]:
    environment = private_pool_environment(root)
    root = Path(root).resolve(strict=True)
    result: dict[str, str] = {}
    for key, value in environment.items():
        path = Path(value).resolve(strict=True)
        try:
            # The path is safe to publish because it has already been proven
            # below the probe root; callers need the effective value, not just
            # the environment variable name.
            result[key] = str(path)
        except ValueError as exc:
            raise PoolProbeError("effective x86Sim path escaped the private root") from exc
    return result


def _verify_effective_paths(root: Path, output: str) -> None:
    paths = private_pool_environment(root)
    for label, key in (("data", "X86SIM_DATA"), ("cache", "X86SIM_CACHE")):
        matches = re.findall("^" + label + r" (.+)$", output, re.MULTILINE)
        if matches != [paths[key]]:
            raise PoolProbeError("pinned runtime did not confirm its private " + label + " path")


def _preflight(cli: Path, root: Path, commands: Mapping[str, list[str]], *, expected_version: str, usage_sha256: str) -> dict[str, Any]:
    if not isinstance(expected_version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", expected_version):
        raise PoolProbeError("expected x86Sim version must be semantic")
    records: list[dict[str, Any]] = []
    version_text: list[str] = []
    help_text: list[str] = []
    # v0.13.1 parses subcommand arguments as operands. In particular,
    # 'pool up --help' is a device-count error and 'down' can mutate a pool.
    # Its complete pool grammar lives on the one read-only help surface.
    for index, argv in enumerate((
        ["--version"],
        ["--help"],
        ["pool", "--help"],
    )):
        record, _, stdout, stderr = _invoke(cli, argv, root=root)
        if record["exit_code"] != 0:
            raise PoolProbeError("pinned x86Sim version/help attestation failed")
        records.append(record)
        (version_text if index == 0 else help_text).extend((stdout, stderr))
    if not re.search(rf"(?<![0-9]){re.escape(expected_version)}(?![0-9])", "\n".join(version_text)):
        raise PoolProbeError("x86Sim binary version is not the pinned version")
    _verify_effective_paths(root, "\n".join(version_text))
    aggregate_help = "\n".join(help_text[-2:]).lower()
    for token in ("pool", "up", "take", "status", "release", "down", "--delete"):
        if token not in aggregate_help:
            raise PoolProbeError("x86Sim help did not attest every allowed pool command")
    private_paths = _private_paths_receipt(root)
    return {
        "binary_version": expected_version,
        "upstream_usage_sha256": usage_sha256,
        "allowed_commands": {key: list(value) for key, value in commands.items()},
        "help": records,
        "private_paths": private_paths,
        "private_paths_relative": {key: str(Path(value).relative_to(Path(root).resolve(strict=True))) for key, value in private_paths.items()},
    }


def run_probe(
    cli: Path,
    root: Path,
    *,
    count: int,
    documented: dict[str, list[str]],
    count_two: int = 0,
    upstream: Path | None = None,
    expected_version: str = DEFAULT_VERSION,
    shared_cache: Path | None = None,
    cache_expected: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run isolated one-device and optional two-device pool scenarios."""

    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise PoolProbeError("count must be a positive integer")
    if isinstance(count_two, bool) or not isinstance(count_two, int) or count_two < 0:
        raise PoolProbeError("count_two must be a non-negative integer")
    if upstream is None:
        raise PoolProbeError("pinned upstream checkout is required for binary attestation")
    commands = _validate_documented(documented)
    usage_sha256 = _usage_attestation(Path(upstream))
    root = Path(root)
    if root.is_symlink():
        raise PoolProbeError("pool root must not be a symlink")
    root = root.resolve(strict=True)
    _private_directory(root)
    if any(root.iterdir()):
        raise PoolProbeError("pool evaluation root must be a fresh empty directory")
    attestation_root = root / "attestation"
    attestation_root.mkdir(mode=0o700)
    attestation = _preflight(cli, attestation_root, commands, expected_version=expected_version, usage_sha256=usage_sha256)
    one_runs = [
        _one(cli, root / f"one-{attempt}", commands, shared_cache=shared_cache, cache_expected=cache_expected)
        for attempt in range(1, count + 1)
    ]
    result: dict[str, Any] = {
        "attestation": attestation,
        "one": {
            "attempts": count,
            "runs": one_runs,
            "leases": 1,
            "reacquired": all(run["reacquired"] for run in one_runs),
            "cleanup": "verified" if all(run["cleanup"] == "verified" for run in one_runs) else "failed",
        },
    }
    if count_two:
        two_runs = [
            _two(cli, root / f"two-{attempt}", commands, shared_cache=shared_cache, cache_expected=cache_expected)
            for attempt in range(1, count_two + 1)
        ]
        result["two"] = {
            "attempts": count_two,
            "runs": two_runs,
            "leases": 2,
            "distinct": all(run["distinct"] for run in two_runs),
            "remaining_ready": all(run["remaining_ready"] for run in two_runs),
            "cleanup": "verified" if all(run["cleanup"] == "verified" for run in two_runs) else "failed",
        }
    return result


def documented_commands(upstream: Path) -> dict[str, list[str]]:
    """Extract command paths from the pinned USAGE.md Device pool section."""

    usage = Path(upstream) / "docs" / "USAGE.md"
    if usage.is_symlink() or not usage.is_file():
        raise PoolProbeError("pinned upstream docs/USAGE.md is missing or unsafe")
    text = usage.read_text(encoding="utf-8")
    section_start = text.find("## Device pool")
    if section_start < 0:
        raise PoolProbeError("pinned docs do not contain the Device pool section")
    next_section = text.find("\n## ", section_start + 3)
    section = text[section_start : next_section if next_section >= 0 else len(text)]
    found: dict[str, list[str]] = {}
    for line in section.splitlines():
        if "pool up" in line:
            found.setdefault("up", ["pool", "up", "--json"])
        elif "pool take" in line:
            found.setdefault("take", ["pool", "take", "--json"])
        elif "pool status" in line:
            found.setdefault("status", ["pool", "status", "--json"])
        elif "pool release" in line:
            found.setdefault("release_reset_erase", ["pool", "release"])
        elif "pool down" in line and "--delete" in line:
            found.setdefault("down_delete", ["pool", "down", "--delete"])
    return _validate_documented(found)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="evaluate a pinned x86Sim device pool in a private root")
    parser.add_argument("--cli", type=Path, required=True)
    parser.add_argument("--upstream", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--count-two", type=int, default=0)
    parser.add_argument("--expected-version", default=DEFAULT_VERSION)
    args = parser.parse_args(argv)
    receipt = run_probe(
        args.cli,
        args.root,
        count=args.count,
        count_two=args.count_two,
        documented=documented_commands(args.upstream),
        upstream=args.upstream,
        expected_version=args.expected_version,
    )
    print(json.dumps(receipt, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
