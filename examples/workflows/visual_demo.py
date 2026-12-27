"""Generate two synthetic checkout recordings under a new private directory."""
import argparse
import json
from pathlib import Path
import struct
import zlib


WIDTH, HEIGHT = 180, 360


def chunk(kind, data):
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data)))


def render(index, broken):
    # The keyboard rises 120 px. In the broken journey the Pay button stays
    # anchored to the bottom of the page and disappears behind the keyboard.
    top = HEIGHT - 20 * index
    button = 314 if broken else top - 46
    rows = [bytearray(bytes.fromhex("10141c") * WIDTH) for _ in range(HEIGHT)]

    def rect(x, y, w, h, color):
        for row in rows[y:y+h]:
            row[3*x:3*(x+w)] = bytes.fromhex(color) * w

    rect(12, 18, 9, 9, "82e1c4")
    rect(28, 18, 61, 9, "e3ecfc")
    rect(12, 46, 156, 58, "222937")
    rect(20, 54, 42, 42, "435770")
    rect(70, 60, 55, 6, "dbecff")
    rect(70, 74, 86, 4, "7e8ea8")
    rect(70, 84, 33, 4, "7e8ea8")
    rect(12, 122, 156, 32, "82e1c4")
    rect(14, 124, 152, 28, "10141c")
    rect(22, 132, 2, 12, "82e1c4")
    rect(12, button, 156, 30, "82e1c4")
    letters = ("110 010 101", "101 101 101", "110 111 010", "100 101 010", "100 101 010")
    for y, line in enumerate(letters):
        for x, bit in enumerate(line):
            if bit == "1":
                rect(79 + 2*x, button + 10 + 2*y, 2, 2, "10141c")
    rect(0, top, WIDTH, HEIGHT - top, "262d3b")
    for row in range(3):
        for col in range(10 - row):
            rect(2 + row*9 + col*18, top + 6 + row*28, 14, 22, "4c5564")
    rect(38, top + 90, 104, 22, "4c5564")
    if broken and index == 2:
        rect(0, 0, WIDTH, 220, "10141c")
    pixels = b"".join(b"\0" + row for row in rows)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))
    control = dict(id="pay", role="text", bounds=[12, button, 156, 30], stable=False,
                   foreground=[79, button + 10], background=[74, button + 10])
    return png, dict(action="enter-postcode", timestamp_ms=index * 20 + (12 if broken and index == 3 else 0),
                     deadline_ms=index * 20, controls=[control], surface=[5, 5],
                     keyboard=[0, top, WIDTH, HEIGHT - top] if index else None)


def generate(root):
    root.mkdir(mode=0o700)
    for label in ("good", "broken"):
        frames = []
        for index in range(7):
            png, frame = render(index, label == "broken")
            frame["png"] = f"{label}-{index}.png"
            (root / frame["png"]).write_bytes(png)
            frames.append(frame)
        request = dict(schema=1, clock="presentation", cadence_ms=20, theme="dark", frames=frames)
        (root / f"{label}.json").write_text(json.dumps(request, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    generate(parser.parse_args().directory)
