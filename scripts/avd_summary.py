"""Offline verification and redacted projection for staged AVD receipts.

This module deliberately accepts already-loaded receipt dictionaries.  It never
opens an emulator, ADB, a process, or a receipt path from :func:`summarize`.
Only bounded, shareable measurements are returned; command executables,
serials, staged paths, process IDs, user identities, and cgroup names stay out
of the projection.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

if __package__:
    from .suite_io import decode, read
else:
    from suite_io import decode, read


EXPECTED_CASES: tuple[tuple[str, int], ...] = (
    ("cold", 1),
    ("cold", 4),
    ("quick_boot", 1),
    ("quick_boot", 4),
)
_SNAPSHOT_MARKER = re.compile(
    r"successfully\s+loaded\s+snapshot\s+['\"]([^'\"]+)['\"]", re.IGNORECASE
)
_SAFE_SNAPSHOT = re.compile(r"[A-Za-z0-9_.-]{1,128}\Z")
_MEMORY_KB = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(?:kB|KB)?\Z")
_MAX_ERRORS = 32


def _is_mapping(value: Any) -> bool:
    return isinstance(value, Mapping)


def _number(value: Any, *, integer: bool = False) -> int | float | None:
    if isinstance(value, bool):
        return None
    if integer:
        return value if isinstance(value, int) and value >= 0 else None
    if isinstance(value, (int, float)):
        if 0 <= value <= 2**63 - 1 and math.isfinite(value):
            return value
        return None
    return None


def _memory_kb(value: Any) -> int | float | None:
    number = _number(value)
    if number is not None:
        return number
    if not isinstance(value, str):
        return None
    match = _MEMORY_KB.fullmatch(value.strip())
    if not match:
        return None
    parsed = float(match.group(1))
    return int(parsed) if parsed.is_integer() else parsed


def _safe_snapshot(value: Any) -> str | None:
    if isinstance(value, str) and _SAFE_SNAPSHOT.fullmatch(value):
        return value
    return None


def _bool(mapping: Mapping[str, Any], key: str, expected: bool = True) -> bool:
    return mapping.get(key) is expected


def _pair(command: Sequence[Any], flag: str) -> Any:
    try:
        index = command.index(flag)
    except (ValueError, AttributeError):
        return None
    if index + 1 >= len(command):
        return None
    return command[index + 1]


def _has(command: Sequence[Any], flag: str) -> bool:
    return flag in command


def _sample(sample: Any) -> tuple[dict[str, int], bool]:
    if not _is_mapping(sample):
        return {}, False
    output: dict[str, int] = {}
    for key in ("at_ns", "current_bytes", "peak_bytes", "anon_bytes", "file_bytes"):
        value = _number(sample.get(key), integer=True)
        if value is None:
            return {}, False
        output[key] = int(value)
    return output, True


def _error(errors: list[str], code: str) -> None:
    if code not in errors and len(errors) < _MAX_ERRORS:
        errors.append(code)


def _verify_command(
    command: Any,
    *,
    mode: str,
    snapshot: str | None,
    staged_name: str,
    ports: Mapping[str, Any],
    errors: list[str],
) -> bool:
    if not isinstance(command, list) or not command or any(not isinstance(item, str) for item in command):
        _error(errors, "invalid_command")
        return False
    if _pair(command, "-avd") != staged_name:
        _error(errors, "staged_avd_command_mismatch")
    required = ("-read-only", "-no-window", "-no-audio", "-no-boot-anim",
                "-no-snapshot-save", "-no-metrics", "-grpc-use-token")
    for flag in required:
        if not _has(command, flag):
            _error(errors, f"missing_{flag[1:].replace('-', '_')}")
    if _pair(command, "-gpu") != "swiftshader_indirect":
        _error(errors, "wrong_gpu_mode")
    if mode == "cold":
        if not _has(command, "-no-snapshot-load") or _has(command, "-snapshot"):
            _error(errors, "cold_snapshot_flags_invalid")
    else:
        if (_pair(command, "-snapshot") != snapshot or command.count("-snapshot") != 1
                or _has(command, "-no-snapshot-load") or _has(command, "-no-snapshot")):
            _error(errors, "quick_boot_snapshot_command_mismatch")
    console = ports.get("console_port") if _is_mapping(ports) else None
    grpc = ports.get("grpc_port") if _is_mapping(ports) else None
    if _pair(command, "-port") != str(console) or _pair(command, "-grpc") != str(grpc):
        _error(errors, "command_port_mismatch")
    return True


def verify_case(receipt: Mapping[str, Any], mode: str, instances: int) -> tuple[dict[str, Any], list[str]]:
    """Check one expected configuration, including readiness, resource and disposal evidence."""
    errors: list[str] = []
    projection: dict[str, Any] = {
        "mode": mode,
        "instance_count": instances,
        "verified": False,
        "snapshot_names": [],
        "instance_timings": [],
        "changed_files": [],
        "footprints": [],
        "counts": {
            "ready_instances": 0,
            "stopped_instances": 0,
            "leak_free_instances": 0,
            "admitted_instances": 0,
            "released_instances": 0,
            "rss_samples": 0,
            "cgroup_samples": 0,
        },
    }

    if receipt.get("schema_version") != 2:
        _error(errors, "schema_version_invalid")
    if receipt.get("status") != "passed":
        _error(errors, "receipt_not_passed")
    if receipt.get("execution") != "host":
        _error(errors, "receipt_not_real_host")
    if receipt.get("mode") != mode or type(receipt.get("instances")) is not int or receipt["instances"] != instances:
        _error(errors, "case_identity_mismatch")
    source = receipt.get("source")
    if (not _is_mapping(source) or source != receipt.get("source_after")
            or source.get("source_mutated") is not False
            or not isinstance(source.get("config_sha256"), str)
            or not re.fullmatch("[0-9a-f]{64}", source["config_sha256"])):
        _error(errors, "source_identity_mismatch")
    if receipt.get("source_mutated") is not False:
        _error(errors, "source_mutated")
    host_writes = receipt.get("host_file_writes")
    if not _is_mapping(host_writes) or host_writes.get("source_changed") is not False:
        _error(errors, "source_file_writes")
    cleanup = receipt.get("cleanup")
    if (not _is_mapping(cleanup) or not _bool(cleanup, "processes_stopped")
            or not _bool(cleanup, "staging_removed")
            or cleanup.get("staging_preserved_for_recovery") is not False):
        _error(errors, "cleanup_incomplete")
    receipt_errors = receipt.get("errors")
    if not isinstance(receipt_errors, list) or receipt_errors:
        _error(errors, "receipt_errors")

    commands = receipt.get("commands")
    results = receipt.get("instance_results")
    leakage = receipt.get("post_stop_leakage")
    staging_writes = receipt.get("staging_file_writes")
    admission = receipt.get("admission")
    if not all(isinstance(value, list) and len(value) == instances
               for value in (commands, results, leakage, staging_writes, admission)):
        _error(errors, "instance_evidence_incomplete")
        return projection, errors

    telemetry = receipt.get("resource_telemetry")
    if not isinstance(telemetry, list) or len(telemetry) != instances:
        _error(errors, "resource_telemetry_incomplete")
        telemetry = []

    all_ports: list[int] = []
    all_cgroups: list[str] = []
    windows: list[tuple[int, int, int, int]] = []
    staged_names: set[str] = set()
    result_by_index: dict[int, Mapping[str, Any]] = {}
    leakage_by_index: dict[int, Mapping[str, Any]] = {}
    write_by_index: dict[int, Mapping[str, Any]] = {}
    admission_by_index: dict[int, Mapping[str, Any]] = {}
    for collection, target, name in (
        (results, result_by_index, "instance_results"),
        (leakage, leakage_by_index, "post_stop_leakage"),
        (staging_writes, write_by_index, "staging_file_writes"),
        (admission, admission_by_index, "admission"),
    ):
        for row in collection:
            if not _is_mapping(row) or type(row.get("index")) is not int \
                    or not 0 <= row["index"] < instances or row["index"] in target:
                _error(errors, f"{name}_index_invalid")
            else:
                target[row["index"]] = row
    if any(set(target) != set(range(instances))
           for target in (result_by_index, leakage_by_index, write_by_index, admission_by_index)):
        _error(errors, "instance_indexes_incomplete")

    for index in range(instances):
        result = result_by_index.get(index)
        leak = leakage_by_index.get(index)
        writes = write_by_index.get(index)
        admitted = admission_by_index.get(index)
        if not all(_is_mapping(value) for value in (result, leak, writes, admitted)):
            continue
        staged_name = result.get("staged_name")
        if not isinstance(staged_name, str) or not staged_name or "/" in staged_name or "\\" in staged_name:
            _error(errors, "staged_identity_invalid")
            staged_name = f"instance-{index}"
        if staged_name in staged_names:
            _error(errors, "duplicate_staged_name")
        staged_names.add(staged_name)
        ports = result.get("ports")
        if not _is_mapping(ports):
            _error(errors, "ports_missing")
            ports = {}
        else:
            local_ports: list[int] = []
            for key in ("console_port", "adb_port", "grpc_port"):
                value = _number(ports.get(key), integer=True)
                if value is None or not 1 <= value <= 65535:
                    _error(errors, "ports_invalid")
                else:
                    local_ports.append(int(value))
                    all_ports.append(int(value))
            if len(local_ports) == 3 and len(set(local_ports)) != 3:
                _error(errors, "ports_not_distinct")
            if result.get("serial") != f"emulator-{ports.get('console_port')}":
                _error(errors, "serial_mismatch")
            if (isinstance(ports.get("console_port"), int)
                    and isinstance(ports.get("adb_port"), int)
                    and ports["adb_port"] != ports["console_port"] + 1):
                _error(errors, "adb_port_not_adjacent")
        snapshot = _safe_snapshot(result.get("snapshot")) if mode == "quick_boot" else None
        if mode == "quick_boot" and snapshot is None:
            _error(errors, "snapshot_name_invalid")
        if mode == "cold" and result.get("snapshot") is not None:
            _error(errors, "cold_snapshot_present")
        _verify_command(commands[index], mode=mode, snapshot=snapshot,
                        staged_name=staged_name, ports=ports, errors=errors)

        readiness = result.get("readiness")
        if (not _is_mapping(readiness) or not _bool(readiness, "ready")
                or readiness.get("state") != "device"
                or not _bool(readiness, "boot_completed")
                or not _bool(readiness, "package_manager_ready")):
            _error(errors, "readiness_incomplete")
        else:
            projection["counts"]["ready_instances"] += 1
        if not _is_mapping(readiness) or readiness.get("console_name") != staged_name:
            _error(errors, "console_identity_mismatch")
        if not _is_mapping(readiness) or not isinstance(readiness.get("identity"), str) \
                or not readiness.get("identity"):
            _error(errors, "guest_identity_missing")
        elif mode == "cold" and readiness.get("identity") != staged_name:
            _error(errors, "cold_guest_identity_mismatch")
        if _number(result.get("exit_code"), integer=True) != 0 or result.get("source_mutated") is not False:
            _error(errors, "instance_exit_or_mutation")

        elapsed = _number(result.get("elapsed_ms"))
        if elapsed is None or elapsed <= 0:
            _error(errors, "instance_timing_missing")
            elapsed = 0

        if mode == "quick_boot":
            loaded = result.get("snapshot_loaded_snapshots")
            log_lines = result.get("snapshot_log_lines")
            failures = result.get("snapshot_load_failure_lines")
            marker = any(isinstance(line, str) and _SNAPSHOT_MARKER.search(line)
                         and _SNAPSHOT_MARKER.search(line).group(1) == snapshot
                         for line in (log_lines if isinstance(log_lines, list) else []))
            if (result.get("boot_mode") != "quick_boot"
                    or result.get("boot_mode_evidence") != "snapshot_load_log"
                    or not isinstance(loaded, list) or snapshot not in loaded
                    or not marker or not isinstance(failures, list) or failures):
                _error(errors, "quick_boot_marker_missing")
            inventory = receipt.get("snapshot_inventory")
            if snapshot is None or not isinstance(inventory, list) or snapshot not in inventory:
                _error(errors, "snapshot_not_in_inventory")
            else:
                projection["snapshot_names"].append(snapshot)
        else:
            if result.get("boot_mode") != "cold":
                _error(errors, "cold_boot_mode_missing")

        resources_ready = result.get("resources_ready")
        resources_after = result.get("resources_after_ready")
        if telemetry and telemetry[index] != {
            "index": index, "ready": resources_ready, "after_ready": resources_after
        }:
            _error(errors, "telemetry_mismatch")
        resource_values: dict[str, int | float] = {}
        cgroup_values: list[str] = []
        for label, resource in (("ready", resources_ready), ("after", resources_after)):
            if not _is_mapping(resource) or not _bool(resource, "available"):
                _error(errors, f"resource_{label}_missing")
                continue
            cgroup = resource.get("cgroup")
            if not isinstance(cgroup, str) or not cgroup:
                _error(errors, f"cgroup_{label}_missing")
            else:
                cgroup_values.append(cgroup)
                projection["counts"]["cgroup_samples"] += 1
            rss = _memory_kb(resource.get("rss_kb"))
            peak = _memory_kb(resource.get("vm_peak_kb"))
            if rss is None:
                _error(errors, f"rss_{label}_missing")
            else:
                resource_values[f"rss_{label}_kb"] = rss
                projection["counts"]["rss_samples"] += 1
            if peak is None:
                _error(errors, f"vm_peak_{label}_missing")
            else:
                resource_values[f"vm_peak_{label}_kb"] = peak
        if cgroup_values:
            all_cgroups.append(cgroup_values[0])
        if len(cgroup_values) != 2:
            _error(errors, "cgroup_samples_incomplete")

        # Historical receipts predate the extra headroom check. Preserve
        # them without inferring a sample or upgrading their qualification.
        startup_budget = {}
        if ("startup_capacity_policy" in receipt or "scope_limit_bytes" in admitted
                or "startup_headroom_bytes" in admitted):
            budget = _number(admitted.get("scope_limit_bytes"), integer=True)
            headroom = _number(admitted.get("startup_headroom_bytes"), integer=True)
            if (receipt.get("startup_capacity_policy") != "scope-v1"
                    or budget != 4608 << 20 or headroom is None or not budget <= headroom < 2**63):
                _error(errors, "startup_headroom_invalid")
            else:
                startup_budget = {"scope_limit_bytes": budget, "startup_headroom_bytes": headroom}
        sample_ready, valid_ready = _sample(admitted.get("ready"))
        sample_after, valid_after = _sample(admitted.get("all_ready"))
        if not valid_ready or not valid_after:
            _error(errors, "admission_samples_incomplete")
        else:
            projection["counts"]["admitted_instances"] += 1
        if admitted.get("released") is not True:
            _error(errors, "admission_not_released")
        else:
            projection["counts"]["released_instances"] += 1
        requested = _number(admitted.get("requested_ns"), integer=True)
        admitted_ns = _number(admitted.get("admitted_ns"), integer=True)
        finished = _number(admitted.get("finished_ns"), integer=True)
        if requested is None or admitted_ns is None or finished is None \
                or not valid_ready or not valid_after:
            _error(errors, "admission_timing_missing")
            admission_ms = {}
        else:
            times = (requested, admitted_ns, sample_ready["at_ns"], sample_after["at_ns"], finished)
            windows.append(times[1:])
            if list(times) != sorted(times):
                _error(errors, "admission_timing_not_monotonic")
            admission_ms = {
                "request_to_admitted": round((admitted_ns - requested) / 1_000_000, 3),
                "admitted_to_ready": round((sample_ready["at_ns"] - admitted_ns) / 1_000_000, 3),
                "ready_sample_gap": round((sample_after["at_ns"] - sample_ready["at_ns"]) / 1_000_000, 3),
                "ready_to_released": round((finished - sample_after["at_ns"]) / 1_000_000, 3),
            }

        leak_expectations = {
            "stopped": True,
            "process_alive": False,
            "console_port_in_use": False,
            "adb_port_in_use": False,
            "grpc_port_in_use": False,
            "serial_present": False,
        }
        leak_ok = True
        for key, expected in leak_expectations.items():
            if not isinstance(leak.get(key), bool) or leak[key] is not expected:
                leak_ok = False
        if leak_ok:
            projection["counts"]["stopped_instances"] += 1
            projection["counts"]["leak_free_instances"] += 1
        else:
            _error(errors, "post_stop_leakage")
        changed_files = _number(writes.get("changed_files"), integer=True)
        bytes_before = _number(writes.get("bytes_before"), integer=True)
        bytes_after = _number(writes.get("bytes_after"), integer=True)
        if changed_files is None or bytes_before is None or bytes_after is None:
            _error(errors, "staging_write_telemetry_missing")
            changed_files = 0
            bytes_before = 0
            bytes_after = 0
        projection["instance_timings"].append({
            "index": index,
            "elapsed_ms": elapsed,
            "admission_ms": admission_ms,
        })
        projection["changed_files"].append({
            "index": index,
            "changed_files": changed_files,
            "bytes_before": bytes_before,
            "bytes_after": bytes_after,
        })
        projection["footprints"].append({
            "index": index,
            **resource_values,
            **startup_budget,
            "admission_ready_current_bytes": sample_ready.get("current_bytes"),
            "admission_ready_peak_bytes": sample_ready.get("peak_bytes"),
            "admission_after_current_bytes": sample_after.get("current_bytes"),
            "admission_after_peak_bytes": sample_after.get("peak_bytes"),
        })

    if len(all_ports) != len(set(all_ports)):
        _error(errors, "ports_not_distinct_across_instances")
    if len(all_cgroups) != len(set(all_cgroups)):
        _error(errors, "cgroups_not_distinct_across_instances")
    if len(windows) == instances:
        if any(a[1] >= b[0] for a, b in zip(windows, windows[1:])):
            _error(errors, "startup_not_staggered")
        if (max(row[1] for row in windows) > min(row[2] for row in windows)
                or max(row[2] for row in windows) > min(row[3] for row in windows)):
            _error(errors, "group_window_missing")
    projection["snapshot_names"] = sorted(set(projection["snapshot_names"]))
    projection["verified"] = not errors
    return projection, errors


def _empty_summary(status: str, errors: Sequence[str]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "status": status,
        "verified_cases": 0,
        "counts": {
            "receipts": 0,
            "expected_cases": len(EXPECTED_CASES),
            "instances": 0,
            "ready_instances": 0,
            "stopped_instances": 0,
            "leak_free_instances": 0,
            "admitted_instances": 0,
            "released_instances": 0,
            "rss_samples": 0,
            "cgroup_samples": 0,
        },
        "cases": [],
        "errors": list(dict.fromkeys(errors))[:_MAX_ERRORS],
    }


def summarize(receipts: list[dict]) -> dict:
    """Verify the four staged AVD cases and return a redacted projection."""

    if not isinstance(receipts, list):
        return _empty_summary("blocked", ["receipts_not_a_list"])
    errors: list[str] = []
    indexed: dict[tuple[str, int], Mapping[str, Any]] = {}
    configs, images = set(), set()
    for receipt in receipts:
        if not _is_mapping(receipt):
            _error(errors, "receipt_not_an_object")
            continue
        mode = receipt.get("mode")
        instances = receipt.get("instances")
        key = (mode, instances) if isinstance(mode, str) and type(instances) is int else None
        if key not in EXPECTED_CASES:
            _error(errors, "unexpected_case")
        elif key in indexed:
            _error(errors, "duplicate_case")
        else:
            indexed[key] = receipt
            source = receipt.get("source")
            if _is_mapping(source):
                if isinstance(source.get("config_sha256"), str):
                    configs.add(source["config_sha256"])
                image = source.get("system_image")
                if _is_mapping(image) and image.get("sha256") is not None:
                    digest = image["sha256"]
                    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
                        _error(errors, "invalid_system_image_digest")
                    else:
                        images.add(digest)
    if len(configs) > 1:
        _error(errors, "mixed_template_configuration")
    if len(images) > 1:
        _error(errors, "mixed_system_images")
    if len(receipts) != len(EXPECTED_CASES):
        _error(errors, "receipt_count_mismatch")
    for key in EXPECTED_CASES:
        if key not in indexed:
            _error(errors, "missing_case")

    cases: list[dict[str, Any]] = []
    counts = {
        "receipts": len(receipts),
        "expected_cases": len(EXPECTED_CASES),
        "instances": 0,
        "ready_instances": 0,
        "stopped_instances": 0,
        "leak_free_instances": 0,
        "admitted_instances": 0,
        "released_instances": 0,
        "rss_samples": 0,
        "cgroup_samples": 0,
    }
    verified_cases = 0
    for key in EXPECTED_CASES:
        receipt = indexed.get(key)
        if receipt is None:
            continue
        case, case_errors = verify_case(receipt, *key)
        cases.append(case)
        errors.extend(case_errors)
        if case["verified"]:
            verified_cases += 1
        counts["instances"] += key[1]
        for name in ("ready_instances", "stopped_instances", "leak_free_instances",
                     "admitted_instances", "released_instances", "rss_samples", "cgroup_samples"):
            counts[name] += case["counts"][name]
    errors = list(dict.fromkeys(errors))[:_MAX_ERRORS]
    if len(indexed) != len(EXPECTED_CASES):
        verified_cases = 0
    return {
        "schema_version": 1,
        "status": "passed" if not errors and verified_cases == len(EXPECTED_CASES) else "blocked",
        "verified_cases": verified_cases,
        "counts": counts,
        "cases": cases,
        "errors": errors,
    }


def _load_files(paths: Sequence[Path]) -> list[dict] | None:
    receipts: list[dict] = []
    try:
        for path in paths:
            value = decode(read(path))
            if not isinstance(value, dict):
                return None
            receipts.append(value)
    except (OSError, ValueError, TypeError):
        return None
    return receipts


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipts", nargs="+", type=Path)
    args = parser.parse_args(argv)
    receipts = _load_files(args.receipts)
    result = summarize(receipts) if receipts is not None else _empty_summary("blocked", ["receipt_load_failed"])
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0 if result["status"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
