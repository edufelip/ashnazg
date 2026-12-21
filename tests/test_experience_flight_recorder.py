import json
import subprocess
import struct
import sys
import zlib
import tempfile
import unittest
from pathlib import Path

from scripts.experience.flight_recorder import FlightRecorder, redact


IDENTITY = {"run_id": "r1", "case_id": "guest.home", "replica": 0, "attempt": 1,
            "worker_id": "w1", "session_id": "opaque", "generation": 1, "backend": "mock",
            "mode": "replay", "manifest_sha256": "a" * 64}


class RecorderTests(unittest.TestCase):
    def test_only_bounded_integer_observation_times_survive_frame_redaction(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = FlightRecorder(directory)
            for sample in (42, -1, True, "private", 1 << 64):
                recorder.event("frame", {"id": "counter", "observed_ns": sample})
            recorder.finish(identity=IDENTITY, status="inconclusive")
            lines = (Path(directory) / "events.jsonl").read_text().splitlines()
            values = [json.loads(line)["payload"].get("observed_ns") for line in lines]
            self.assertEqual(values, [42, None, None, None, None])

    @staticmethod
    def frame():
        raw = b"\x00\x01\x02\x03\xff"
        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)) \
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")

    def test_recorder_redacts_secrets_and_keeps_relative_diagnostics(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = FlightRecorder(directory, max_events=3, max_bytes=4096)
            recorder.event("action", {"id": "enter", "op": "tap", "target": {"testId": "login-guest-cta"}})
            recorder.event("network", {"host": "api.test", "path": "/items?token=secret", "status": 200, "duration_ms": 12})
            recorder.event("log", {"message": "Authorization: Bearer secret"})
            recorder.attach("logs/failure.log", b"secret\nvisible\n")
            recorder.finish(identity=IDENTITY, status="failed")
            raw = (Path(directory) / "events.jsonl").read_text()
            self.assertNotIn("secret", raw)
            self.assertTrue((Path(directory) / "manifest.json").is_file())
            self.assertIn("logs/failure.log", (Path(directory) / "receipt.json").read_text())
            self.assertNotIn(b"secret", (Path(directory) / "logs/failure.log").read_bytes())

    def test_recorder_refuses_unbounded_and_absolute_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = FlightRecorder(directory, max_events=1, max_bytes=256)
            with self.assertRaisesRegex(ValueError, "relative"):
                recorder.attach("/etc/passwd", b"x")
            with self.assertRaisesRegex(ValueError, "budget"):
                recorder.event("log", {"message": "x" * 1000})

    def test_recorder_rejects_symlinked_root_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            actual = root / "actual"
            actual.mkdir()
            alias = root / "alias"
            alias.symlink_to(actual, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "symlink"):
                FlightRecorder(alias / "run")

    def test_budget_overflow_is_failed_to_record_and_prior_events_survive(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = FlightRecorder(directory, max_events=1, max_bytes=256)
            recorder.event("action", {"id": "enter", "op": "tap"})
            with self.assertRaisesRegex(ValueError, "budget"):
                recorder.event("action", {"id": "later", "op": "tap"})
            receipt = recorder.finish(identity=IDENTITY, status="passed")
            self.assertEqual(receipt["status"], "failed_to_record")
            self.assertEqual(len((Path(directory) / "events.jsonl").read_text().splitlines()), 1)

    def test_subprocess_crash_leaves_durable_events_and_recovery_is_not_passing(self):
        with tempfile.TemporaryDirectory() as directory:
            script = (
                "from scripts.experience.flight_recorder import FlightRecorder; "
                "r=FlightRecorder(__import__('sys').argv[1]); "
                "r.event('frame', {'id':'counter', 'seq': 1, 'observed_ns': 42}); "
                "__import__('os')._exit(17)"
            )
            crashed = subprocess.run([sys.executable, "-c", script, directory],
                                     cwd=Path.cwd(), check=False)
            self.assertEqual(crashed.returncode, 17)
            events = Path(directory) / "events.jsonl"
            self.assertTrue(events.is_file())
            self.assertIn('"observed_ns":42', events.read_text())
            self.assertFalse((Path(directory) / "receipt.json").exists())

            receipt = FlightRecorder.recover(directory, identity=IDENTITY)
            self.assertEqual(receipt["status"], "failed_to_record")
            self.assertEqual(receipt["failure_code"], "recorder_crash")
            self.assertEqual(json.loads(events.read_text().splitlines()[0])["payload"]["observed_ns"], 42)

    def test_reopened_torn_journal_keeps_complete_prefix_and_marks_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = FlightRecorder(directory)
            recorder.event("action", {"id": "enter", "op": "tap"})
            journal = Path(directory) / "events.jsonl"
            with journal.open("ab") as stream:
                stream.write(b'{"index":1,"kind":"frame"')
            recovered = FlightRecorder.recover(directory, identity=IDENTITY)
            self.assertEqual(recovered["status"], "failed_to_record")
            self.assertEqual(len(journal.read_text().splitlines()), 1)

    def test_recovery_sanitizes_a_durable_journal_before_publishing_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = Path(directory) / "events.jsonl"
            journal.write_text(
                '{"index":0,"kind":"log","payload":{"message":"password=hunter2"}}\n',
                encoding="utf-8",
            )
            receipt = FlightRecorder.recover(directory, identity=IDENTITY)
            self.assertEqual(receipt["status"], "failed_to_record")
            self.assertNotIn("hunter2", journal.read_text())

    def test_redact_nested_fields_and_query_values(self):
        result = redact({"nested": {"Authorization": "Bearer secret", "path": "/x?password=secret"}})
        encoded = json.dumps(result)
        self.assertNotIn("secret", encoded)
        self.assertNotIn("password=", encoded)

    def test_redact_whitespace_credential_values(self):
        self.assertNotIn("hunter2", redact("password hunter2"))

    def test_recorder_strips_url_userinfo_and_withholds_assertion_reasons(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = FlightRecorder(directory)
            recorder.event("network", {"host": "https://user:password@example.test", "path": "/x",
                                        "status": 200})
            recorder.add_assertion("ready", "failed", "password hunter2")
            recorder.finish(identity=IDENTITY, status="failed")
            events = (Path(directory) / "events.jsonl").read_text()
            receipt = (Path(directory) / "receipt.json").read_text()
            self.assertNotIn("user:", events)
            self.assertNotIn("password@example", events)
            self.assertNotIn("hunter2", receipt)

    def test_recorder_bounds_assertion_reasons(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = FlightRecorder(directory)
            with self.assertRaisesRegex(ValueError, "reason"):
                recorder.add_assertion("ready", "failed", "x" * 2049)

    def test_frames_are_hash_only_by_default_and_png_only_when_retained(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = FlightRecorder(directory)
            frame = self.frame()
            summary = recorder.attach("frames/screen.png", frame, kind="frame")
            self.assertFalse(summary["retained"])
            self.assertFalse((Path(directory) / "frames/screen.png").exists())
            retained = recorder.attach("frames/retained.png", frame, kind="frame", retain=True)
            self.assertTrue(retained["retained"])
            self.assertTrue((Path(directory) / "frames/retained.png").is_file())

    def test_retained_frame_rejects_arbitrary_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "PNG"):
                FlightRecorder(directory).attach("frames/no.png", b"not-an-image", kind="frame", retain=True)

