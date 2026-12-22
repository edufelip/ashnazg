import io
import hashlib
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import avd_baseline
from scripts.avd_baseline import (
    AvdBaselineError,
    build_instance_plan,
    inspect_avd_source,
    launch_args,
    parse_port_set,
    parse_emulator_log,
    parse_snapshot_inventory,
    parse_snapshot_log_evidence,
    run_staged_baseline,
    staging_launch_args,
    run_baseline,
)


class FakeProcess:
    def __init__(self, command, snapshot_log_text=None):
        self.command = command
        if "-snapshot" in command:
            snapshot = command[command.index("-snapshot") + 1]
            self.stdout = io.StringIO(snapshot_log_text or
                                      f"Successfully loaded snapshot '{snapshot}' in 42 ms\n")
        else:
            self.stdout = io.StringIO("")
        self.alive = True
        self.returncode = None
        self.pid = None

    def poll(self):
        return None if self.alive else self.returncode

    def terminate(self):
        self.alive = False
        self.returncode = 0

    def kill(self):
        self.terminate()

    def wait(self, timeout=None):
        self.alive = False
        self.returncode = 0
        return self.returncode


class AvdBaselineTests(unittest.TestCase):
    def test_a_full_log_is_still_drained_so_the_emulator_never_blocks(self):
        stream = io.StringIO(("x" * 99 + "\n") * 10)
        output = []
        with patch.object(avd_baseline, "MAX_LOG_BYTES", 250):
            avd_baseline._read_process_log(SimpleNamespace(stdout=stream), output, threading.Event())
        self.assertEqual(stream.read(), "")
        self.assertEqual(len("".join(output)), 300)

    def test_sdk_directory_pins_image_and_actual_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'demo.avd'
            source.mkdir()
            (source / 'config.ini').write_text('image.sysdir.1=images/api/\n')
            image = root / 'images/api'
            image.mkdir(parents=True)
            (image / 'source.properties').write_text('AndroidVersion.ApiLevel=35\nSystemImage.Abi=x86_64\n')
            (image / 'system.img').write_bytes(b'version one')
            observed = inspect_avd_source(source, sdk_root=root)
            self.assertEqual(observed['api'], '35')
            self.assertEqual(observed['abi'], 'x86_64')
            self.assertEqual(observed['system_image']['sha256'], hashlib.sha256(b'version one').hexdigest())

    def test_snapshot_boot_identity_does_not_replace_live_console_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'Pixel.avd'
            source.mkdir()
            (source / 'config.ini').write_text('abi.type=x86_64\n')
            result, _ = self._fake_parent_runner(source, root / 'out', mode='quick_boot',
                                                  snapshots=['clean'], console_name='Pixel')
            self.assertEqual(result['status'], 'blocked')
            self.assertIn('emulator console', result['errors'][0])

    def _fake_parent_runner(self, source, output, *, instances=1, mode="cold", snapshots=None,
                            snapshot_log_text=None, console_name=None):
        processes = {}
        commands = []
        if mode == "quick_boot":
            (source / "userdata-qemu.img.qcow2").write_bytes(b"test")
            snapshot = source / "snapshots" / "clean"
            snapshot.mkdir(parents=True, exist_ok=True)
            for key in ("snapshot.pb", "ram.bin"):
                (snapshot / key).write_bytes(b"test")

        def factory(command, **kwargs):
            process = FakeProcess(command, snapshot_log_text=snapshot_log_text)
            serial = f"emulator-{command[command.index('-port') + 1]}"
            staged = command[command.index('-avd') + 1]
            processes[serial] = (process, staged)
            commands.append(command)
            return process

        def runner(command, **kwargs):
            if command[:3] == ["qemu-img", "snapshot", "-l"]:
                self.assertNotIn(str(source), command[-1])
                return (0, "1   clean    0 2026-12-21 16:03:12   00:00:37.991\n")
            if command[0] != "adb":
                return (1, "")
            serial = command[2]
            process, staged = processes[serial]
            args = command[3:]
            if args == ["get-state"]:
                return (0, "device\n") if process.alive else (1, "")
            if args == ["shell", "getprop", "sys.boot_completed"]:
                return (0, "1\n")
            if args == ["shell", "cmd", "package", "list", "packages"]:
                return (0, "package:android\n")
            if args == ["shell", "getprop", "ro.boot.qemu.avd_name"]:
                return (0, ("Pixel" if mode == "quick_boot" else staged) + "\n")
            if args == ["emu", "avd", "name"]:
                return (0, (console_name or staged) + "\nOK\n")
            raise AssertionError(command)

        with patch("scripts.avd_baseline._port_in_use", return_value=False):
            receipt = run_staged_baseline(
                output,
                source_avd_dir=source,
                avd="Pixel",
                mode=mode,
                instances=instances,
                ports=[{"console_port": 45554 + index * 2,
                        "adb_port": 45555 + index * 2,
                        "grpc_port": 48554 + index} for index in range(instances)],
                snapshot_names=snapshots,
                runner=runner,
                process_factory=factory,
                staging_parent=output.parent / "stage-parent",
            )
        return receipt, commands

    def test_baseline_receipt_distinguishes_cold_and_quick_boot(self):
        cold = parse_emulator_log("boot completed\nmode cold\n")
        quick = parse_emulator_log("boot completed\nmode quick_boot\n")
        self.assertEqual(cold["boot_mode"], "cold")
        self.assertEqual(quick["boot_mode"], "quick_boot")
        self.assertFalse(cold["source_mutated"])
        self.assertFalse(quick["source_mutated"])

    def test_launch_args_are_read_only_and_quick_boot_requires_inventory(self):
        self.assertEqual(
            launch_args("Pixel", "cold", None),
            ["-avd", "Pixel", "-read-only", "-no-window", "-no-audio", "-no-boot-anim", "-no-snapshot-load"],
        )
        self.assertIn("-snapshot", launch_args("Pixel", "quick_boot", "snap-1"))
        with self.assertRaisesRegex(AvdBaselineError, "snapshot"):
            launch_args("Pixel", "quick_boot", None)

    def test_inventory_does_not_assume_quickboot(self):
        self.assertEqual(parse_snapshot_inventory("snapshot: clean\nsnapshot: seeded\n"), ("clean", "seeded"))
        self.assertEqual(parse_snapshot_inventory("Snapshot list:\nName: clean\n"), ("clean",))
        # A name such as quickboot is valid only because it was returned by
        # inventory; launch_args still rejects a missing explicit name.
        self.assertEqual(parse_snapshot_inventory("quickboot\n"), ("quickboot",))

    def test_snapshot_log_evidence_accepts_matching_load_and_rejects_fallback(self):
        loaded = parse_snapshot_log_evidence(
            "Successfully loaded snapshot 'clean' in 42 ms\n")
        self.assertEqual(loaded["loaded_snapshots"], ("clean",))
        failed = parse_snapshot_log_evidence(
            "Snapshot 'clean' not found; falling back to cold boot\n")
        self.assertTrue(failed["failure_lines"])

    def test_four_instance_plan_requires_distinct_authority_allocations(self):
        ports = [
            {"console_port": 5554 + i * 2, "adb_port": 5555 + i * 2, "grpc_port": 8554 + i}
            for i in range(4)
        ]
        plan = build_instance_plan("Pixel", "quick_boot", ["s1", "s2", "s3", "s4"], instances=4, ports=ports)
        self.assertEqual([row["snapshot"] for row in plan], ["s1", "s2", "s3", "s4"])
        self.assertEqual(len({row["ports"]["console_port"] for row in plan}), 4)

    def test_read_only_fake_baseline_records_readiness_and_source_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            avd = Path(directory) / "Pixel.avd"
            avd.mkdir()
            (avd / "config.ini").write_text(
                "AndroidVersion.ApiLevel=35\n"
                "abi.type=x86_64\n"
                "hw.ramSize=4096\n"
                "image.sysdir.1=system-images/android-35/x86_64/\n"
            )
            receipt = run_baseline(
                Path(directory) / "out",
                avd="Pixel",
                avd_dir=avd,
                mode="cold",
                runner=lambda command: (0, "boot completed\nmode cold\npackage manager ready\nserial=emulator-5554\n"),
            )
        self.assertEqual(receipt["status"], "passed")
        self.assertEqual(receipt["instance_results"][0]["serial"], "emulator-5554")
        self.assertFalse(receipt["source"]["source_mutated"])

    def test_mutation_marker_blocks_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            avd = Path(directory) / "Pixel.avd"
            avd.mkdir()
            (avd / "config.ini").write_text("AndroidVersion.ApiLevel=35\n")
            receipt = run_baseline(
                Path(directory) / "out",
                avd="Pixel",
                avd_dir=avd,
                runner=lambda command: (0, "boot completed\nmode cold\npackage manager ready\nsource_mutated=true\n"),
            )
        self.assertEqual(receipt["status"], "blocked")
        self.assertIn("mutation", receipt["errors"][0])

    def test_staged_parent_runner_keeps_source_unchanged_and_cleans_private_home(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Pixel.avd"
            source.mkdir()
            (source / "config.ini").write_text("AndroidVersion.ApiLevel=35\nabi.type=x86_64\n")
            original = (source / "config.ini").read_bytes()
            receipt, commands = self._fake_parent_runner(source, root / "out")
            after = (source / "config.ini").read_bytes()
        self.assertEqual(receipt["status"], "passed")
        self.assertTrue(receipt["cleanup"]["staging_removed"])
        self.assertFalse(receipt["source_mutated"])
        self.assertEqual(after, original)
        self.assertIn("-no-snapshot-save", commands[0])
        self.assertIn("-read-only", commands[0])
        self.assertIn("-grpc-use-token", commands[0])
        self.assertIn("-no-metrics", commands[0])
        self.assertEqual(commands[0][commands[0].index("-gpu") + 1], "swiftshader_indirect")
        self.assertEqual(receipt["instance_results"][0]["readiness"]["identity"], "ashnazg-baseline-0")

    def test_quick_boot_confirms_private_inventory_and_reuses_one_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Pixel.avd"
            source.mkdir()
            (source / "config.ini").write_text("AndroidVersion.ApiLevel=35\nabi.type=x86_64\n")
            receipt, commands = self._fake_parent_runner(
                source, root / "out", instances=4, mode="quick_boot", snapshots=["clean"])
        self.assertEqual(receipt["status"], "passed")
        self.assertEqual(receipt["snapshot_inventory"], ["clean"])
        self.assertEqual([command[command.index("-snapshot") + 1] for command in commands],
                         ["clean"] * 4)

    def test_quick_boot_without_matching_load_evidence_is_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Pixel.avd"
            source.mkdir()
            (source / "config.ini").write_text("AndroidVersion.ApiLevel=35\nabi.type=x86_64\n")
            receipt, _ = self._fake_parent_runner(
                source, root / "out", mode="quick_boot", snapshots=["clean"],
                snapshot_log_text="Snapshot 'clean' not found; falling back to cold boot\n")
        self.assertEqual(receipt["status"], "blocked")
        self.assertIn("fallback/error", receipt["errors"][0])
        self.assertTrue(receipt["instance_results"][0]["snapshot_log_lines"])

    def test_failed_process_shutdown_preserves_private_staging(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Pixel.avd"
            source.mkdir()
            (source / "config.ini").write_text("AndroidVersion.ApiLevel=35\nabi.type=x86_64\n")
            with patch("scripts.avd_baseline._stop_process", return_value=False):
                receipt, _ = self._fake_parent_runner(source, root / "out")
            staged_home = Path(receipt["staging"]["android_avd_home"])
            self.assertEqual(receipt["status"], "blocked")
            self.assertFalse(receipt["cleanup"]["staging_removed"])
            self.assertTrue(receipt["cleanup"]["staging_preserved_for_recovery"])
            self.assertTrue(staged_home.exists())

    def test_four_instance_parent_runner_requires_and_uses_distinct_staged_instances(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Pixel.avd"
            source.mkdir()
            (source / "config.ini").write_text("AndroidVersion.ApiLevel=35\nabi.type=x86_64\n")
            receipt, commands = self._fake_parent_runner(source, root / "out", instances=4)
        self.assertEqual(receipt["status"], "passed")
        self.assertEqual(len(commands), 4)
        self.assertEqual({command[command.index("-avd") + 1] for command in commands},
                         {f"ashnazg-baseline-{index}" for index in range(4)})
        self.assertEqual(len({row["serial"] for row in receipt["instance_results"]}), 4)

    def test_explicit_port_set_and_staged_quick_boot_command(self):
        allocation = parse_port_set("5554,5555,8554")
        self.assertEqual(allocation, {"console_port": 5554, "adb_port": 5555, "grpc_port": 8554})
        args = staging_launch_args("ashnazg-baseline-0", "quick_boot", "clean", allocation)
        self.assertIn(("-snapshot", "clean"), list(zip(args, args[1:])))
        self.assertIn("-read-only", args)
        self.assertIn("-grpc-use-token", args)
        self.assertIn("-no-metrics", args)
        self.assertEqual(args[args.index("-gpu") + 1], "swiftshader_indirect")
        with self.assertRaisesRegex(AvdBaselineError, "ADB port"):
            parse_port_set("5554,5556,8554")


if __name__ == "__main__":
    unittest.main()
