import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts.suite_android import COUNTER, PACKAGE
from scripts.suite_cli import main, prepare
from scripts.suite_evidence import verify
from scripts.suite_io import encode, persist, sha
from scripts.suite_launch import LaunchWorker, read_command
from scripts.suite_runner import run_suite

FLOW = Path(__file__).resolve().parents[1] / "examples/suites/eight/increment.json"


class LaunchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        suite = self.root / "flows"
        suite.mkdir()
        (suite / "one.json").write_bytes(FLOW.read_bytes())
        self.options = dict(inputs={"backend": "adb", "mode": "relaunch", "agent": "a"*64,
                                    "fixture": "b"*64},
                            suite=str(suite), workers=1, platform="android", inspection={},
                            strategy="split", execute=True, serials=["emulator-5580"])
        self.manifest = prepare(dict(self.options, execute=False, hold_ready=True))
        self.options.update(hold_ready=True, workload_sha256=self.manifest["workload_sha256"])
        self.case = self.manifest["cases"]["fixture.increment"]
        self.worker = w = LaunchWorker(None, "emulator-5580", [], self.options["inputs"], hold=True)
        w.lease = dict(session_id="s1", generation=1, owner_id="o1", backend="adb",
                       mode="relaunch", proof="private")
        self.record = dict(run_id="r1", session_id="s1", generation=1, owner_id="o1",
                           case_id="fixture.increment", backend="adb", mode="relaunch",
                           manifest_sha256=sha(encode(self.manifest)))
        persist(self.root / "manifest.json", encode(self.manifest))
        persist(self.root / "0.assigned", encode(self.record))
        w.bind_assignment(self.root, 0, self.record)
        w._start = Mock()
        w._check = Mock()
        w._boot_id = Mock(return_value="boot")
        w.boot_id = "boot"
        w.device = Mock()
        w.device.adb_cmd.side_effect = self.device
        w._snapshot = Mock(side_effect=self.snapshot)
        w._confirm_counter = Mock()
        w._run_steps = Mock(return_value=("passed", []))
        self.cancel = threading.Event()
        self.window = f"abc {PACKAGE}/.MainActivity"
        self.sequence = 0
        self.output = []
        self.node = {"enabled": True, "testId": COUNTER, "id": 7, "text": "Count: 0"}
        self.nodes = [self.node]

    def device(self, *args, **kwargs):
        if args[:3] == ("shell", "pm", "path"):
            return SimpleNamespace(stdout=f"package:/data/app/{args[3]}/base.apk\n")
        if args[:2] == ("shell", "sha256sum"):
            digest = ("a" if "agent" in args[2] else "b") * 64
            return SimpleNamespace(stdout=digest+"  "+args[2]+"\n")
        self.assertEqual(args, ("shell", "dumpsys", "input"))
        return SimpleNamespace(stdout=f"FocusedWindows:\n  displayId=0, name='{self.window}'\n")

    def snapshot(self):
        self.sequence += 1
        return dict(snapshotId=self.sequence, truncated=False, nodes=self.nodes)

    def run_commands(self, *ops):
        def commands(*_):
            op = next(stream)
            if isinstance(op, dict):
                return op
            return {"op": op, "session_id": "s1", "generation": 1,
                    "sequence": len(self.output)}
        stream = iter(ops)
        with patch("scripts.suite_launch.read_command", side_effect=commands), \
                patch("scripts.suite_launch.publish", side_effect=self.output.append):
            return self.worker.perform(self.case, self.cancel)

    def test_live_ready_observe_then_continue_only_runs_frozen_case_once(self):
        self.assertEqual(self.run_commands("observe", "continue"), ("passed", []))
        self.assertEqual([v["status"] for v in self.output], ["ready", "observed"])
        self.assertEqual(self.output[0]["selector"], {"testId": COUNTER})
        self.assertEqual(self.output[0]["manifest_sha256"], self.record["manifest_sha256"])
        self.assertNotIn("private", json.dumps(self.output))
        self.assertNotIn("Count: 0", json.dumps(self.output))
        self.assertGreater(self.output[1]["snapshot_id"], self.output[0]["snapshot_id"])
        self.worker._run_steps.assert_called_once()
        self.assertTrue((self.root / "0.ready.json").is_file())

    def test_missing_pillow_is_named_before_any_worker_starts(self):
        with patch.dict("sys.modules", {"PIL": None}), \
                patch("scripts.suite_android.AndroidWorker") as worker, \
                patch("scripts.suite_cli.prepare", return_value={}), patch("builtins.print") as printed:
            code = main("binary", {"execute": True, "serials": ["emulator-5554"]})
        self.assertEqual(code, 2)
        worker.assert_not_called()
        self.assertEqual(json.loads(printed.call_args.args[0]), {"status": "blocked", "reason": "PillowRequired"})

    def test_held_request_requires_matching_frozen_workload(self):
        ordinary = prepare(dict(self.options, execute=False, hold_ready=False, workload_sha256=None))
        self.assertEqual(ordinary["inputs"]["launch_protocol"], "adb-ready-v1")
        self.assertEqual(self.manifest["inputs"]["launch_protocol"], "adb-hold-v1")
        self.assertEqual(prepare(self.options), self.manifest)
        for pin in [None, "c"*64]:
            with self.assertRaises(ValueError):
                prepare(dict(self.options, workload_sha256=pin))

    def test_release_cancels_without_action(self):
        self.assertEqual(self.run_commands("release"), ("canceled", []))
        self.worker._run_steps.assert_not_called()

    def test_observation_limit_prevents_action(self):
        with self.assertRaisesRegex(RuntimeError, "control limit"):
            self.run_commands(*(["observe"] * 16), "continue")
        self.assertEqual(len(self.output), 16)
        self.worker._run_steps.assert_not_called()

    def test_unchanged_snapshot_on_continue_cannot_authorize_action(self):
        self.worker._snapshot.side_effect = None
        self.worker._snapshot.return_value = self.snapshot()
        with self.assertRaisesRegex(RuntimeError, "stale observation"):
            self.run_commands("continue")
        self.worker._run_steps.assert_not_called()

    def test_cancellation_and_timeout_bound_a_partial_reply(self):
        import time
        r, w = os.pipe()
        with os.fdopen(r, "rb") as stream, os.fdopen(w, "wb", buffering=0) as writer:
            writer.write(b'{"op":"cont')
            with self.assertRaisesRegex(RuntimeError, "expired"):
                read_command(stream.fileno(), self.cancel, time.monotonic() + .01)
            self.cancel.set()
            with self.assertRaisesRegex(RuntimeError, "canceled"):
                read_command(stream.fileno(), self.cancel, time.monotonic() + 60)

    def test_verifier_requires_the_live_selector_and_continuation_on_the_same_boot(self):
        w = self.worker
        w.acquire = Mock(return_value=w.lease)
        w._run_steps.return_value = ("passed", [
            {"id": name, "status": "passed"} for name in self.case["assertions"]])
        identity = {"bundle_id": PACKAGE, "digest": w.inputs["fixture"]}
        w.teardown = dict(authority=dict(w.lease, state="released", endpoints=[], app_identity=identity),
                          boot_sha256=sha(b"boot"), forward="removed",
                          stopped=["dev.ashnazg.agent", PACKAGE])
        w.release = Mock(return_value=True)
        out = self.root / "result"
        command = dict(op="continue", session_id="s1", generation=1, sequence=1)
        with patch("scripts.suite_launch.publish"), \
                patch("scripts.suite_launch.read_command", return_value=command):
            summary = run_suite(self.manifest, out, [w])
        self.assertEqual(summary["status"], "passed")
        identity = json.loads((out / "identity.json").read_bytes())
        for name in ("ready", "continued"):
            path = out / f"0.{name}.json"
            original = path.read_bytes()
            path.unlink()
            self.assertEqual(verify(out, **identity)["status"], "incomplete")
            for change in (dict(generation=2), dict(boot_sha256="f"*64),
                           dict(selector={"testId": "foreign"}), dict(snapshot_id=0)):
                path.write_bytes(encode(dict(json.loads(original), **change)))
                self.assertEqual(verify(out, **identity)["status"], "incomplete")
            path.write_bytes(original)
        self.assertEqual(verify(out, **identity)["status"], "passed")

    def test_malformed_stale_and_replayed_commands_cannot_dispatch(self):
        valid = dict(op="continue", session_id="s1", generation=1, sequence=1)
        for change in [dict(generation=2), dict(generation=True), dict(sequence=True),
                       dict(session_id="s2"), dict(sequence=2), dict(op="tap"), dict(extra=True)]:
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    self.run_commands(dict(valid, **change))
                (self.root / "0.ready.json").unlink(missing_ok=True)
                self.output.clear()
                self.worker._run_steps.assert_not_called()

    def test_ambiguous_disabled_and_missing_selectors_do_not_publish(self):
        for self.nodes in ([], [self.node, self.node], [dict(self.node, enabled=False)]):
            with self.assertRaises(RuntimeError):
                self.run_commands("continue")
        self.assertFalse(self.output)
        self.worker._run_steps.assert_not_called()

    def test_foreign_window_boot_apk_and_stale_generation_never_publish(self):
        root = self.root
        for key in ("window", "boot", "fixture", "generation", "manifest"):
            with self.subTest(key=key):
                if key == "window":
                    self.window = "aaa com.other/.MainActivity"
                if key == "boot":
                    self.worker.boot_id = "old"
                if key == "fixture":
                    self.worker.inputs["fixture"] = "e"*64
                if key == "generation":
                    self.worker.lease["generation"] = 2
                if key == "manifest":
                    (root / "manifest.json").write_bytes(b"{}")
                with self.assertRaises(RuntimeError):
                    self.run_commands("continue")
                self.window = f"abc {PACKAGE}/.MainActivity"
                self.worker.boot_id = "boot"
                self.worker.inputs["fixture"] = "b"*64
                self.worker.lease["generation"] = 1
                self.assertFalse(self.output)
                self.worker._run_steps.assert_not_called()

    def test_bounded_input_refuses_eof_oversized_and_invalid_lines(self):
        import time
        for value in (b"", b"x"*1025, b"{}\n{}\n", b"not json\n"):
            r, w = os.pipe()
            with os.fdopen(r, "rb") as stream:
                os.write(w, value)
                os.close(w)
                with self.assertRaises((ValueError, RuntimeError)):
                    read_command(stream.fileno(), self.cancel, time.monotonic()+1)
