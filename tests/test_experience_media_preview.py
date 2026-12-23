"""Tests for offline campaign media preview and safe-area checks (G03)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.experience.__main__ import main as cli_main
from scripts.experience.media_preview import (
    DEFAULT_GUIDES,
    evaluate,
    render_svg,
    write_svg_atomic,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_PATH = REPO_ROOT / "examples" / "social" / "media-preview.json"


def _base_vertical_request(**overrides) -> dict:
    request = {
        "schema": 1,
        "guide_id": "vertical_9x16_v1",
        "source": {"width_px": 1080, "height_px": 1920, "rotation_deg": 0},
        "crop_anchor": {"x": 0.5, "y": 0.5},
        "handle": {
            "label": "@ashnazg_demo",
            "x": 80,
            "y": 180,
            "width": 260,
            "height": 48,
        },
        "logo": {
            "label": "Brand logo",
            "x": 80,
            "y": 260,
            "width": 120,
            "height": 120,
        },
        "caption": {
            "label": "Sample subtitle",
            "x": 80,
            "y": 1520,
            "width": 820,
            "height": 120,
        },
    }
    request.update(overrides)
    return request


class MediaPreviewTests(unittest.TestCase):
    def test_worked_example_caption_overlap_80px(self) -> None:
        request = _base_vertical_request(
            caption={
                "label": "Subtitle line",
                "x": 80,
                "y": 1680,
                "width": 820,
                "height": 120,
            }
        )
        report = evaluate(request)

        self.assertEqual(report["status"], "assessed")
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["overlap_px"], 80)
        self.assertEqual(report["max_overlap_px"], 80)
        self.assertIs(report["needs_review"], True)
        self.assertEqual(report["captions_status"], "assessed")
        self.assertEqual(report["live_execution"], "not_performed")
        self.assertEqual(report["outbound_requests"], 0)
        self.assertEqual(report["uploads_performed"], 0)
        self.assertIs(report["source_modified"], False)
        self.assertEqual(report["drafts_created"], 0)

        caption_overlaps = [
            item
            for item in report["overlaps"]
            if item["region_id"] == "caption" and item["reserved_id"] == "bottom_bar"
        ]
        self.assertEqual(len(caption_overlaps), 1)
        overlap = caption_overlaps[0]
        self.assertEqual(
            overlap["intersection"],
            {"x": 80, "y": 1720, "width": 820, "height": 80},
        )
        self.assertEqual(overlap["overlap_width_px"], 820)
        self.assertEqual(overlap["overlap_height_px"], 80)
        self.assertEqual(overlap["overlap_px"], 80)
        self.assertEqual(overlap["overlap_area_px"], 65600)

    def test_acceptance_clipped_handle_and_overlapping_subtitle_and_clean_control(self) -> None:
        failing = _base_vertical_request(
            handle={
                "label": "@edge_handle",
                "x": 980,
                "y": 240,
                "width": 140,
                "height": 48,
            },
            caption={
                "label": "Lower subtitle",
                "x": 80,
                "y": 1680,
                "width": 820,
                "height": 120,
            },
        )
        report = evaluate(failing)
        self.assertEqual(report["outcome"], "failed")
        self.assertIs(report["needs_review"], True)
        self.assertEqual(report["clips"][0]["region_id"], "handle")
        self.assertEqual(report["clips"][0]["clipped_edges"], ["right"])
        self.assertEqual(report["clips"][0]["clipped_px"], 40)
        self.assertEqual(report["overlap_px"], 80)
        self.assertTrue(any(o["region_id"] == "caption" for o in report["overlaps"]))

        clean = _base_vertical_request()
        clean_report = evaluate(clean)
        self.assertEqual(clean_report["status"], "assessed")
        self.assertEqual(clean_report["outcome"], "passed")
        self.assertIs(clean_report["needs_review"], False)
        self.assertEqual(clean_report["overlaps"], [])
        self.assertEqual(clean_report["clips"], [])
        self.assertEqual(clean_report["overlap_px"], 0)
        self.assertEqual(clean_report["max_overlap_px"], 0)

    def test_example_fixture_matches_acceptance_scenario(self) -> None:
        self.assertTrue(EXAMPLE_PATH.is_file(), "examples/social/media-preview.json must exist")
        fixture = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
        report = evaluate(fixture)
        self.assertEqual(report["outcome"], "failed")
        self.assertIs(report["needs_review"], True)
        self.assertEqual(report["overlap_px"], 80)
        self.assertTrue(any(c["region_id"] == "handle" and "right" in c["clipped_edges"] for c in report["clips"]))
        self.assertTrue(any(o["region_id"] == "caption" and o["reserved_id"] == "bottom_bar" for o in report["overlaps"]))

    def test_unknown_platform_guide_returns_unassessed(self) -> None:
        report = evaluate(_base_vertical_request(guide_id="unknown_feed_v9"))
        self.assertEqual(report["status"], "unassessed")
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["reason"], "unknown_platform_guide")
        self.assertIn("unknown_platform_guide", report["unassessed_reasons"])
        self.assertIs(report["needs_review"], True)
        self.assertEqual(report["overlaps"], [])
        self.assertEqual(report["clips"], [])
        self.assertIsNone(report["guide"])
        self.assertIsNone(report["svg_sha256"])

    def test_absent_caption_bounds_marks_unassessed(self) -> None:
        request = _base_vertical_request()
        del request["caption"]
        report = evaluate(request)
        self.assertEqual(report["captions_status"], "unassessed")
        self.assertEqual(report["status"], "unassessed")
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertIs(report["needs_review"], True)
        self.assertIn("absent_caption_bounds", report["unassessed_reasons"])

        # If an overlap IS demonstrated while captions are absent, outcome is failed.
        clipped = _base_vertical_request(
            handle={"label": "@edge", "x": 1000, "y": 240, "width": 120, "height": 48}
        )
        clipped["caption"] = None
        clipped_report = evaluate(clipped)
        self.assertEqual(clipped_report["captions_status"], "unassessed")
        self.assertEqual(clipped_report["outcome"], "failed")
        self.assertIs(clipped_report["needs_review"], True)

    def test_rotation_normalization_transforms_all_angles(self) -> None:
        # 1920x1080 rotated 90 CW becomes 1080x1920 upright.
        # Source rect (1700, 100, 160, 200):
        # 90 CW: (H - (y + h), x, h, w) = (1080 - 300, 1700, 200, 160) = (780, 1700, 200, 160)
        # In 1080x1920, y=1700..1860 overlaps bottom_bar (y=1720..1920) by 140px!
        # Unrotated x=1700 would have been clipped on the right instead of overlapping bottom_bar.
        rot90 = evaluate(
            {
                "schema": 1,
                "guide_id": "vertical_9x16_v1",
                "source": {"width_px": 1920, "height_px": 1080, "rotation_deg": 90},
                "caption": {
                    "label": "Rotated caption",
                    "x": 1700,
                    "y": 100,
                    "width": 160,
                    "height": 200,
                },
            }
        )
        self.assertIs(rot90["rotation_applied"], True)
        self.assertEqual(rot90["normalized_dimensions"], {"width_px": 1080, "height_px": 1920})
        caption_rect_90 = next(
            r for r in rot90["projections"]["scale_to_cover"]["regions"] if r["id"] == "caption"
        )["projected"]
        self.assertEqual(caption_rect_90, {"x": 780, "y": 1700, "width": 200, "height": 160})
        self.assertEqual(rot90["clips"], [])
        self.assertEqual(rot90["overlap_px"], 140)
        self.assertEqual(rot90["outcome"], "failed")

        # 180 rotation on 1080x1920: (W - (x + w), H - (y + h), w, h)
        # Source rect (80, 100, 400, 100) -> (600, 1720, 400, 100) -> wait: use y=50 -> (600, 1770, 400, 100)
        # overlaps bottom_bar (y=1720..1920) by 100px!
        rot180 = evaluate(
            {
                "schema": 1,
                "guide_id": "vertical_9x16_v1",
                "source": {"width_px": 1080, "height_px": 1920, "rotation_deg": 180},
                "caption": {
                    "label": "Upside down caption",
                    "x": 80,
                    "y": 50,
                    "width": 400,
                    "height": 100,
                },
            }
        )
        caption_rect_180 = next(
            r for r in rot180["projections"]["scale_to_cover"]["regions"] if r["id"] == "caption"
        )["projected"]
        self.assertEqual(caption_rect_180, {"x": 600, "y": 1770, "width": 400, "height": 100})
        self.assertEqual(rot180["overlap_px"], 100)

        # 270 CW on 1920x1080 -> 1080x1920: (y, W - (x + w), h, w)
        # Source rect (50, 200, 120, 300) -> (200, 1920 - 170, 300, 120) = (200, 1750, 300, 120)
        # overlaps bottom_bar (y=1720..1920) by 120px!
        rot270 = evaluate(
            {
                "schema": 1,
                "guide_id": "vertical_9x16_v1",
                "source": {"width_px": 1920, "height_px": 1080, "rotation_deg": 270},
                "caption": {
                    "label": "Rotated 270 caption",
                    "x": 50,
                    "y": 200,
                    "width": 120,
                    "height": 300,
                },
            }
        )
        caption_rect_270 = next(
            r for r in rot270["projections"]["scale_to_cover"]["regions"] if r["id"] == "caption"
        )["projected"]
        self.assertEqual(caption_rect_270, {"x": 200, "y": 1750, "width": 300, "height": 120})
        self.assertEqual(rot270["overlap_px"], 120)

    def test_scale_to_cover_and_scale_to_fit_are_distinct(self) -> None:
        # 1920x1080 landscape projected into 1080x1920 portrait.
        request = {
            "schema": 1,
            "guide_id": "vertical_9x16_v1",
            "source": {"width_px": 1920, "height_px": 1080, "rotation_deg": 0},
            "crop_anchor": {"x": 0.5, "y": 0.5},
            "caption": {
                "label": "Center caption",
                "x": 100,
                "y": 480,
                "width": 400,
                "height": 120,
            },
        }
        report = evaluate(request)
        cover = report["projections"]["scale_to_cover"]
        fit = report["projections"]["scale_to_fit"]

        self.assertNotEqual(cover["scale"], fit["scale"])
        self.assertAlmostEqual(cover["scale"], 1920 / 1080, places=4)
        self.assertAlmostEqual(fit["scale"], 1080 / 1920, places=4)

        cover_caption = next(r for r in cover["regions"] if r["id"] == "caption")["projected"]
        fit_caption = next(r for r in fit["regions"] if r["id"] == "caption")["projected"]
        self.assertNotEqual(cover_caption, fit_caption)
        # In scale_to_cover, x=100 is cropped off the left side!
        self.assertLess(cover_caption["x"], 0)
        self.assertTrue(any(c["region_id"] == "caption" and "left" in c["clipped_edges"] for c in cover["clips"]))
        # In scale_to_fit, the whole landscape frame sits letterboxed inside [0,1080]x[0,1920].
        self.assertGreaterEqual(fit_caption["x"], 0)
        self.assertEqual(fit["clips"], [])

    def test_svg_rendering_escaping_and_atomic_write(self) -> None:
        malicious_label = '<script>alert("xss")</script> & "quote"'
        request = _base_vertical_request(
            caption={
                "label": malicious_label,
                "x": 80,
                "y": 1680,
                "width": 820,
                "height": 120,
            }
        )
        report = evaluate(request)
        svg = render_svg(report)

        self.assertTrue(svg.startswith("<svg "))
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;", svg)
        self.assertNotIn("<script", svg.lower())
        self.assertIsNone(re.search(r'(?i)(?:href|src)\s*=\s*["\']?(?:https?:|javascript:)', svg))
        self.assertIsNone(re.search(r"(?i)url\(\s*['\"]?https?:", svg))
        self.assertEqual(
            hashlib.sha256(svg.encode("utf-8")).hexdigest(),
            report["svg_sha256"],
        )

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "preview.svg"
            written = write_svg_atomic(out, svg)
            self.assertEqual(written, out)
            self.assertEqual(out.read_text(encoding="utf-8"), svg)
            mode = stat.S_IMODE(out.stat().st_mode)
            self.assertEqual(mode, 0o600)

            link = Path(tmp) / "link.svg"
            os.symlink(out, link)
            with self.assertRaises(ValueError):
                write_svg_atomic(link, svg)

            real_dir = Path(tmp) / "real"
            real_dir.mkdir()
            sym_dir = Path(tmp) / "symdir"
            os.symlink(real_dir, sym_dir)
            with self.assertRaises(ValueError):
                write_svg_atomic(sym_dir / "nested.svg", svg)

    def test_project_independence_two_custom_guides(self) -> None:
        guide_a = {
            "schema": 1,
            "guide": {
                "id": "custom_alpha_v1",
                "version": "1.0",
                "width_px": 1200,
                "height_px": 630,
                "reserved_regions": [
                    {"id": "footer", "label": "Footer", "x": 0, "y": 550, "width": 1200, "height": 80}
                ],
            },
            "source": {"width_px": 1200, "height_px": 630, "rotation_deg": 0},
            "caption": {"label": "Alpha caption", "x": 40, "y": 500, "width": 500, "height": 90},
        }
        guide_b = {
            "schema": 1,
            "guide": {
                "id": "custom_beta_v2",
                "version": "2.0",
                "width_px": 800,
                "height_px": 1000,
                "reserved_bottom_px": 150,
            },
            "source": {"width_px": 800, "height_px": 1000, "rotation_deg": 0},
            "caption": {"label": "Beta caption", "x": 50, "y": 810, "width": 700, "height": 80},
            "logo": {"label": "Beta logo", "x": 760, "y": 20, "width": 80, "height": 80},
        }

        rep_a = evaluate(guide_a)
        rep_b = evaluate(guide_b)

        self.assertEqual(rep_a["outcome"], "failed")
        self.assertEqual(rep_a["overlap_px"], 40)
        self.assertEqual(rep_b["outcome"], "failed")
        self.assertEqual(rep_b["overlap_px"], 40)
        self.assertEqual(rep_b["clips"][0]["region_id"], "logo")
        self.assertEqual(rep_b["clips"][0]["clipped_px"], 40)

    def test_strict_validation_rejects_bad_inputs(self) -> None:
        bad_cases = [
            _base_vertical_request(extra_field=True),
            _base_vertical_request(schema=2),
            _base_vertical_request(source={"width_px": 0, "height_px": 1920, "rotation_deg": 0}),
            _base_vertical_request(source={"width_px": -100, "height_px": 1920, "rotation_deg": 0}),
            _base_vertical_request(source={"width_px": 1080, "height_px": 1920, "rotation_deg": 45}),
            _base_vertical_request(crop_anchor={"x": float("nan"), "y": 0.5}),
            _base_vertical_request(crop_anchor={"x": float("inf"), "y": 0.5}),
            _base_vertical_request(crop_anchor={"x": 1.5, "y": 0.5}),
            _base_vertical_request(
                caption={"label": "token=supersecret123", "x": 10, "y": 10, "width": 100, "height": 50}
            ),
            _base_vertical_request(
                caption={"label": "ok", "x": True, "y": 10, "width": 100, "height": 50}
            ),
        ]
        for payload in bad_cases:
            with self.assertRaises(ValueError, msg=f"should reject {payload!r}"):
                evaluate(payload)

        self.assertIn("vertical_9x16_v1", DEFAULT_GUIDES)
        self.assertIn("square_1x1_v1", DEFAULT_GUIDES)

    def test_deterministic_zero_network_zero_subprocess(self) -> None:
        request = _base_vertical_request(
            caption={"label": "Repeat caption", "x": 80, "y": 1680, "width": 820, "height": 120}
        )
        raw_bytes = (json.dumps(request, sort_keys=True, indent=2) + "\n").encode("utf-8")

        outputs: list[tuple[bytes, bytes]] = []
        with (
            mock.patch("socket.socket", side_effect=AssertionError("network access forbidden")),
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")),
        ):
            for _ in range(2):
                with tempfile.TemporaryDirectory() as tmp:
                    input_path = Path(tmp) / "input.json"
                    input_path.write_bytes(raw_bytes)
                    loaded = json.loads(input_path.read_text(encoding="utf-8"))
                    report = evaluate(loaded)
                    svg = render_svg(report)
                    out_svg = write_svg_atomic(Path(tmp) / "out.svg", svg)
                    self.assertEqual(input_path.read_bytes(), raw_bytes)
                    report_bytes = json.dumps(report, sort_keys=True, indent=2).encode("utf-8")
                    outputs.append((report_bytes, out_svg.read_bytes()))

        self.assertEqual(outputs[0], outputs[1])

    def test_cli_media_preview_svg_unknown_guide_skips_svg_and_exits_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            req_path = Path(tmp) / "request.json"
            svg_path = Path(tmp) / "out.svg"
            req_path.write_text(
                json.dumps(_base_vertical_request(guide_id="unknown_feed_v9")),
                encoding="utf-8",
            )
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli_main(["media-preview", str(req_path), "--svg", str(svg_path)])
            self.assertEqual(code, 1)
            report = json.loads(stdout.getvalue())
            self.assertEqual(report["status"], "unassessed")
            self.assertEqual(report["outcome"], "inconclusive")
            self.assertIs(report["needs_review"], True)
            self.assertFalse(svg_path.exists())

    def test_write_svg_atomic_rejects_existing_directory_without_temp_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            existing_dir = parent / "dir.svg"
            existing_dir.mkdir()
            with self.assertRaises(ValueError):
                write_svg_atomic(existing_dir, "<svg/>")
            self.assertEqual(list(parent.iterdir()), [existing_dir])


if __name__ == "__main__":
    unittest.main()
