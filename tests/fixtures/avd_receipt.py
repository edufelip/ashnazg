"""Synthetic Android emulator receipts shared by startup and overlap checks."""
import copy


def receipt(mode: str, instances: int, *, base_port: int, base_ns: int) -> dict:
    snapshot = "default_boot" if mode == "quick_boot" else None
    commands = []
    results = []
    leakage = []
    writes = []
    admission = []
    for index in range(instances):
        console = base_port + index * 4
        adb = console + 1
        grpc = base_port + 3000 + index * 4
        staged = f"ashnazg-baseline-{index}"
        command = [
            "/opt/android/emulator",
            "-avd", staged,
            "-read-only", "-no-window", "-no-audio", "-no-boot-anim",
            "-snapshot", snapshot,
            "-no-snapshot-save", "-no-metrics", "-gpu", "swiftshader_indirect",
            "-grpc-use-token", "-port", str(console), "-grpc", str(grpc),
        ] if mode == "quick_boot" else [
            "/opt/android/emulator",
            "-avd", staged,
            "-read-only", "-no-window", "-no-audio", "-no-boot-anim",
            "-no-snapshot-load", "-no-snapshot-save", "-no-metrics",
            "-gpu", "swiftshader_indirect", "-grpc-use-token",
            "-port", str(console), "-grpc", str(grpc),
        ]
        commands.append(command)
        cgroup = f"0::/user.slice/ashnazg-avd-{index}.scope"
        result = {
            "index": index,
            "serial": f"emulator-{console}",
            "snapshot": snapshot,
            "staged_name": staged,
            "exit_code": 0,
            "source_mutated": False,
            "boot_mode": mode,
            "boot_mode_evidence": "snapshot_load_log" if mode == "quick_boot" else "explicit_launch_args",
            "snapshot_loaded_snapshots": [snapshot] if snapshot else [],
            "snapshot_log_lines": [f"Successfully loaded snapshot '{snapshot}' in 10 ms"] if snapshot else [],
            "snapshot_load_failure_lines": [],
            "readiness": {
                "ready": True,
                "state": "device",
                "boot_completed": True,
                "package_manager_ready": True,
                "identity": "SignedOutTemplate" if snapshot else staged,
                "console_name": staged,
            },
            "resources_ready": {
                "available": True, "rss_kb": "1000 kB", "vm_peak_kb": "2000 kB", "cgroup": cgroup,
            },
            "resources_after_ready": {
                "available": True, "rss_kb": "1100 kB", "vm_peak_kb": "2100 kB", "cgroup": cgroup,
            },
            "elapsed_ms": 8.0 + index / 10,
            "ports": {"console_port": console, "adb_port": adb, "grpc_port": grpc},
        }
        results.append(result)
        leakage.append({
            "index": index,
            "stopped": True,
            "process_alive": False,
            "console_port_in_use": False,
            "adb_port_in_use": False,
            "grpc_port_in_use": False,
            "serial_present": False,
        })
        writes.append({
            "index": index, "changed_files": 2, "bytes_before": 100, "bytes_after": 200,
        })
        requested = base_ns + index * 100_000_000
        admitted = requested + 1_000_000
        ready = admitted + 10_000_000
        after = base_ns + instances * 100_000_000 + index * 1_000_000
        finished = after + 10_000_000
        admission.append({
            "index": index,
            "requested_ns": requested,
            "admitted_ns": admitted,
            "ready": {
                "at_ns": ready, "current_bytes": 100, "peak_bytes": 200,
                "anon_bytes": 80, "file_bytes": 20,
            },
            "all_ready": {
                "at_ns": after, "current_bytes": 110, "peak_bytes": 210,
                "anon_bytes": 85, "file_bytes": 25,
            },
            "released": True,
            "finished_ns": finished,
        })
    source = {"path": "/home/private/source.avd", "source_mutated": False,
              "config_sha256": "a" * 64, "system_image": {"sha256": "b" * 64}}
    return {
        "schema_version": 2,
        "status": "passed",
        "execution": "host",
        "mode": mode,
        "instances": instances,
        "source": source, "source_after": copy.deepcopy(source),
        "source_mutated": False,
        "host_file_writes": {"source_changed": False, "source_files_before": 10, "source_files_after": 10},
        "cleanup": {
            "processes_stopped": True, "staging_removed": True,
            "staging_preserved_for_recovery": False,
        },
        "errors": [],
        "commands": commands,
        "instance_results": results,
        "resource_telemetry": [
            {"index": r["index"], "ready": copy.deepcopy(r["resources_ready"]),
             "after_ready": copy.deepcopy(r["resources_after_ready"])} for r in results
        ],
        "post_stop_leakage": leakage,
        "staging_file_writes": writes,
        "admission": admission,
        "elapsed_ms": 500.0,
        "snapshot_inventory": [snapshot] if snapshot else [],
        "staging": {"android_avd_home": "/home/private/staged"},
    }
