import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from scripts.map_evidence import classify_map, changed_ratio, texture_score


def png(width, height, pixels):
    raw = b"".join(b"\x00" + b"".join(bytes(pixel) for pixel in row) for row in pixels)
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


class MapEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.before = [[(20, 20, 20) for _ in range(40)] for _ in range(40)]
        self.after = [[(20, 20, 20) for _ in range(40)] for _ in range(40)]
        for y in range(8, 32):
            for x in range(8, 32):
                self.after[y][x] = ((x * 7) % 255, (y * 11) % 255, ((x + y) * 13) % 255)
        (self.root / "before.png").write_bytes(png(40, 40, self.before))
        (self.root / "after.png").write_bytes(png(40, 40, self.after))

    def tearDown(self):
        self.temp.cleanup()

    def test_blank_or_static_frames_fail_and_missing_evidence_is_inconclusive(self):
        blank = self.root / "blank.png"
        blank.write_bytes(png(40, 40, self.before))
        static = classify_map(
            blank,
            blank,
            {"x": 0, "y": 0, "width": 40, "height": 40},
            native_map={"markers": ["RNMBXMapViewComponentView #home-map-view", "MapboxMaps.MapView"]},
            tile_200s=1,
            network_receipts=[{"kind": "tile", "status": 200, "actual": True, "host": "tiles.example", "path": "/z/x/y"}],
            events=self._events(),
            search_here_before=False,
            search_here_after=True,
            metrics={},
        )
        self.assertEqual(static["verdict"], "fail")
        missing = classify_map(self.root / "before.png", self.root / "after.png", {"x": 0, "y": 0, "width": 40, "height": 40},
                               native_map=False, tile_200s=0, search_here_before=False, search_here_after=True, metrics={})
        self.assertEqual(missing["verdict"], "inconclusive")

    def _events(self):
        return [
            {"event": "assert_absent", "target": {"testId": "search-here"}},
            {"event": "swipe", "target": "home-map-view"},
            {"event": "assert_visible", "target": {"testId": "search-here"}},
            {"event": "tap", "target": {"testId": "search-here"}},
            {"event": "assert_absent", "target": {"testId": "search-here"}},
        ]

    def test_boolean_native_and_integer_tile_counts_are_not_evidence(self):
        result = classify_map(
            self.root / "before.png",
            self.root / "after.png",
            {"x": 0, "y": 0, "width": 40, "height": 40},
            native_map=True,
            tile_200s=2,
            search_here_before=False,
            search_here_after=True,
            metrics={},
        )
        self.assertEqual(result["verdict"], "inconclusive")

    def test_changed_textured_viewport_passes_only_with_native_and_network_evidence(self):
        result = classify_map(self.root / "before.png", self.root / "after.png", {"x": 0, "y": 0, "width": 40, "height": 40},
                              native_map={"markers": ["RNMBXMapViewComponentView #home-map-view", "MapboxMaps.MapView"]}, tile_200s=2,
                              network_receipts=[
                                  {"kind": "style", "status": 200, "actual": True, "host": "tiles.example", "path": "/style.json"},
                                  {"kind": "tile", "status": 200, "actual": True, "host": "tiles.example", "path": "/z/x/y"},
                              ],
                              events=self._events(),
                              search_here_before=False, search_here_after=True, metrics={"swipes": 1})
        self.assertEqual(result["verdict"], "pass")
        self.assertGreaterEqual(result["change"], 0.03)
        self.assertGreaterEqual(result["texture"], 0.01)
        self.assertGreater(changed_ratio(self.root / "before.png", self.root / "after.png"), 0)
        self.assertGreater(texture_score(self.root / "after.png"), 0)

    def test_a_network_row_must_say_that_it_was_observed(self):
        for row, verdict in (({"actual": True}, "pass"), ({}, "inconclusive")):
            result = classify_map(
                self.root / "before.png", self.root / "after.png", {"x": 0, "y": 0, "width": 40, "height": 40},
                native_map={"markers": ["RNMBXMapViewComponentView #home-map-view", "MapboxMaps.MapView"]}, tile_200s=1,
                network_receipts=[{"kind": "tile", "status": 200, "host": "tiles.example", "path": "/z/x/y", **row}],
                events=self._events(), search_here_before=False, search_here_after=True, metrics={"swipes": 1})
            self.assertEqual(result["verdict"], verdict)

    def test_transition_and_png_validation_are_explicit_failures(self):
        result = classify_map(self.root / "before.png", self.root / "after.png", (0, 0, 40, 40),
                              native_map={"markers": ["RNMBXMapViewComponentView #home-map-view", "MapboxMaps.MapView"]}, tile_200s=1,
                              network_receipts=[{"kind": "tile", "status": 200, "actual": True, "host": "tiles.example", "path": "/z/x/y"}],
                              events=self._events(), search_here_before=True, search_here_after=True, metrics={})
        self.assertEqual(result["verdict"], "fail")
        bad = self.root / "bad.png"
        bad.write_bytes(b"not-png")
        result = classify_map(bad, self.root / "after.png", (0, 0, 40, 40),
                              native_map={"markers": ["RNMBXMapViewComponentView #home-map-view", "MapboxMaps.MapView"]}, tile_200s=1,
                              network_receipts=[{"kind": "tile", "status": 200, "actual": True, "host": "tiles.example", "path": "/z/x/y"}],
                              events=self._events(), search_here_before=False, search_here_after=True, metrics={})
        self.assertEqual(result["verdict"], "fail")

    def test_map_requires_ordered_swipe_search_here_and_tap_receipts(self):
        events = self._events()
        events[2], events[3] = events[3], events[2]
        result = classify_map(
            self.root / "before.png",
            self.root / "after.png",
            (0, 0, 40, 40),
            native_map={"markers": ["RNMBXMapViewComponentView #home-map-view", "MapboxMaps.MapView"]},
            tile_200s=2,
            network_receipts=[{"kind": "tile", "status": 200, "actual": True, "host": "tiles.example", "path": "/z/x/y"}],
            events=events,
            search_here_before=False,
            search_here_after=True,
            metrics={},
        )
        self.assertEqual(result["verdict"], "inconclusive")
