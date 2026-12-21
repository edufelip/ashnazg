"""Read-only Android Emulator cold/Quick Boot baseline tooling.

This module plans and records a baseline; it does not make an AVD writable.
The normal CLI is intentionally blocked unless ``--allow-execution`` is
provided.  Unit tests can inject a runner and exercise parsing without an
emulator, ADB, or a device operation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence


MAX_CONFIG_BYTES = 256 * 1024
MAX_LOG_BYTES = 2 * 1024 * 1024
MAX_INSTANCES = 4
MAX_STAGE_FILES = 20_000
MAX_STAGE_BYTES = 2 * 1024**4
MAX_TELEMETRY_BYTES = 16 * 1024
MAX_LOG_EVIDENCE_BYTES = 4 * 1024
MAX_LOG_EVIDENCE_LINES = 16


class AvdBaselineError(ValueError):
    """The AVD source or baseline evidence is incomplete or unsafe."""


Runner = Callable[[Sequence[str]], Any]


def _bounded(value: Any, limit: int = MAX_LOG_BYTES) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    return str(value)[:limit]


def _regular_dir(path: Path, label: str) -> Path:
    path = Path(path)
    if path.is_symlink() or not path.is_dir():
        raise AvdBaselineError(f"{label} must be a regular directory")
    try:
        if path.stat().st_uid != os.getuid():
            raise AvdBaselineError(f"{label} is not owned by the current user")
    except OSError as exc:
        raise AvdBaselineError(f"cannot inspect {label}") from exc
    return path


def _regular_file(path: Path, label: str) -> Path:
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise AvdBaselineError(f"{label} must be a regular file")
    return path


def sha256_file(path: Path, *, limit: int | None = None) -> str:
    path = _regular_file(path, "input")
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            total += len(chunk)
            if limit is not None and total > limit:
                raise AvdBaselineError("input exceeds inspection bound")
            digest.update(chunk)
    return digest.hexdigest()


def parse_emulator_log(log: str) -> dict[str, object]:
    """Parse only explicit markers; unknown readiness remains unknown."""

    text = _bounded(log)
    mode_match = re.search(r"\bmode\s*[:=]?\s*(cold|quick_boot)\b", text, re.IGNORECASE)
    mode = mode_match.group(1).lower() if mode_match else None
    boot_completed = bool(re.search(r"\bboot completed\b|sys\.boot_completed\s*[=:]\s*1", text, re.I))
    package_ready = bool(re.search(r"\bpackage(?: manager)?\s+(?:ready|available)\b", text, re.I))
    serial_match = re.search(r"\bserial\s*[:=]\s*([^\s]+)", text, re.I)
    source_mutated = bool(
        re.search(
            r"source[_ ]mutated\s*[:=]\s*true|config(?:uration)?\s+(?:changed|written)|AVD\s+source\s+mutated",
            text,
            re.I,
        )
    )
    return {
        "boot_mode": mode,
        "boot_completed": boot_completed,
        "package_manager_ready": package_ready,
        "serial": serial_match.group(1) if serial_match else None,
        "source_mutated": source_mutated,
        "log_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
    }


def parse_snapshot_log_evidence(log: str) -> dict[str, object]:
    """Extract bounded positive/failure Quick Boot evidence from emulator logs."""

    loaded: list[str] = []
    failures: list[str] = []
    lines: list[str] = []
    total = 0
    loaded_pattern = re.compile(
        r"successfully\s+loaded\s+snapshot\s+['\"]([^'\"]+)['\"]", re.IGNORECASE)
    failure_pattern = re.compile(
        r"(?=.*(?:snapshot|quick\s*boot|cold\s*boot))"
        r"(?=.*(?:fallback|falling\s+back|failed|failure|error|could\s+not|cannot|"
        r"unable|not\s+found))", re.IGNORECASE)
    for raw_line in _bounded(log).splitlines():
        line = raw_line.strip()
        if not line:
            continue
        loaded_match = loaded_pattern.search(line)
        failed_match = failure_pattern.search(line)
        if loaded_match:
            loaded.append(loaded_match.group(1))
        if failed_match:
            failures.append(line)
        if loaded_match or failed_match:
            bounded_line = _bounded(line, min(1024, MAX_LOG_EVIDENCE_BYTES))
            extra = len(bounded_line) + (1 if lines else 0)
            if total + extra <= MAX_LOG_EVIDENCE_BYTES and len(lines) < MAX_LOG_EVIDENCE_LINES:
                lines.append(bounded_line)
                total += extra
    return {
        "loaded_snapshots": tuple(dict.fromkeys(loaded)),
        "failure_lines": tuple(failures[:MAX_LOG_EVIDENCE_LINES]),
        "lines": lines,
    }


def launch_args(avd: str, mode: str, snapshot_name: str | None) -> list[str]:
    """Return the exact read-only command suffix from the baseline contract."""

    if not avd or any(ch in avd for ch in "\x00\r\n"):
        raise AvdBaselineError("invalid AVD name")
    common = ["-avd", avd, "-read-only", "-no-window", "-no-audio", "-no-boot-anim"]
    if mode == "cold":
        return common + ["-no-snapshot-load"]
    if mode == "quick_boot":
        if not snapshot_name:
            raise AvdBaselineError("no inventoried snapshot for quick boot")
        if any(ch in snapshot_name for ch in "\x00\r\n"):
            raise AvdBaselineError("invalid snapshot name")
        return common + ["-snapshot", snapshot_name]
    raise AvdBaselineError("mode must be cold or quick_boot")


def parse_snapshot_inventory(value: str | bytes | dict | list) -> tuple[str, ...]:
    """Parse an emulator snapshot inventory without assuming ``quickboot``."""

    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    names: list[str] = []
    if isinstance(value, (dict, list)):
        raw: Any = value.get("snapshots", value) if isinstance(value, dict) else value
        if not isinstance(raw, list):
            raise AvdBaselineError("snapshot inventory is not a list")
        for item in raw:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict) and isinstance(item.get("name"), str):
                names.append(item["name"])
            else:
                raise AvdBaselineError("snapshot inventory contains an invalid item")
    else:
        text = str(value)
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            parsed = None
        if parsed is not None:
            return parse_snapshot_inventory(parsed)
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            match = re.match(
                r"(?:(?:snapshot|name)\s*[:=]\s*)?([A-Za-z0-9_.-]+)$", line, re.I)
            if match:
                names.append(match.group(1))
    cleaned = tuple(dict.fromkeys(name for name in names if name))
    if len(cleaned) != len(names) or len(set(names)) != len(names):
        raise AvdBaselineError("snapshot inventory contains a duplicate or empty snapshot")
    return cleaned


def _config_values(config: Path) -> dict[str, str]:
    config = _regular_file(config, "AVD config.ini")
    if config.stat().st_size > MAX_CONFIG_BYTES:
        raise AvdBaselineError("AVD config exceeds inspection bound")
    result: dict[str, str] = {}
    for line in config.read_text(encoding="utf-8", errors="replace").splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        key, value = line.split("=", 1)
        result[key.strip()] = value.strip()
    return result


def inspect_avd_source(avd_dir: Path, *, sdk_root: Path | None = None) -> dict[str, object]:
    """Capture source metadata while refusing symlinks and foreign ownership."""

    avd_dir = _regular_dir(avd_dir, "AVD source directory")
    config = _regular_file(avd_dir / "config.ini", "AVD config.ini")
    values = _config_values(config)
    system_image = values.get("image.sysdir.1") or values.get("image.sysdir")
    image_path: Path | None = None
    if system_image:
        candidate = Path(system_image)
        if not candidate.is_absolute() and sdk_root is not None:
            candidate = Path(sdk_root) / candidate
        image_path = candidate
    metadata = {}
    if image_path is not None and image_path.is_dir() and not image_path.is_symlink():
        properties = image_path / "source.properties"
        if properties.is_file():
            metadata = _config_values(properties)
        image_path = image_path / "system.img"
    image_record: dict[str, object] = {"path": str(image_path) if image_path else None, "sha256": None}
    if image_path is not None and image_path.is_file() and not image_path.is_symlink():
        image_record["sha256"] = sha256_file(image_path)
    return {
        "path": str(avd_dir.resolve()),
        "config_sha256": sha256_file(config, limit=MAX_CONFIG_BYTES),
        "system_image": image_record,
        "api": metadata.get("AndroidVersion.ApiLevel") or values.get("AndroidVersion.ApiLevel") or values.get("target"),
        "abi": metadata.get("SystemImage.Abi") or values.get("abi.type") or values.get("tag.display"),
        "ram_mb": values.get("hw.ramSize"),
        "gpu_mode": values.get("hw.gpu.mode"),
        "renderer": values.get("hw.gpu.renderer"),
        "source_mutated": False,
    }


def instance_launch_args(
    avd: str,
    mode: str,
    snapshot_name: str | None,
    *,
    console_port: int | None = None,
    adb_port: int | None = None,
    grpc_port: int | None = None,
) -> list[str]:
    """Add parent-authority ports to one read-only instance command."""

    args = launch_args(avd, mode, snapshot_name)
    ports = (console_port, adb_port, grpc_port)
    if any(port is not None and not 1 <= int(port) <= 65535 for port in ports):
        raise AvdBaselineError("ports must be between 1 and 65535")
    if console_port is not None:
        args += ["-port", str(console_port)]
    if grpc_port is not None:
        args += ["-grpc", str(grpc_port)]
    # adb_port is represented in the receipt/authority; emulator's console
    # port determines its paired ADB serial.  Do not invent a second emulator
    # flag that could silently bind a foreign device.
    return args


def build_instance_plan(
    avd: str,
    mode: str,
    snapshot_names: Sequence[str] | None = None,
    *,
    instances: int = 1,
    ports: Sequence[dict[str, int]] | None = None,
) -> list[dict[str, object]]:
    if not 1 <= instances <= MAX_INSTANCES:
        raise AvdBaselineError("instances must be between 1 and 4")
    if instances > 1 and ports is None:
        raise AvdBaselineError("multi-instance baseline requires parent-authority ports")
    if ports is not None and len(ports) != instances:
        raise AvdBaselineError("one port allocation is required per instance")
    if ports is not None:
        for key in ("console_port", "adb_port", "grpc_port"):
            values = [allocation.get(key) for allocation in ports if allocation.get(key) is not None]
            if len(values) != len(set(values)):
                raise AvdBaselineError(f"{key} allocations must be distinct")
    snapshots = list(snapshot_names or ())
    if mode == "quick_boot" and len(snapshots) < instances:
        raise AvdBaselineError("each quick boot instance needs an inventoried snapshot")
    plan = []
    for index in range(instances):
        allocation = dict(ports[index]) if ports else {}
        snapshot = snapshots[index] if mode == "quick_boot" else None
        command = instance_launch_args(
            avd,
            mode,
            snapshot,
            console_port=allocation.get("console_port"),
            adb_port=allocation.get("adb_port"),
            grpc_port=allocation.get("grpc_port"),
        )
        plan.append({"index": index, "snapshot": snapshot, "ports": allocation, "args": command})
    return plan


def _normalize_runner_result(value: Any) -> tuple[int, str, str]:
    if isinstance(value, tuple) and len(value) == 2:
        return int(value[0]), _bounded(value[1]), ""
    if hasattr(value, "returncode"):
        return int(value.returncode), _bounded(getattr(value, "stdout", "")), _bounded(
            getattr(value, "stderr", "")
        )
    raise AvdBaselineError("runner must return (exit_code, log) or CompletedProcess")


def _write_receipt(output: Path, receipt: dict[str, object]) -> None:
    output = Path(output)
    if output.exists() and output.is_symlink():
        raise AvdBaselineError("baseline output must not be a symlink")
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = output / "baseline.json"
    temporary = output / ".baseline.json.tmp"
    temporary.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(target)
    os.chmod(target, 0o600)


def parse_port_set(value: str) -> dict[str, int]:
    """Parse one parent-authority ``console,adb,grpc`` allocation."""

    parts = [part.strip() for part in str(value).split(",")]
    if len(parts) != 3 or any(not part.isdigit() for part in parts):
        raise AvdBaselineError("port set must be CONSOLE,ADB,GRPC")
    console, adb, grpc = (int(part) for part in parts)
    allocation = {"console_port": console, "adb_port": adb, "grpc_port": grpc}
    _validate_port_allocations([allocation])
    return allocation


def _validate_port_allocations(ports: Sequence[dict[str, int]], *, instances: int | None = None) -> None:
    if instances is not None and len(ports) != instances:
        raise AvdBaselineError("one explicit port set is required per instance")
    if not ports:
        raise AvdBaselineError("an explicit port set is required")
    seen: dict[str, set[int]] = {key: set() for key in ("console_port", "adb_port", "grpc_port")}
    all_values: set[int] = set()
    for allocation in ports:
        for key in seen:
            value = allocation.get(key)
            if type(value) is not int or not 1 <= value <= 65535:
                raise AvdBaselineError(f"{key} must be between 1 and 65535")
            if value in seen[key]:
                raise AvdBaselineError(f"{key} allocations must be distinct")
            if value in all_values:
                raise AvdBaselineError("port allocations must be globally distinct")
            seen[key].add(value)
            all_values.add(value)
        if allocation["adb_port"] != allocation["console_port"] + 1:
            raise AvdBaselineError("ADB port must be the console port plus one")
        if allocation["console_port"] % 2:
            raise AvdBaselineError("console port must be even for an emulator serial")


def staging_launch_args(avd: str, mode: str, snapshot_name: str | None, allocation: dict[str, int]) -> list[str]:
    """Build a read-only launch command for a private staged AVD copy."""

    args = launch_args(avd, mode, snapshot_name)
    args += ["-no-snapshot-save", "-no-metrics", "-gpu", "swiftshader_indirect",
             "-grpc-use-token", "-port", str(allocation["console_port"]),
             "-grpc", str(allocation["grpc_port"])]
    return args


def _tree_inventory(root: Path) -> dict[str, dict[str, int]]:
    """Bounded lstat inventory used to prove source nonmutation."""

    root = _regular_dir(root, "tree root")
    inventory: dict[str, dict[str, int]] = {}
    total = 0
    for directory, dirs, files in os.walk(root, topdown=True, followlinks=False):
        directory_path = Path(directory)
        dirs[:] = sorted(dirs)
        files[:] = sorted(files)
        for name in [*dirs, *files]:
            path = directory_path / name
            if path.is_symlink():
                raise AvdBaselineError("AVD tree contains a symlink")
            try:
                stat = path.stat()
            except OSError as exc:
                raise AvdBaselineError("could not inventory AVD tree") from exc
            relative = str(path.relative_to(root))
            inventory[relative] = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
                                   "mode": stat.st_mode & 0o777}
            total += stat.st_size
            if len(inventory) > MAX_STAGE_FILES or total > MAX_STAGE_BYTES:
                raise AvdBaselineError("AVD staging tree exceeds the bounded inventory")
    return inventory


def _tree_delta(before: dict[str, dict[str, int]], after: dict[str, dict[str, int]]) -> dict[str, int | bool]:
    changed = sorted(key for key in set(before) | set(after) if before.get(key) != after.get(key))
    before_bytes = sum(item["size"] for item in before.values())
    after_bytes = sum(item["size"] for item in after.values())
    return {"changed_files": len(changed), "bytes_before": before_bytes, "bytes_after": after_bytes,
            "changed": bool(changed)}


def _sparse_copy_file(source: Path, target: Path) -> None:
    cp = shutil.which("cp")
    if not cp:
        raise AvdBaselineError("GNU cp is required for sparse AVD staging")
    try:
        subprocess.run([cp, "--sparse=always", "--", str(source), str(target)],
                       capture_output=True, check=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        raise AvdBaselineError(f"sparse AVD copy failed: {type(exc).__name__}") from exc


def _copy_avd_tree(source: Path, destination: Path) -> dict[str, int]:
    """Copy only regular owned files into a private writable staging tree."""

    source = _regular_dir(source, "AVD source directory")
    source_inventory = _tree_inventory(source)
    if sum(item["size"] for item in source_inventory.values()) > MAX_STAGE_BYTES:
        raise AvdBaselineError("AVD staging copy exceeds the bounded limit")
    if destination.exists():
        raise AvdBaselineError("staging destination already exists")
    destination.mkdir(mode=0o700, parents=True)
    files = 0
    bytes_copied = 0
    for directory, dirs, names in os.walk(source, topdown=True, followlinks=False):
        directory_path = Path(directory)
        dirs[:] = sorted(dirs)
        names[:] = sorted(names)
        relative_directory = directory_path.relative_to(source)
        target_directory = destination / relative_directory
        target_directory.mkdir(mode=0o700, exist_ok=True)
        for name in names:
            original = directory_path / name
            if original.is_symlink() or not original.is_file():
                raise AvdBaselineError("AVD source contains a non-regular file or symlink")
            target = target_directory / name
            _sparse_copy_file(original, target)
            mode = target.stat().st_mode & 0o777
            os.chmod(target, mode | 0o600)
            files += 1
            bytes_copied += target.stat().st_size
            if files > MAX_STAGE_FILES or bytes_copied > MAX_STAGE_BYTES:
                raise AvdBaselineError("AVD staging copy exceeds the bounded limit")
    return {"files": files, "bytes": bytes_copied}


def stage_avd_copy(source: Path, staging_home: Path, staged_name: str) -> dict[str, object]:
    """Create one private AVD directory and descriptor under ``ANDROID_AVD_HOME``."""

    if not staged_name or any(ch in staged_name for ch in "\x00\r\n/\\"):
        raise AvdBaselineError("invalid staged AVD name")
    source = _regular_dir(source, "AVD source directory")
    staging_home = Path(staging_home)
    if staging_home.exists() and (staging_home.is_symlink() or not staging_home.is_dir()):
        raise AvdBaselineError("ANDROID_AVD_HOME staging path is unsafe")
    staging_home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if staging_home.stat().st_uid != os.getuid():
        raise AvdBaselineError("ANDROID_AVD_HOME staging path is not owned by the current user")
    staged_dir = staging_home / f"{staged_name}.avd"
    copied = _copy_avd_tree(source, staged_dir)
    descriptor = staging_home / f"{staged_name}.ini"
    source_descriptor = source.parent / f"{source.name.removesuffix('.avd')}.ini"
    descriptor_lines: list[str] = []
    if source_descriptor.is_file() and not source_descriptor.is_symlink():
        if source_descriptor.stat().st_size > MAX_CONFIG_BYTES:
            raise AvdBaselineError("AVD descriptor exceeds inspection bound")
        descriptor_lines = [line for line in source_descriptor.read_text(
            encoding="utf-8", errors="replace").splitlines()
            if not line.lstrip().startswith(("path=", "path.rel="))]
    descriptor.write_text("\n".join([*descriptor_lines, f"path={staged_dir}"]) + "\n", encoding="utf-8")
    os.chmod(descriptor, 0o600)
    return {"name": staged_name, "path": str(staged_dir), "descriptor": str(descriptor), **copied}


def _command_result(value: Any) -> tuple[int, str, str]:
    return _normalize_runner_result(value)


def _invoke_command(command: Sequence[str], *, env: dict[str, str] | None = None,
                    timeout: float = 30.0, runner: Runner | None = None) -> tuple[int, str, str]:
    if runner is not None:
        try:
            return _command_result(runner(command, env=env, timeout=timeout))  # type: ignore[call-arg]
        except TypeError:
            return _command_result(runner(command))
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                                   check=False, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise AvdBaselineError(f"command failed: {type(exc).__name__}") from exc
    return _command_result(completed)


def inventory_snapshots(emulator: str, avd: str, *, env: dict[str, str] | None = None,
                        runner: Runner | None = None, timeout: float = 30.0) -> tuple[str, ...]:
    """Read staged disk tags and confirm their matching RAM and metadata.

    The SDK's emulator -snapshot-list can proceed into graphics and network
    initialization. Use the bundled QEMU disk inspection instead.
    """
    if not env or not env.get("ANDROID_AVD_HOME") or not re.fullmatch(r"[\w-]+", avd):
        raise AvdBaselineError("a staged AVD home and name are required")
    root = _regular_dir(Path(env["ANDROID_AVD_HOME"]) / (avd + ".avd"), "staged AVD")
    disk = _regular_file(root / "userdata-qemu.img.qcow2", "staged userdata overlay")
    tool = Path(emulator).with_name("qemu-img")
    code, stdout, _ = _invoke_command([str(tool), "snapshot", "-l", str(disk)],
                                      env=env, timeout=timeout, runner=runner)
    if code != 0:
        raise AvdBaselineError("snapshot inventory command failed")
    names = re.findall(r"^\s*\d+\s+([a-zA-Z0-9_-][a-zA-Z0-9_.-]*)\s+\S+\s+\d{4}-\d\d-\d\d\s+", stdout, re.M)
    if not names:
        raise AvdBaselineError("no QEMU snapshot tags were found")
    parent = _regular_dir(root / "snapshots", "staged snapshots")
    confirmed = []
    for name in parse_snapshot_inventory(names):
        source = _regular_dir(parent / name, "staged snapshot")
        if all(_regular_file(source / key, key).stat().st_size for key in ("snapshot.pb", "ram.bin")):
            confirmed.append(name)
    return tuple(confirmed)


def _adb_command(adb: str, serial: str, arguments: Sequence[str], *, env: dict[str, str],
                 runner: Runner | None, timeout: float) -> tuple[int, str, str]:
    return _invoke_command([adb, "-s", serial, *arguments], env=env, timeout=timeout, runner=runner)


def wait_for_emulator_ready(adb: str, serial: str, *, env: dict[str, str],
                            runner: Runner | None = None, timeout: float = 300.0,
                            poll_interval: float = 0.5) -> dict[str, object]:
    """Require exact serial, boot completion and package-manager readiness."""

    deadline = time.monotonic() + timeout
    attempts = 0
    last_state = "unobserved"
    while time.monotonic() < deadline:
        attempts += 1
        state_code, state, _ = _adb_command(adb, serial, ["get-state"], env=env, runner=runner, timeout=10)
        boot_code, boot, _ = _adb_command(adb, serial, ["shell", "getprop", "sys.boot_completed"],
                                          env=env, runner=runner, timeout=10)
        package_code, packages, _ = _adb_command(
            adb, serial, ["shell", "cmd", "package", "list", "packages"],
            env=env, runner=runner, timeout=15)
        last_state = f"state={state.strip()[:32]} boot={boot.strip()[:32]} packages={len(packages)}"
        if (state_code == 0 and state.strip() == "device" and boot_code == 0 and boot.strip() == "1"
                and package_code == 0 and packages.strip() and not packages.lstrip().startswith("Error:")):
            identity_code, identity, _ = _adb_command(
                adb, serial, ["shell", "getprop", "ro.boot.qemu.avd_name"],
                env=env, runner=runner, timeout=10)
            return {"ready": True, "attempts": attempts, "serial": serial,
                    "identity": identity.strip() if identity_code == 0 else None,
                    "state": state.strip(), "boot_completed": boot.strip() == "1",
                    "package_manager_ready": True}
        time.sleep(min(poll_interval, max(0.0, deadline - time.monotonic())))
    raise AvdBaselineError(f"emulator readiness timeout: {last_state[:160]}")


def _process_telemetry(process: Any) -> dict[str, object]:
    pid = getattr(process, "pid", None)
    if not isinstance(pid, int) or pid <= 0:
        return {"pid": None, "available": False}
    status_path = Path(f"/proc/{pid}/status")
    cgroup_path = Path(f"/proc/{pid}/cgroup")
    result: dict[str, object] = {"pid": pid, "available": False, "rss_kb": None,
                                 "vm_peak_kb": None, "cgroup": None}
    try:
        text = status_path.read_text(encoding="utf-8", errors="replace")[:MAX_TELEMETRY_BYTES]
        values = {}
        for line in text.splitlines():
            key, separator, value = line.partition(":")
            if separator and key in {"VmRSS", "VmHWM", "VmPeak"}:
                values[key] = value.strip()
        result.update({"rss_kb": values.get("VmRSS"), "vm_hwm_kb": values.get("VmHWM"),
                       "vm_peak_kb": values.get("VmPeak")})
        result["cgroup"] = cgroup_path.read_text(encoding="utf-8", errors="replace")[:MAX_TELEMETRY_BYTES]
        result["available"] = True
    except OSError:
        pass
    return result


def _read_process_log(process: Any, output: list[str], stop: threading.Event) -> None:
    stream = getattr(process, "stdout", None)
    if stream is None:
        return
    kept = 0
    try:
        while not stop.is_set():
            line = stream.readline()
            if not line:
                break
            # Keep reading past the limit: a full pipe would block the emulator.
            if kept < MAX_LOG_BYTES:
                output.append(_bounded(line, 4096))
                kept += len(output[-1])
    except (OSError, ValueError):
        return


def _start_process(command: Sequence[str], env: dict[str, str], process_factory: Callable[..., Any] | None):
    if process_factory is not None:
        try:
            return process_factory(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, start_new_session=True)
        except TypeError:
            return process_factory(command)
    try:
        return subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, start_new_session=True)
    except OSError as exc:
        raise AvdBaselineError(f"emulator failed to start: {type(exc).__name__}") from exc


def _stop_process(process: Any, timeout: float = 20.0) -> bool:
    if process is None:
        return True
    try:
        if process.poll() is None:
            pid = getattr(process, "pid", None)
            try:
                if isinstance(pid, int) and pid > 0:
                    os.killpg(os.getpgid(pid), signal.SIGTERM)
                else:
                    process.terminate()
            except (OSError, ProcessLookupError):
                process.terminate()
            try:
                process.wait(timeout=timeout)
            except (subprocess.TimeoutExpired, TimeoutError):
                try:
                    if isinstance(pid, int) and pid > 0:
                        os.killpg(os.getpgid(pid), signal.SIGKILL)
                    else:
                        process.kill()
                except (OSError, ProcessLookupError):
                    process.kill()
                process.wait(timeout=timeout)
        return process.poll() is not None
    except (OSError, subprocess.SubprocessError, TimeoutError):
        return False


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _staged_descriptor(source: Path, destination: Path, name: str) -> dict[str, object]:
    return stage_avd_copy(source, destination, name)


def run_staged_baseline(
    output_dir: Path,
    *,
    source_avd_dir: Path,
    avd: str,
    mode: str = "cold",
    instances: int = 1,
    ports: Sequence[dict[str, int]] | None = None,
    snapshot_names: Sequence[str] | None = None,
    snapshot_name: str | None = None,
    emulator: str = "emulator",
    adb: str = "adb",
    sdk_root: Path | None = None,
    runner: Runner | None = None,
    process_factory: Callable[..., Any] | None = None,
    timeout: float = 300.0,
    staging_parent: Path | None = None,
    admission=None,
) -> dict[str, object]:
    """Run cold/Quick Boot instances only from private staged AVD copies.

    ``runner`` and ``process_factory`` are test seams.  A real call never
    launches the configured source directory and never chooses a port: every
    instance must receive one explicit parent-authority allocation.
    """

    started = time.monotonic_ns()
    receipt: dict[str, object] = {
        "schema_version": 2,
        "status": "blocked",
        "execution": "synthetic" if runner is not None or process_factory is not None else "host",
        "avd": avd,
        "mode": mode,
        "instances": instances,
        "emulator": emulator,
        "adb": adb,
        "source": None,
        "snapshot_inventory": [],
        "commands": [],
        "instance_results": [],
        "resource_telemetry": [],
        "host_file_writes": None,
        "post_stop_leakage": None,
        "cleanup": {"staging_removed": False, "processes_stopped": False},
        "errors": [],
    }
    source = Path(source_avd_dir)
    source_tree_before: dict[str, dict[str, int]] | None = None
    source_before: dict[str, object] | None = None
    stage_root: Path | None = None
    stage_home: Path | None = None
    staged_copies: list[dict[str, object]] = []
    staging_before: dict[int, dict[str, dict[str, int]]] = {}
    records: list[dict[str, Any]] = []
    clean = False
    try:
        if mode not in {"cold", "quick_boot"}:
            raise AvdBaselineError("mode must be cold or quick_boot")
        if type(instances) is not int or not 1 <= instances <= MAX_INSTANCES:
            raise AvdBaselineError("instances must be between 1 and 4")
        if ports is None:
            raise AvdBaselineError("real baseline requires explicit parent-authority ports")
        allocations = [dict(item) for item in ports]
        _validate_port_allocations(allocations, instances=instances)
        source_before = inspect_avd_source(source, sdk_root=sdk_root)
        source_tree_before = _tree_inventory(source)
        source_bytes = sum(item["size"] for item in source_tree_before.values())
        if source_bytes * instances > MAX_STAGE_BYTES:
            raise AvdBaselineError("combined isolated AVD staging copies exceed the bounded limit")
        receipt["source"] = source_before
        selected_snapshots: list[str] = []
        receipt["snapshot_inventory"] = []

        parent = Path(staging_parent) if staging_parent is not None else Path(output_dir).parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if parent.is_symlink() or parent.stat().st_uid != os.getuid():
            raise AvdBaselineError("staging parent must be an owned regular directory")
        source_resolved = source.resolve()
        parent_resolved = parent.resolve()
        if parent_resolved == source_resolved or source_resolved in parent_resolved.parents:
            raise AvdBaselineError("staging parent must not be inside the source AVD")
        stage_root = Path(tempfile.mkdtemp(prefix="ashnazg-avd-baseline-", dir=str(parent)))
        os.chmod(stage_root, 0o700)
        stage_home = stage_root / "android_avd_home"
        stage_home.mkdir(mode=0o700)
        for index in range(instances):
            staged_name = f"ashnazg-baseline-{index}"
            staged_copies.append(stage_avd_copy(source, stage_home, staged_name))
        staging_before = {
            index: _tree_inventory(Path(copy["path"])) for index, copy in enumerate(staged_copies)
        }
        receipt["staging"] = {"android_avd_home": str(stage_home), "copies": staged_copies}
        env = os.environ.copy()
        env["ANDROID_AVD_HOME"] = str(stage_home)
        if sdk_root is not None:
            env["ANDROID_SDK_ROOT"] = str(Path(sdk_root).resolve())
            env["ANDROID_HOME"] = str(Path(sdk_root).resolve())

        if mode == "quick_boot":
            # Inventory is always confirmed against a private staged copy. A
            # caller-supplied --snapshot is only a selection request; it never
            # substitutes for the emulator's actual snapshot inventory.
            inventory = inventory_snapshots(
                emulator, staged_copies[0]["name"], env=env, runner=runner, timeout=30.0)
            receipt["snapshot_inventory"] = list(inventory)
            requested = list(parse_snapshot_inventory(snapshot_names)) if snapshot_names else []
            if snapshot_name is not None:
                requested = [snapshot_name]
            if not requested:
                requested = [inventory[0]] if inventory else []
            if not requested or any(name not in inventory for name in requested):
                raise AvdBaselineError("requested snapshot is not in the confirmed inventory")
            if len(requested) == 1:
                selected_snapshots = requested * instances
            elif len(requested) >= instances:
                selected_snapshots = requested[:instances]
            else:
                raise AvdBaselineError("provide one snapshot or one snapshot per instance")

        for index in range(instances):
            allocation = allocations[index]
            snapshot = selected_snapshots[index] if mode == "quick_boot" else None
            serial = f"emulator-{allocation['console_port']}"
            command = [emulator, *staging_launch_args(staged_copies[index]["name"], mode, snapshot, allocation)]
            receipt["commands"].append(command)
            if any(_port_in_use(allocation[key]) for key in ("console_port", "adb_port", "grpc_port")):
                raise AvdBaselineError("parent-authority port is already in use")
            if admission is not None:
                command = admission.reserve(allocation, command)
            started_ns = time.monotonic_ns()
            process = _start_process(command, env, process_factory)
            log: list[str] = []
            stop_log = threading.Event()
            log_thread = threading.Thread(target=_read_process_log, args=(process, log, stop_log), daemon=True)
            log_thread.start()
            records.append({"index": index, "serial": serial, "snapshot": snapshot,
                            "ports": allocation, "staged_name": staged_copies[index]["name"],
                            "command": command, "process": process, "log": log,
                            "stop_log": stop_log, "log_thread": log_thread,
                            "started_ns": started_ns})

            # Only release the high-memory startup permit after the package
            # manager and the exact staged AVD have been positively identified.
            record = records[-1]
            readiness = wait_for_emulator_ready(
                adb, record["serial"], env=env, runner=runner, timeout=timeout)
            record["readiness"] = readiness
            # A snapshot restores Android's boot-time properties, including
            # the template name. The emulator console identifies the current
            # process and must still report this particular private copy.
            status, console, _ = _adb_command(adb, record["serial"], ["emu", "avd", "name"],
                                               env=env, runner=runner, timeout=10)
            current = console.strip().splitlines()
            if status or current not in ([record["staged_name"]], [record["staged_name"], "OK"]):
                raise AvdBaselineError("emulator console did not identify its staged AVD")
            readiness["console_name"] = current[0]
            allowed = {record["staged_name"], avd} if mode == "quick_boot" else {record["staged_name"]}
            if readiness.get("identity") not in allowed:
                raise AvdBaselineError("guest boot identity did not match its staged AVD or snapshot")
            record["ready_ns"] = time.monotonic_ns()
            record["resources_ready"] = _process_telemetry(record["process"])
            if admission is not None:
                admission.sample(record)

        snapshot_evidence_errors: list[str] = []
        for record in records:
            if record["process"].poll() is not None:
                raise AvdBaselineError("emulator exited while a sibling started")
            if admission is not None:
                admission.sample(record)
            # Let the reader drain already-emitted diagnostic lines without
            # waiting on a live emulator stream to close.
            record["log_thread"].join(timeout=0.2)
            raw_log = "".join(record["log"])
            parsed = parse_emulator_log(raw_log)
            observed_mode = parsed.get("boot_mode")
            if observed_mode is not None and observed_mode != mode:
                raise AvdBaselineError("emulator reported a different boot mode")
            snapshot_evidence = parse_snapshot_log_evidence(raw_log)
            parsed["snapshot_log_lines"] = snapshot_evidence["lines"]
            parsed["snapshot_loaded_snapshots"] = list(snapshot_evidence["loaded_snapshots"])
            parsed["snapshot_load_failure_lines"] = list(snapshot_evidence["failure_lines"])
            if mode == "quick_boot":
                expected_snapshot = record["snapshot"]
                loaded_snapshots = snapshot_evidence["loaded_snapshots"]
                if snapshot_evidence["failure_lines"]:
                    snapshot_evidence_errors.append(
                        f"snapshot load fallback/error for {expected_snapshot}")
                elif expected_snapshot not in loaded_snapshots:
                    snapshot_evidence_errors.append(
                        f"missing matching snapshot load evidence for {expected_snapshot}")
                parsed["boot_mode"] = "quick_boot"
                parsed["boot_mode_evidence"] = "snapshot_load_log"
            elif observed_mode is None:
                parsed["boot_mode"] = mode
                parsed["boot_mode_evidence"] = "explicit_launch_args"
            else:
                parsed["boot_mode_evidence"] = "emulator_log"
            record["parsed"] = parsed
            record["resources_after_ready"] = _process_telemetry(record["process"])
        if snapshot_evidence_errors:
            raise AvdBaselineError("; ".join(snapshot_evidence_errors[:4]))
        receipt["status"] = "passed"
    except (AvdBaselineError, OSError, subprocess.SubprocessError, TypeError, ValueError, RuntimeError) as exc:
        receipt["errors"] = [str(exc)[:500] or type(exc).__name__]
    finally:
        stopped_all = True
        leakage: list[dict[str, object]] = []
        for record in reversed(records):
            stopped = _stop_process(record["process"], timeout=min(30.0, timeout))
            stopped_all = stopped_all and stopped
            record["stopped"] = stopped
            record["exit_code"] = record["process"].poll()
            record["stop_log"].set()
            record["log_thread"].join(timeout=2.0)
            try:
                serial_code, serial_state, _ = _adb_command(
                    adb, record["serial"], ["get-state"],
                    env=env if 'env' in locals() else os.environ.copy(),
                    runner=runner, timeout=5.0)
            except (AvdBaselineError, OSError, subprocess.SubprocessError, TypeError, ValueError):
                serial_code, serial_state = 1, ""
                receipt["errors"].append("post-stop serial state could not be verified")
            leakage.append({
                "index": record["index"],
                "serial": record["serial"],
                "process_alive": record["process"].poll() is None,
                "console_port_in_use": _port_in_use(record["ports"]["console_port"]),
                "adb_port_in_use": _port_in_use(record["ports"]["adb_port"]),
                "grpc_port_in_use": _port_in_use(record["ports"]["grpc_port"]),
                "serial_present": serial_code == 0 and serial_state.strip() == "device",
                "stopped": stopped,
            })
        for record in sorted(records, key=lambda item: item["index"]):
            parsed = record.get("parsed", parse_emulator_log("".join(record["log"])))
            result = dict(parsed)
            result.update({
                "index": record["index"], "serial": record["serial"], "snapshot": record["snapshot"],
                "ports": record["ports"], "staged_name": record["staged_name"],
                "exit_code": record.get("exit_code"), "readiness": record.get("readiness"),
                "resources_ready": record.get("resources_ready"),
                "resources_after_ready": record.get("resources_after_ready"),
                "elapsed_ms": round((record.get("ready_ns", time.monotonic_ns()) - record["started_ns"])
                                    / 1_000_000, 3),
                "log_sha256": hashlib.sha256("".join(record["log"]).encode()).hexdigest(),
            })
            receipt["instance_results"].append(result)
            receipt["resource_telemetry"].append({"index": record["index"],
                                                   "ready": record.get("resources_ready"),
                                                   "after_ready": record.get("resources_after_ready")})
        receipt["post_stop_leakage"] = leakage
        receipt["cleanup"]["processes_stopped"] = stopped_all
        if any(item["process_alive"] or item["console_port_in_use"] or item["adb_port_in_use"]
               or item["grpc_port_in_use"]
               or item["serial_present"] for item in leakage):
            receipt["errors"].append("owned emulator process, port, or serial remained after stop")
        if source_tree_before is not None:
            try:
                source_after = inspect_avd_source(source, sdk_root=sdk_root)
                source_tree_after = _tree_inventory(source)
                source_changed = source_tree_after != source_tree_before
                receipt["source_after"] = source_after
                receipt["source_mutated"] = source_changed or source_after != source_before
                receipt["host_file_writes"] = {"source_changed": source_changed,
                                                "source_files_before": len(source_tree_before),
                                                "source_files_after": len(source_tree_after)}
                if receipt["source_mutated"]:
                    receipt["status"] = "blocked"
                    receipt["errors"].append("source AVD changed during staged baseline")
            except (AvdBaselineError, OSError) as exc:
                receipt["source_mutated"] = None
                receipt["errors"].append(f"source identity could not be rechecked: {type(exc).__name__}")
        try:
            staging_writes = []
            for index, copy in enumerate(staged_copies):
                staged_path = Path(copy["path"])
                after = _tree_inventory(staged_path) if staged_path.exists() else {}
                before = staging_before.get(index, {})
                staging_writes.append({"index": index, **_tree_delta(before, after)})
            receipt["staging_file_writes"] = staging_writes
        except (AvdBaselineError, OSError) as exc:
            receipt["staging_file_writes"] = None
            receipt["errors"].append(f"staging telemetry failed: {type(exc).__name__}")
        try:
            leakage_safe = stopped_all and not any(
                item["process_alive"] or item["console_port_in_use"] or item["adb_port_in_use"]
                or item["grpc_port_in_use"]
                or item["serial_present"] for item in leakage
            )
            if stage_root is not None and leakage_safe:
                shutil.rmtree(stage_root)
            receipt["cleanup"]["staging_removed"] = bool(stage_root is None or not stage_root.exists())
            receipt["cleanup"]["staging_preserved_for_recovery"] = bool(stage_root is not None and not leakage_safe)
        except OSError as exc:
            receipt["cleanup"]["staging_removed"] = False
            receipt["cleanup"]["staging_preserved_for_recovery"] = True
            receipt["errors"].append(f"staging cleanup failed: {type(exc).__name__}")
        if admission is not None:
            admission.finish(receipt)
        if receipt["errors"] or not stopped_all or not receipt["cleanup"]["staging_removed"]:
            receipt["status"] = "blocked"
        receipt["elapsed_ms"] = round((time.monotonic_ns() - started) / 1_000_000, 3)
        _write_receipt(Path(output_dir), receipt)
    return receipt


# Names used by parent acceptance wrappers.
run_parent_baseline = run_staged_baseline
run_real_baseline = run_staged_baseline


def run_baseline(
    output_dir: Path,
    *,
    avd: str,
    avd_dir: Path | None = None,
    mode: str = "cold",
    snapshot_names: Sequence[str] | None = None,
    snapshot_name: str | None = None,
    instances: int = 1,
    ports: Sequence[dict[str, int]] | None = None,
    emulator: str = "emulator",
    adb: str = "adb",
    runner: Runner | None = None,
    allow_execution: bool = False,
    sdk_root: Path | None = None,
    timeout: float = 300.0,
    staging_parent: Path | None = None,
    admission=None,
) -> dict[str, object]:
    """Record a baseline using only read-only commands and bounded evidence."""

    if runner is None and allow_execution and avd_dir is not None:
        return run_staged_baseline(
            output_dir,
            source_avd_dir=avd_dir,
            avd=avd,
            mode=mode,
            instances=instances,
            ports=ports,
            snapshot_names=snapshot_names,
            snapshot_name=snapshot_name,
            emulator=emulator,
            adb=adb,
            sdk_root=sdk_root,
            timeout=timeout,
            staging_parent=staging_parent,
            admission=admission,
        )

    started = time.monotonic_ns()
    receipt: dict[str, object] = {
        "schema_version": 1,
        "status": "blocked",
        "execution": "synthetic" if runner is not None else "host",
        "avd": avd,
        "mode": mode,
        "instances": instances,
        "host": {"os": platform.platform(), "cpu": platform.machine()},
        "source": None,
        "snapshot_inventory": list(snapshot_names or ()),
        "commands": [],
        "instance_results": [],
        "restore_time_ms": None,
        "post_stop_leakage": None,
        "host_file_writes": None,
        "errors": [],
    }
    try:
        source_before = inspect_avd_source(avd_dir, sdk_root=sdk_root) if avd_dir else None
        receipt["source"] = source_before
        if mode == "quick_boot":
            inventory = parse_snapshot_inventory(snapshot_names or ())
            selected = list(inventory[:instances])
            if snapshot_name is not None:
                if snapshot_name not in inventory:
                    raise AvdBaselineError("requested snapshot is not in the inventory")
                selected = [snapshot_name, *[name for name in selected if name != snapshot_name]][:instances]
        else:
            selected = []
        plan = build_instance_plan(avd, mode, selected, instances=instances, ports=ports)
        receipt["commands"] = [[emulator, *item["args"]] for item in plan]
        if runner is None and not allow_execution:
            raise AvdBaselineError("host execution is not explicitly authorized")
        if runner is None and avd_dir is None:
            raise AvdBaselineError("a source AVD directory is required for a real baseline")
        results: list[dict[str, object]] = []
        for index, item in enumerate(plan):
            if runner is None:
                try:
                    completed = subprocess.run(
                        [emulator, *item["args"]],
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                        check=False,
                    )
                except (OSError, subprocess.SubprocessError) as exc:
                    raise AvdBaselineError(f"emulator failed to start: {type(exc).__name__}") from exc
                exit_code, log, stderr = _normalize_runner_result(completed)
            else:
                exit_code, log, stderr = _normalize_runner_result(runner([emulator, *item["args"]]))
            parsed = parse_emulator_log(log)
            parsed.update({"index": index, "exit_code": exit_code, "stderr": stderr})
            results.append(parsed)
        receipt["instance_results"] = results
        if any(item["exit_code"] != 0 for item in results):
            raise AvdBaselineError("one or more emulator instances failed")
        if any(not item["boot_completed"] or not item["package_manager_ready"] for item in results):
            raise AvdBaselineError("emulator readiness is incomplete")
        if any(item["source_mutated"] for item in results):
            raise AvdBaselineError("source AVD reported a mutation")
        if mode == "quick_boot" and any(item["boot_mode"] != "quick_boot" for item in results):
            raise AvdBaselineError("quick boot result did not report quick_boot")
        if mode == "cold" and any(item["boot_mode"] != "cold" for item in results):
            raise AvdBaselineError("cold result did not report cold")
        if avd_dir and receipt["source"]:
            source_after = inspect_avd_source(avd_dir, sdk_root=sdk_root)
            before_source = receipt["source"]
            if (
                source_after["config_sha256"] != before_source["config_sha256"]  # type: ignore[index]
                or source_after["system_image"] != before_source["system_image"]  # type: ignore[index]
            ):
                raise AvdBaselineError("source AVD config changed during baseline")
        receipt["status"] = "passed"
    except (AvdBaselineError, OSError, subprocess.SubprocessError, TypeError, ValueError, RuntimeError) as exc:
        receipt["errors"] = [str(exc)[:500] or type(exc).__name__]
    finally:
        receipt["elapsed_ms"] = round((time.monotonic_ns() - started) / 1_000_000, 3)
        _write_receipt(Path(output_dir), receipt)
    return receipt


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--avd", required=True)
    parser.add_argument("--avd-dir", "--source-avd-dir", dest="avd_dir", type=Path)
    parser.add_argument("--mode", choices=("cold", "quick_boot"), default="cold")
    parser.add_argument("--snapshot", action="append", dest="snapshot_names", default=[])
    parser.add_argument("--instances", type=int, choices=range(1, MAX_INSTANCES + 1), default=1)
    parser.add_argument("--port-set", action="append", default=[], metavar="CONSOLE,ADB,GRPC",
                        help="parent-authority ports; repeat once per instance")
    parser.add_argument("--emulator", default="emulator")
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--sdk-root", type=Path)
    parser.add_argument("--staging-parent", type=Path)
    parser.add_argument("--allow-execution", action="store_true")
    parser.add_argument("--ashnazg-bin", type=Path, help="Linux capacity reservations and isolated user scopes")
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ports = [parse_port_set(value) for value in args.port_set] if args.port_set else None
    admission = None
    if args.ashnazg_bin is not None:
        if not args.allow_execution or args.avd_dir is None or not __package__:
            raise SystemExit("Use python3 -m scripts.avd_baseline --allow-execution --source-avd-dir ...")
        from .avd_admission import Admissions
        admission = Admissions(args.ashnazg_bin, args.adb)
    receipt = run_baseline(
        args.output,
        avd=args.avd,
        avd_dir=args.avd_dir,
        mode=args.mode,
        snapshot_names=args.snapshot_names,
        instances=args.instances,
        ports=ports,
        emulator=args.emulator,
        adb=args.adb,
        sdk_root=args.sdk_root,
        allow_execution=args.allow_execution,
        staging_parent=args.staging_parent,
        admission=admission,
    )
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["status"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
