"""Synthetic controls for the offline visual checks. No display or device."""
import copy
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
import zlib

from examples.workflows.visual_demo import generate
from scripts.workflows import visual


def picture(fill=0, ink=255, panel=0):
    """Draw a label over a toolbar, and a sliding panel beneath it."""
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))

    rows = []
    for y in range(48):
        row = bytearray([0] + [fill] * 32)
        if 3 <= y < 7:
            row[4:16] = bytes([ink]) * 12
        if y >= 48 - panel:
            row[1:] = b"\x80" * 32
        rows.append(row)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 32, 48, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))


class VisualTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "journey.json"
        for i in range(5):
            (self.root / f"step{i}.png").write_bytes(picture(panel=i * 6))
        (self.root / "blank.png").write_bytes(picture(0, 0))
        (self.root / "muted.png").write_bytes(picture(0, 35))
        (self.root / "light.png").write_bytes(picture(255, 0))

    def journey(self, steps):
        return dict(schema=1, clock="presentation", cadence_ms=20, theme="dark",
                    frames=[dict(png=f"step{s}.png", timestamp_ms=i * 20, deadline_ms=i * 20,
                                 action="open", keyboard=[0, 30, 32, 18], surface=[1, 10],
                                 controls=[dict(id="cta", role="text", bounds=[2, 2, 16, 6],
                                                foreground=[4, 4], background=[2, 3])])
                            for i, s in enumerate(steps)])

    def run_check(self, request):
        self.path.write_text(json.dumps(request))
        return visual.analyze(self.path)

    def test_severe_plants_and_known_good_journeys(self):
        # Each positive is paired with a clean sequence of the same length.
        for kind in ("jank", "stutter", "blank", "flash", "keyboard_overlap",
                     "clipping", "layout_shift", "contrast", "dark_mode", "reduced_motion"):
            with self.subTest(kind=kind):
                # Distinct controls include static screens, intentional movement,
                # a single transition, and an accepted reduced-motion cut.
                clean = self.journey({
                    "flash": [0, 0, 0, 0, 0],
                    "blank": [0, 0, 0, 1, 2],
                    "contrast": [2, 1, 0, 0, 0],
                    "dark_mode": [1, 0, 0, 0, 1],
                    "keyboard_overlap": [0, 0, 2, 3, 4],
                    "clipping": [1, 2, 3, 4, 4],
                    "layout_shift": [4, 3, 2, 1, 0],
                    "jank": [0, 1, 2, 3, 3],
                }.get(kind, [0, 1, 2, 3, 4]))
                if kind == "stutter":
                    clean["expect_motion"] = True
                if kind == "reduced_motion":
                    clean["baseline"] = copy.deepcopy(clean["frames"])
                    clean["motion"] = "reduced"
                    clean["frames"] = self.journey([0, 0, 4, 4, 4])["frames"]
                broken = copy.deepcopy(clean)
                frame = broken["frames"][2]
                control = frame["controls"][0]
                if kind == "jank":
                    frame["deadline_ms"] = 21
                    frame["timestamp_ms"] = 57
                elif kind == "stutter":
                    broken["frames"] = self.journey([0, 0, 0, 0, 4])["frames"]
                elif kind == "blank":
                    frame["png"] = "blank.png"
                elif kind == "flash":
                    frame["png"] = "step4.png"
                elif kind == "keyboard_overlap":
                    frame["keyboard"] = [0, 3, 32, 45]
                elif kind == "clipping":
                    control["bounds"][0] = -2
                elif kind == "layout_shift":
                    control["bounds"][1] += 16
                elif kind == "contrast":
                    frame["png"] = "muted.png"
                elif kind == "dark_mode":
                    frame["png"] = "light.png"
                elif kind == "reduced_motion":
                    broken["frames"] = copy.deepcopy(broken["baseline"])
                good = self.run_check(clean)
                self.assertEqual((good["status"], good["findings"]), ("passed", []))
                bad = self.run_check(broken)
                self.assertEqual(bad["status"], "failed")
                hit = next(f for f in bad["findings"] if f["kind"] == kind)
                index = hit["frame"]
                self.assertEqual(hit["timestamp_ms"], broken["frames"][index]["timestamp_ms"])
                self.assertEqual(hit["png"], broken["frames"][index]["png"])
                if kind == "flash":
                    self.assertEqual((index, hit["duration_ms"]), (2, 20))

    def test_late_frames_concentrated_in_one_action(self):
        request = self.journey([0] * 100)
        for i, row in enumerate(request["frames"]):
            row["action"] = "scroll" if 30 <= i < 40 else "idle"
            if i in range(30, 40, 2):
                row["timestamp_ms"] += 7
        report = self.run_check(request)
        self.assertEqual(report["timing"]["overall"]["late_rate"], .05)
        scroll = report["timing"]["actions"]["scroll"]
        self.assertEqual((scroll["late_rate"], scroll["longest_miss_ms"]), (.5, 7))
        request["frames"][33].pop("deadline_ms")
        self.assertIsNone(self.run_check(request)["timing"]["overall"]["late_rate"])
        request = self.journey([0, 1, 2])
        request["cadence_ms"] = 10
        for i, row in enumerate(request["frames"]):
            row.update(action="dismiss", timestamp_ms=i * 10, deadline_ms=i * 10)
        request["frames"][2]["timestamp_ms"] += 3
        timing = self.run_check(request)["timing"]["actions"]["dismiss"]
        self.assertEqual((timing["late_rate"], timing["longest_miss_ms"]), (1 / 3, 3))

    def test_equal_gray_label_and_background(self):
        (self.root / "gray.png").write_bytes(picture(96, 96, panel=12))
        request = self.journey([0, 0, 0])
        for row in request["frames"]:
            row["png"] = "gray.png"
        result = self.run_check(request)
        self.assertEqual([hit["ratio"] for hit in result["findings"]], [1, 1, 1])

    def test_partial_observations_do_not_pass(self):
        for field in ("png", "timestamp_ms", "deadline_ms", "controls", "foreground", "surface"):
            with self.subTest(field=field):
                request = self.journey([0, 0, 0])
                row = request["frames"][1]
                (row["controls"][0] if field == "foreground" else row).pop(field)
                self.assertEqual(self.run_check(request)["status"], "inconclusive")
        request = self.journey([0, 0, 0])
        request["clock"] = "capture"
        request["frames"][-1]["timestamp_ms"] = 400
        report = self.run_check(request)
        self.assertEqual(report["status"], "inconclusive")
        self.assertEqual(report["findings"], [])
        self.assertIsNone(report["timing"]["overall"]["late_rate"])
        self.assertEqual(report["gaps"][0]["duration_ms"], 380)
        for frames in ([], [0], [0, 1]):
            self.assertEqual(self.run_check(self.journey(frames))["status"], "inconclusive")

    def test_mismatched_or_missing_baseline_cannot_clear_reduced_motion(self):
        request = self.journey([0, 1, 2])
        request["motion"] = "reduced"
        for steps in ([], [0, 0, 0], [0, 1, 3], [2, 1, 2]):
            request["baseline"] = self.journey(steps)["frames"]
            self.assertEqual(self.run_check(request)["status"], "inconclusive")

    def test_written_evidence_is_private_and_never_replaced(self):
        request = self.journey([0] * 3)
        self.path.write_text(json.dumps(request))
        output = self.root / "report.json"
        args = ["visual", "--input", str(self.path), "--output", str(output)]
        with redirect_stdout(io.StringIO()), patch("socket.socket", side_effect=AssertionError), \
                patch("subprocess.Popen", side_effect=AssertionError):
            self.assertEqual(visual.main(args), 0)
            saved = output.read_bytes()
            self.assertEqual(visual.main(args), 2)
            self.assertEqual(output.read_bytes(), saved)
            self.assertEqual(output.stat().st_mode & 0o077, 0)
            self.assertEqual(json.loads(saved)["frames"][0]["controls"][0]["contrast_ratio"], 21)
            self.assertEqual(json.loads(saved), visual.analyze(self.path))

    def test_unsafe_or_malformed_evidence(self):
        (self.root / "linked").symlink_to(self.root)
        (self.root / "alias.png").symlink_to(self.root / "step0.png")
        for name in ("../step0.png", str(self.root / "step0.png"), "alias.png",
                     "linked/step0.png", "https://example.org/key.png"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                request = self.journey([0] * 3)
                request["frames"][0]["png"] = name
                self.run_check(request)
        for name in ("missing.png", "corrupt.png"):
            (self.root / "corrupt.png").write_bytes(b"not a PNG")
            request = self.journey([0] * 3)
            request["frames"][1]["png"] = name
            self.assertEqual(self.run_check(request)["status"], "inconclusive")
        request = self.journey([0] * 3)
        request["expectMotion"] = True
        with self.assertRaises(ValueError):
            self.run_check(request)
        for value in (0, -1, True, float("nan")):
            request = self.journey([0] * 3)
            request["frames"][1]["timestamp_ms"] = value
            with self.assertRaises(ValueError):
                self.run_check(request)

    def test_checkout_demo_catches_flash_while_keyboard_moves(self):
        recording = self.root / "checkout"
        generate(recording)
        self.assertEqual(visual.analyze(recording / "good.json")["status"], "passed")
        report = visual.analyze(recording / "broken.json")
        hits = [(hit["frame"], hit["kind"]) for hit in report["findings"]]
        self.assertEqual(hits[0], (1, "keyboard_overlap"))
        self.assertIn((2, "flash"), hits)
        self.assertIn((3, "jank"), hits)
        self.assertNotIn("contrast", {kind for _, kind in hits})
        self.assertIn("obscured_contrast_samples", report["missing"])

    def test_capture_gaps_cannot_establish_a_freeze(self):
        request = self.journey([0, 0, 0, 0])
        request.update(clock="capture", expect_motion=True)
        request["frames"][-1]["timestamp_ms"] = 300
        report = self.run_check(request)
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["status"], "inconclusive")

    def test_unequal_lengths_and_other_roles(self):
        request = self.journey([0, 4, 4])
        request.update(motion="reduced", baseline=self.journey([0, 1, 2, 3, 4])["frames"])
        self.assertEqual(self.run_check(request)["motion_comparison"]["reduced_px_fraction_ms"], 0)
        request = self.journey([0] * 3)
        request["theme"] = "high_contrast"
        (self.root / "icon.png").write_bytes(picture(255, 140))
        for row in request["frames"]:
            row["png"] = "icon.png"
            row["controls"][0].update(role="icon", id="delete")
        self.assertEqual(self.run_check(request)["status"], "passed")
        request["frames"][1]["controls"][0].update(role="text")
        hit, = self.run_check(request)["findings"]
        self.assertEqual((hit["kind"], hit["minimum"]), ("contrast", 4.5))
        self.assertAlmostEqual(hit["ratio"], 3.36, places=2)

    def test_missing_keyboard_state_and_parent_clipping(self):
        request = self.journey([0, 0, 0])
        request["frames"][1].pop("keyboard")
        self.assertEqual(self.run_check(request)["status"], "inconclusive")
        for row in request["frames"]:
            row.pop("keyboard", None)
        self.assertIn("keyboard_overlap", self.run_check(request)["not_requested"])
        request["frames"][2]["controls"][0]["clip"] = [0, 0, 12, 12]
        hit, = self.run_check(request)["findings"]
        self.assertEqual(hit["kind"], "clipping")

    def test_specific_output_symlink_and_ambiguous_json_rejected(self):
        self.path.write_text('{"schema":1,"schema":1}')
        with self.assertRaises(ValueError):
            visual.analyze(self.path)
        self.run_check(self.journey([0] * 3))
        (self.root / "alias").symlink_to(self.root)
        path = self.root / "alias" / "report.json"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(visual.main(["visual", "--input", str(self.path), "--output", str(path)]), 2)
        self.assertFalse(path.exists())
