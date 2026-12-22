import struct
import unittest
import zlib

from scripts.android_branch_probe import counter_png, increment_flow
from scripts.experience.flight_recorder import _png_dimensions


def chunk(name, data):
    return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))


HEADER = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
PIXELS = chunk(b"IDAT", zlib.compress(bytes(5))) + chunk(b"IEND", b"")


class BranchProbeTests(unittest.TestCase):
    def test_only_expectation_changes(self):
        good, bad = increment_flow(1), increment_flow(2)
        self.assertEqual(bad["steps"][-1].pop("equals"), "Count: 2")
        self.assertEqual(good["steps"][-1].pop("equals"), "Count: 1")
        self.assertEqual(good, bad)

    def test_android_encoder_chunks_removed_without_changing_pixel_bytes(self):
        android = HEADER + chunk(b"sBIT", bytes([8] * 4)) + PIXELS
        self.assertEqual(counter_png(android), HEADER + PIXELS)
        self.assertEqual(_png_dimensions(counter_png(android)), (1, 1))

    def test_reject_corrupt_input_and_unknown_metadata(self):
        with self.assertRaises(RuntimeError):
            counter_png(HEADER + chunk(b"sBIT", bytes([8] * 4))[:-1] + PIXELS)
        with self.assertRaises(ValueError):
            _png_dimensions(counter_png(HEADER + chunk(b"tEXt", b"name\x00private") + PIXELS))
