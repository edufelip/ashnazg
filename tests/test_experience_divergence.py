import unittest
import tempfile
import struct
import zlib
import json
from pathlib import Path

from scripts.experience.divergence import build_report, diff_bundles, render_html
from tests.fixtures.experience.support import record
from scripts.suite_io import encode, persist, sha


class DivergenceTests(unittest.TestCase):
    @staticmethod
    def png(red: int) -> bytes:
        raw = b"\x00" + bytes((red, 0, 0, 255))
        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)) \
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")

    def test_divergence_aligns_case_replica_step_and_frame(self):
        base = [record("r1", "guest.home", 0, "ready", "f1", "passed")]
        branch = [record("r2", "guest.home", 0, "ready", "f2", "failed")]
        report = build_report(base, branch)
        self.assertEqual(report["rows"][0]["key"], ["guest.home", 0, "ready"])
        self.assertEqual(report["rows"][0]["status"], {"base": "passed", "branch": "failed"})
        self.assertEqual(report["first_divergence"]["kind"], "status")

    def test_first_divergence_prefers_semantics_over_fresh_frame_hash_noise(self):
        base = [
            {"case_id": "fixture.a", "replica": 0, "step_id": "ready", "status": "passed",
             "assertions": [{"id": "ready", "status": "passed"}],
             "frame_sha256": "a" * 64, "elapsed_ns": 10},
            {"case_id": "fixture.b", "replica": 0, "step_id": "ready", "status": "passed",
             "assertions": [{"id": "ready", "status": "passed"}],
             "frame_sha256": "c" * 64, "elapsed_ns": 10},
        ]
        branch = [
            {"case_id": "fixture.a", "replica": 0, "step_id": "ready", "status": "passed",
             "assertions": [{"id": "ready", "status": "passed"}],
             "frame_sha256": "b" * 64, "elapsed_ns": 11},
            {"case_id": "fixture.b", "replica": 0, "step_id": "ready", "status": "failed",
             "assertions": [{"id": "ready", "status": "failed"}],
             "frame_sha256": "d" * 64, "elapsed_ns": 12},
        ]
        report = build_report(base, branch)
        self.assertEqual(report["first_divergence"]["key"], ["fixture.b", 0, "ready"])
        self.assertEqual(report["first_divergence"]["kind"], "status")

    def test_html_has_relative_safe_links_and_missing_rows(self):
        report = build_report([], [record("r2", "guest.home", 0, "ready", "f2", "failed")])
        html = render_html(report)
        self.assertIn("missing", html)
        self.assertIn("frames/f2.png", html)
        self.assertNotIn("file://", html)
        self.assertNotIn("/tmp/", html)

    def test_html_surfaces_sanitized_assertions_and_timing(self):
        report = build_report(
            [{"case_id": "fixture.ready", "replica": 0, "step_id": "ready", "status": "passed",
              "assertions": [{"id": "ready", "status": "passed", "reason": "hidden"}],
              "elapsed_ns": 11}],
            [{"case_id": "fixture.ready", "replica": 0, "step_id": "ready", "status": "failed",
              "assertions": [{"id": "ready", "status": "failed", "reason": "secret=hunter2"}],
              "elapsed_ns": 12}],
        )
        html = render_html(report)
        self.assertIn("ready", html)
        self.assertIn("11", html)
        self.assertNotIn("hunter2", html)

    def test_runner_nested_frames_are_compared_without_top_level_frames(self):
        with tempfile.TemporaryDirectory() as directory:
            base, branch = Path(directory) / "base", Path(directory) / "branch"
            for i, root in enumerate((base, branch)):
                path = root / "recordings" / "0" / "frames"
                path.mkdir(parents=True)
                (path / "counter.png").write_bytes(self.png(i + 1))
                (root / "recordings" / "0" / "receipt.json").write_text(
                    '{"case_id":"counter","replica":0,"status":"passed","assertions":[]}')
            report = diff_bundles(base, branch, include_frames=True)
            self.assertEqual(report["frame_diff"]["changed"], 1)
            self.assertEqual(report["frame_diff"]["frames"][0]["path"], "recordings/0/frames/counter.png")

    def test_retained_attachment_hash_is_checked_when_pixels_are_requested(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            path = base / "recordings" / "0"
            (path / "frames").mkdir(parents=True)
            (path / "frames/counter.png").write_bytes(self.png(1))
            frame = {"kind": "frame", "path": "frames/counter.png", "retained": True, "sha256": "f" * 64}
            (path / "receipt.json").write_text(json.dumps({
                "case_id": "counter", "replica": 0, "status": "passed", "assertions": [], "attachments": [frame]}))
            diff_bundles(base, base)
            with self.assertRaisesRegex(ValueError, "attachment hash"):
                diff_bundles(base, base, include_frames=True)

    def test_bundle_diff_is_hash_only_until_frames_are_opted_in(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            base, branch = root / "base", root / "branch"
            (base / "frames").mkdir(parents=True)
            (branch / "frames").mkdir(parents=True)
            (base / "frames/a.png").write_bytes(self.png(1))
            (branch / "frames/a.png").write_bytes(self.png(2))
            plain = diff_bundles(base, branch)
            self.assertEqual(plain["frame_diff"]["status"], "not_requested")
            compared = diff_bundles(base, branch, include_frames=True)
            self.assertEqual(compared["frame_diff"]["status"], "compared")
            self.assertEqual(compared["frame_diff"]["frames"][0]["different_pixels"], 1)

    def test_bundle_diff_uses_recorded_frame_hashes_without_reading_pixels(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            base, branch = root / "base", root / "branch"
            for bundle, digest in ((base, "a" * 64), (branch, "b" * 64)):
                recording = bundle / "recordings" / "0"
                recording.mkdir(parents=True)
                (recording / "receipt.json").write_bytes(
                    b'{"case_id":"fixture.ready","replica":0,"status":"passed","assertions":[{"id":"ready","status":"passed"}]}\n')
                (recording / "events.jsonl").write_bytes(
                    ('{"kind":"frame","payload":{"id":"ready","sha256":"' + digest + '"}}\n').encode())
            report = diff_bundles(base, branch)
            self.assertEqual(report["rows"][0]["change"], "changed")
            self.assertIsNone(report["rows"][0]["frames"]["base"]["path"])

    def test_runner_result_hashes_reject_an_altered_or_missing_recording(self):
        contents = {
            "receipt.json": encode({"case_id": "fixture.ready", "replica": 0,
                                    "status": "passed", "assertions": []}),
            "events.jsonl": b'{"kind":"frame","payload":{"id":"ready","sha256":"' + b"a" * 64 + b'"}}\n',
            "manifest.json": encode({"schema": 1}),
        }
        for changed in (None, *contents):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                recording = root / "recordings" / "0"
                recording.mkdir(parents=True)
                for name, data in contents.items():
                    (recording / name).write_bytes(data)
                (root / "0.result").write_bytes(encode({
                    "case_id": "fixture.ready", "replica": 0, "status": "passed", "assertions": [],
                    "recording": {name: sha(data) for name, data in contents.items()}}))
                if changed is None:
                    self.assertEqual(diff_bundles(root, root)["rows"][0]["change"], "same")
                    continue
                # Still valid JSON, so only the recorded digest can reveal the edit.
                (recording / changed).write_bytes(contents[changed] + b"\n")
                with self.assertRaisesRegex(ValueError, f"hash mismatch: {changed}"):
                    diff_bundles(root, root)
                (recording / changed).unlink()
                if changed != "receipt.json":
                    with self.assertRaises((OSError, ValueError)):
                        diff_bundles(root, root)

    def test_a_case_that_starts_failing_is_a_change_not_two_missing_rows(self):
        def bundle(root, status, assertions, stage=None):
            recording = root / "recordings" / "0"
            recording.mkdir(parents=True)
            receipt = {"case_id": "fixture.ready", "replica": 0, "status": status, "assertions": assertions}
            persist(recording / "receipt.json", encode(receipt))
            persist(root / "0.result", encode({**receipt, **({"failure_stage": stage} if stage else {})}))
            return root

        passed = [{"id": "open", "status": "passed"}, {"id": "done", "status": "passed"}]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            good = bundle(root / "good", "passed", passed)
            bad = bundle(root / "bad", "failed", [{"id": "open", "status": "failed"}], "open")
            report = diff_bundles(good, bad)
            self.assertEqual(len(report["rows"]), 1)
            self.assertEqual(report["first_divergence"]["key"], ["fixture.ready", 0, "open"])
            self.assertEqual(report["first_divergence"]["kind"], "status")
            self.assertEqual(report["rows"][0]["steps"], {"base": "done", "branch": "open"})
            # Two failures that stopped at different stages are not the same result.
            install = bundle(root / "install", "infrastructure_error", [], "install")
            launch = bundle(root / "launch", "infrastructure_error", [], "launch")
            self.assertEqual(diff_bundles(install, launch)["first_divergence"]["kind"], "step")

    def test_runner_bundle_uses_failure_stage_and_original_flow_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = {"schema": 1, "cases": {"fixture.ready": {"flow_sha256": "a" * 64}},
                        "entries": [["fixture.ready", 0]]}
            persist(root / "manifest.json", encode(manifest))
            recording = root / "recordings" / "0"
            recording.mkdir(parents=True)
            persist(recording / "receipt.json", encode({"case_id": "fixture.ready", "replica": 0,
                                                        "status": "failed", "assertions": []}))
            persist(recording / "events.jsonl", b'{"kind":"frame","payload":{"id":"ready","sha256":"' + b"a" * 64 + b'"}}\n')
            report = diff_bundles(root, root)
            self.assertEqual(report["rows"][0]["key"], ["fixture.ready", 0, "receipt"])
            self.assertEqual(report["rows"][0]["flow_sha256"]["base"], "a" * 64)
