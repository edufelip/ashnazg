"""The frame decoder must agree with a plain, byte-by-byte reading of the PNG spec."""

import random
import struct
import tracemalloc
import unittest
import zlib

from scripts.experience.divergence import _pixel_diff

CHANNELS = {0: 1, 2: 3, 4: 2, 6: 4}


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(width, height, color, scanlines, *, depth=8, interlace=0):
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, color, 0, 0, interlace))
            + chunk(b"IDAT", zlib.compress(scanlines)) + chunk(b"IEND", b""))


def reference_pixels(width, height, color, raw):
    """Decode one byte at a time, exactly as the PNG specification words it."""
    channels = CHANNELS[color]
    size = width * channels
    previous, pixels = bytearray(size), []
    for start in range(0, height * (size + 1), size + 1):
        kind, row = raw[start], bytearray(raw[start + 1:start + 1 + size])
        for i in range(size):
            left = row[i - channels] if i >= channels else 0
            up = previous[i]
            corner = previous[i - channels] if i >= channels else 0
            estimate = left + up - corner
            paeth = min((left, up, corner), key=lambda value: abs(estimate - value))
            row[i] = (row[i] + (0, left, up, (left + up) // 2, paeth)[kind]) & 255
        for i in range(0, size, channels):
            pixel = tuple(row[i:i + channels])
            gray, alpha = pixel[:1] * 3, pixel[-1:] if channels in (2, 4) else (255,)
            pixels.append((pixel[:3] if channels > 2 else gray) + alpha)
        previous = row
    return pixels


def scanlines(rng, width, height, color, kinds=(0, 1, 2, 3, 4)):
    size = width * CHANNELS[color]
    # Few distinct values make predictor ties and equal pixels common.
    alphabets = (range(256), (0, 1, 127, 128, 255), (0,))
    return b"".join(bytes([rng.choice(kinds)]) + bytes(rng.choices(rng.choice(alphabets), k=size))
                    for _ in range(height))


class FramePixelTests(unittest.TestCase):
    def check(self, width, height, base, branch):
        pixels = [reference_pixels(width, height, *side) for side in (base, branch)]
        different = sum(a != b for a, b in zip(*pixels))
        self.assertEqual(
            _pixel_diff(*(png(width, height, *side) for side in (base, branch))),
            {"status": "changed" if different else "same", "dimensions": [width, height],
             "different_pixels": different, "ratio": different / (width * height)})

    def test_every_filter_and_color_type_matches_the_reference(self):
        rng = random.Random(10)
        for color in CHANNELS:
            for kind in range(5):
                with self.subTest(color=color, filter=kind):
                    for _ in range(4):
                        width, height = rng.randint(1, 17), rng.randint(1, 6)
                        raw = scanlines(rng, width, height, color, (kind,))
                        # Unfiltered RGBA of the same picture: any decoding error is a difference.
                        rgba = b"".join(
                            b"\0" + bytes(value for pixel in row for value in pixel)
                            for pixels in [reference_pixels(width, height, color, raw)]
                            for row in (pixels[i:i + width] for i in range(0, len(pixels), width)))
                        self.check(width, height, (color, raw), (6, rgba))

    def test_random_frame_pairs_match_the_reference(self):
        rng = random.Random(11)
        for case in range(150):
            with self.subTest(case=case):
                width, height = rng.randint(1, 24), rng.randint(1, 8)
                sides = [(color, scanlines(rng, width, height, color))
                         for color in rng.choices(list(CHANNELS), k=2)]
                self.check(width, height, *sides)

    def test_different_dimensions_are_reported_without_a_ratio(self):
        a, b = png(1, 2, 0, bytes(4)), png(2, 1, 0, bytes(3))
        self.assertEqual(_pixel_diff(a, b), {
            "status": "changed", "dimensions": {"base": [1, 2], "branch": [2, 1]},
            "different_pixels": None, "ratio": None})

    def test_bad_frames_keep_their_errors_on_either_side(self):
        good = png(2, 2, 0, bytes(6))
        flipped = bytearray(good)
        flipped[-1] ^= 1
        header = good[:33]
        for message, bad in {
            "frame is not a PNG": b"GIF89a",
            "malformed PNG chunk": good[:50],
            "PNG checksum is invalid": bytes(flipped),
            "malformed PNG header": good[:8] + chunk(b"IHDR", b""),
            "PNG has no header": good[:8] + chunk(b"IEND", b""),
            "unsupported PNG format": png(4097, 1, 0, bytes(4098)),
            "unsupported PNG format ": png(2, 2, 0, bytes(6), interlace=1),
            "unsupported PNG format  ": png(2, 2, 0, bytes(6), depth=16),
            "PNG pixel data exceeds memory limit": png(4096, 4096, 6, b""),
            "PNG pixel data is malformed": png(2, 2, 0, bytes(5)),
            "PNG pixel data is malformed ": png(2, 2, 0, bytes(1 << 20)),  # inflates past the declared size
            "PNG pixel data is malformed  ": header + chunk(b"IDAT", zlib.compress(bytes(6))[:-1]),
            "unsupported PNG filter": png(2, 2, 0, b"\0\0\0\5\0\0"),
        }.items():
            for pair in ((bad, good), (good, bad)):
                with self.subTest(message=message, bad_first=pair[0] is bad):
                    with self.assertRaises(ValueError) as caught:
                        _pixel_diff(*pair)
                    self.assertEqual(str(caught.exception), message.strip())
        with self.assertRaises(zlib.error):
            _pixel_diff(good, header + chunk(b"IDAT", b"not deflate"))

    def test_decoded_frames_are_not_held_in_memory(self):
        side = 256
        frames = [png(side, side, 0, (b"\0" + bytes([value]) * side) * side) for value in (1, 2)]
        tracemalloc.start()
        try:
            self.assertEqual(_pixel_diff(*frames)["different_pixels"], side * side)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        # Two decoded RGBA frames alone would need eight bytes per pixel.
        self.assertLess(peak, 6 * side * side)


if __name__ == "__main__":
    unittest.main()
