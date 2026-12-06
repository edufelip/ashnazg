#!/usr/bin/env python3
"""Synthetic shared-memory smoke/unit tests for viewer.py and ctl.py."""
import json
import mmap
import os
import io
import socket
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from urllib.request import Request, urlopen
from unittest.mock import patch

from PIL import Image

import ctl
import viewer
from urllib.error import HTTPError


def write_synthetic(path: str, seq: int, slot: int, color: bytes):
    with open(path, "r+b") as f:
        m = mmap.mmap(f.fileno(), viewer.FILE_SIZE)
        try:
            start = viewer.HEADER_SIZE + slot * viewer.SLOT_SIZE
            pixel = color * (viewer.WIDTH * viewer.HEIGHT)
            # Write pixels row-wise to preserve stride padding without allocating another full image.
            for y in range(viewer.HEIGHT):
                row = start + y * viewer.STRIDE
                m[row:row + viewer.WIDTH * 4] = pixel[y * viewer.WIDTH * 4:(y + 1) * viewer.WIDTH * 4]
                m[row + viewer.WIDTH * 4:row + viewer.STRIDE] = b"\0" * (viewer.STRIDE - viewer.WIDTH * 4)
            header = viewer.HEADER.pack(viewer.MAGIC, viewer.VERSION, viewer.WIDTH, viewer.HEIGHT,
                                        viewer.STRIDE, viewer.PIXEL_FORMAT_BGRA, slot, seq,
                                        time.time_ns(), bytes(16))
            m[:viewer.HEADER_SIZE] = header
        finally:
            m.close()


def read_mjpeg_part(response):
    line = response.readline()
    while line and not line.startswith(b"--frame"):
        line = response.readline()
    length = None
    while True:
        line = response.readline()
        if line in (b"\r\n", b"\n", b""):
            break
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1])
    if length is None:
        raise AssertionError("MJPEG part missing Content-Length")
    data = response.read(length)
    response.read(2)
    return data


class MockInspector:
    """Loopback SimInspector stand-in: one JSON line per connection."""

    def __init__(self, payload):
        self.payload = payload
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                conn.recv(256)
                conn.sendall(json.dumps(self.payload).encode() + b"\n")

    def close(self):
        self.sock.close()
        self.thread.join(timeout=2)


# An enclosing cell and the button share one label, so a text lookup has to
# prefer the interactive element.
INSPECTOR_ELEMENTS = [
    {"class": "UITableViewCell", "label": "Entrar", "interactive": False,
     "x": 0, "y": 690, "w": 402, "h": 68, "cx": 201, "cy": 724},
    {"class": "UILabel", "label": "Bem-vindo", "text": "Bem-vindo",
     "x": 16, "y": 100, "w": 370, "h": 24, "cx": 201, "cy": 112, "interactive": False},
    {"class": "UIButton", "id": "btn-login", "label": "Entrar", "text": "Entrar",
     "x": 16, "y": 700, "w": 370, "h": 48, "cx": 201, "cy": 724, "interactive": True},
]


class LiveDisplayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="sfb-v2-test-")
        root = Path(self.temp.name)
        self.shm = root / "fb.shm"
        self.pipe = root / "hid.pipe"
        with self.shm.open("wb") as f:
            f.truncate(viewer.FILE_SIZE)
        write_synthetic(str(self.shm), 1, 0, bytes((16, 32, 48, 255)))
        self.server = viewer.make_server("127.0.0.1", 0, str(self.shm), str(self.pipe))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(timeout=2)
        self.temp.cleanup()

    def test_snapshot_png_is_full_resolution(self):
        with urlopen(self.base + "/frame.png", timeout=10) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "image/png")
            image = Image.open(response)
            self.assertEqual(image.size, (1206, 2622))
            image.load()
            self.assertEqual(image.getpixel((0, 0)), (48, 32, 16))

    def test_mjpeg_stream_emits_new_sequence(self):
        response = urlopen(self.base + "/stream.mjpg", timeout=10)
        try:
            first = read_mjpeg_part(response)
            with Image.open(io.BytesIO(first)) as image:
                self.assertEqual(image.size, (1206, 2622))
            write_synthetic(str(self.shm), 2, 1, bytes((80, 60, 40, 255)))
            second = read_mjpeg_part(response)
            self.assertTrue(second.startswith(b"\xff\xd8"))
            self.assertNotEqual(second, first, "stream should publish the changed sequence, not just a heartbeat")
        finally:
            response.close()

    def test_http_touch_writes_exact_jsonl(self):
        body = json.dumps({"phase": "moved", "x": 123.5, "y": 456}).encode()
        req = Request(self.base + "/input/touch", data=body, headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(req) as response:
            self.assertEqual(response.status, 204)
        self.assertEqual(self.pipe.read_text(), '{"phase":"moved","x":123.5,"y":456}\n')

    def make_pipe(self):
        # run-sim.sh creates hid.pipe; ctl.py's direct fallback never does.
        self.pipe.write_text("")

    def test_ctl_sends_tap_coordinates(self):
        self.make_pipe()
        with patch("ctl.time.sleep"):
            ctl.tap(str(self.pipe), 201, 437)
        self.assertEqual(self.pipe.read_text(), '{"phase":"began","x":201,"y":437}\n{"phase":"ended","x":201,"y":437}\n')

    def test_ctl_swipe_has_began_moved_ended_sequence(self):
        self.make_pipe()
        with patch("ctl.time.sleep"):
            ctl.swipe(str(self.pipe), 10, 20, 30, 40, 50)
        rows = [json.loads(line) for line in self.pipe.read_text().splitlines()]
        self.assertEqual(rows[0], {"phase": "began", "x": 10, "y": 20})
        self.assertEqual(rows[-1], {"phase": "ended", "x": 30, "y": 40})
        self.assertTrue(all(row["phase"] == "moved" for row in rows[1:-1]))

    def test_ctl_posts_through_viewer_when_available(self):
        ctl.send_touch(str(self.pipe), "moved", 12, 34, self.base)
        self.assertEqual(self.pipe.read_text(), '{"phase":"moved","x":12,"y":34}\n')

    def test_ctl_screenshot_and_status(self):
        output = Path(self.temp.name) / "ctl.png"
        ctl.screenshot(str(self.shm), str(output))
        with Image.open(output) as image:
            self.assertEqual(image.size, (1206, 2622)); image.load()
        capture = io.StringIO()
        with redirect_stdout(capture): ctl.status(str(self.shm), str(self.pipe))
        self.assertEqual(json.loads(capture.getvalue())["seq"], 1)

    def post_json(self, path, body):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        req = Request(self.base + path, data=data, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(req, timeout=10) as response:
                return response.status
        except HTTPError as exc:
            exc.close()
            return exc.code

    def key_rows(self):
        return [json.loads(line) for line in self.pipe.read_text().splitlines()]

    def test_page_includes_keyboard_controls(self):
        with urlopen(self.base + "/", timeout=10) as response:
            page = response.read().decode()
        self.assertIn("id=\"type\"", page)
        self.assertIn("/input/text", page)
        self.assertIn("/input/key", page)
        self.assertIn("/input/touch", page)

    def test_http_key_writes_exact_jsonl(self):
        self.assertEqual(self.post_json("/input/key", {"usage": 40, "down": True}), 204)
        self.assertEqual(self.post_json("/input/key", {"usage": 40, "down": False}), 204)
        self.assertEqual(self.pipe.read_text(),
                         '{"type":"key","usage":40,"down":true}\n{"type":"key","usage":40,"down":false}\n')

    def test_http_key_rejects_invalid_fields(self):
        for body in ({"usage": 0, "down": True}, {"usage": 256, "down": True}, {"usage": "40", "down": True},
                     {"usage": True, "down": True}, {"usage": 40, "down": 1}, {"usage": 40}, {"down": True}):
            self.assertEqual(self.post_json("/input/key", body), 400, body)
        self.assertEqual(self.post_json("/input/key", b"not json"), 400)
        self.assertFalse(self.pipe.exists())

    def test_http_text_lowercase_and_digits(self):
        self.assertEqual(self.post_json("/input/text", {"text": "a1"}), 204)
        self.assertEqual(self.key_rows(), [
            {"type": "key", "usage": 4, "down": True}, {"type": "key", "usage": 4, "down": False},
            {"type": "key", "usage": 30, "down": True}, {"type": "key", "usage": 30, "down": False}])

    def test_http_text_uppercase_uses_shift(self):
        self.assertEqual(self.post_json("/input/text", {"text": "A!"}), 204)
        self.assertEqual(self.key_rows(), [
            {"type": "key", "usage": 225, "down": True},
            {"type": "key", "usage": 4, "down": True}, {"type": "key", "usage": 4, "down": False},
            {"type": "key", "usage": 225, "down": False},
            {"type": "key", "usage": 225, "down": True},
            {"type": "key", "usage": 30, "down": True}, {"type": "key", "usage": 30, "down": False},
            {"type": "key", "usage": 225, "down": False}])

    def test_http_text_enter_backspace_tab(self):
        self.assertEqual(self.post_json("/input/text", {"text": "\n\b\t"}), 204)
        self.assertEqual([row["usage"] for row in self.key_rows()], [40, 40, 42, 42, 43, 43])

    def test_http_text_rejects_non_string(self):
        for body in ({"text": 5}, {"text": None}, {}, {"txt": "a"}):
            self.assertEqual(self.post_json("/input/text", body), 400, body)
        self.assertEqual(self.post_json("/input/text", b"[]"), 400)

    def test_http_key_returns_503_when_pipe_unavailable(self):
        server = viewer.make_server("127.0.0.1", 0, str(self.shm), self.temp.name)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            req = Request(f"http://127.0.0.1:{server.server_port}/input/key",
                          data=json.dumps({"usage": 4, "down": True}).encode(),
                          headers={"Content-Type": "application/json"}, method="POST")
            with self.assertRaises(HTTPError) as caught:
                urlopen(req, timeout=10)
            self.assertEqual(caught.exception.code, 503)
            caught.exception.close()
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=2)

    def test_ctl_key_tap_and_edges(self):
        self.make_pipe()
        with patch("ctl.time.sleep") as sleeper:
            ctl.key(str(self.pipe), 44)
        sleeper.assert_called_once_with(0.02)
        self.assertEqual(self.key_rows(), [
            {"type": "key", "usage": 44, "down": True}, {"type": "key", "usage": 44, "down": False}])
        self.make_pipe()
        ctl.key(str(self.pipe), 41, down=True)
        ctl.key(str(self.pipe), 41, down=False)
        self.assertEqual([row["down"] for row in self.key_rows()], [True, False])

    def test_ctl_text_uses_shared_table_and_viewer(self):
        self.make_pipe()
        ctl.text(str(self.pipe), "Hi")
        self.assertEqual(self.key_rows()[0], {"type": "key", "usage": 225, "down": True})
        self.assertEqual([row["usage"] for row in self.key_rows()][1:3], [11, 11])
        self.assertEqual([row["usage"] for row in self.key_rows()][4:6], [12, 12])
        self.pipe.unlink()
        ctl.text(str(self.pipe), "ok", self.base)
        self.assertEqual([(row["usage"], row["down"]) for row in self.key_rows()],
                         [(18, True), (18, False), (14, True), (14, False)])

    def test_cli_key_and_text_commands(self):
        argv = ["ctl.py", "--hid-pipe", str(self.pipe), "--url", self.base]
        with patch("sys.argv", argv + ["key", "40"]), patch("ctl.time.sleep"):
            ctl.main()
        self.assertEqual([(row["usage"], row["down"]) for row in self.key_rows()],
                         [(40, True), (40, False)])
        self.pipe.unlink()
        with patch("sys.argv", argv + ["text", "ae"]):
            ctl.main()
        self.assertEqual([row["usage"] for row in self.key_rows()], [4, 4, 8, 8])
        self.pipe.unlink()
        with patch("sys.argv", argv + ["key", "41", "--down"]):
            ctl.main()
        self.assertEqual(self.key_rows(), [{"type": "key", "usage": 41, "down": True}])

    # ---- inspector client ----

    def inspector(self, payload=None):
        server = MockInspector(payload or {"ok": True, "count": len(INSPECTOR_ELEMENTS),
                                           "elements": INSPECTOR_ELEMENTS})
        self.addCleanup(server.close)
        return server

    def test_fetch_tree_parses_one_json_line(self):
        tree = ctl.fetch_tree(self.inspector().port)
        self.assertTrue(tree["ok"])
        self.assertEqual(tree["count"], 3)
        self.assertEqual(tree["elements"][2]["id"], "btn-login")

    def test_fetch_tree_reports_inspector_error(self):
        with self.assertRaises(RuntimeError) as caught:
            ctl.fetch_tree(self.inspector({"error": "main_thread_timeout"}).port)
        self.assertIn("main_thread_timeout", str(caught.exception))

    def test_find_element_by_id_and_text(self):
        elements = INSPECTOR_ELEMENTS
        self.assertEqual(ctl.find_element(elements, element_id="btn-login")["class"], "UIButton")
        self.assertIsNone(ctl.find_element(elements, element_id="ghost"))
        self.assertEqual(ctl.find_element(elements, text="entrar")["id"], "btn-login")
        self.assertEqual(ctl.find_element(elements, text="BEM-VINDO")["class"], "UILabel")
        self.assertIsNone(ctl.find_element(elements, text="nope"))
        self.assertIsNone(ctl.find_element(elements))

    def test_cli_tree_prints_the_element_list(self):
        capture = io.StringIO()
        argv = ["ctl.py", "--inspector-port", str(self.inspector().port), "tree"]
        with patch("sys.argv", argv), redirect_stdout(capture):
            ctl.main()
        tree = json.loads(capture.getvalue())
        self.assertEqual(tree["count"], 3)
        self.assertEqual(tree["elements"][2]["cx"], 201)

    def tap_via_cli(self, command, target, port):
        self.make_pipe()
        argv = ["ctl.py", "--hid-pipe", str(self.pipe), "--url", self.base,
                "--inspector-port", str(port), command, target]
        with patch("sys.argv", argv), patch("ctl.time.sleep"):
            ctl.main()
        return [json.loads(line) for line in self.pipe.read_text().splitlines()]

    def test_cli_tap_id_uses_element_centre(self):
        rows = self.tap_via_cli("tap-id", "btn-login", self.inspector().port)
        self.assertEqual(rows, [{"phase": "began", "x": 201, "y": 724},
                                {"phase": "ended", "x": 201, "y": 724}])

    def test_cli_tap_text_matches_visible_text(self):
        rows = self.tap_via_cli("tap-text", "entrar", self.inspector().port)
        self.assertEqual(rows, [{"phase": "began", "x": 201, "y": 724},
                                {"phase": "ended", "x": 201, "y": 724}])

    def test_cli_missing_element_exits_nonzero(self):
        port = self.inspector().port
        self.make_pipe()
        for command, target in (("tap-id", "ghost"), ("tap-text", "zzz")):
            argv = ["ctl.py", "--hid-pipe", str(self.pipe), "--url", self.base,
                    "--inspector-port", str(port), command, target]
            with patch("sys.argv", argv), self.assertRaises(SystemExit) as exited:
                ctl.main()
            self.assertIn("no element matching", str(exited.exception.code))
        self.assertEqual(self.pipe.read_text(), "")

    # ---- review regressions ----

    def get_status(self, path, base=None):
        try:
            with urlopen((base or self.base) + path, timeout=10) as response:
                return response.status, response.headers.get_content_type(), response.read()
        except HTTPError as exc:
            try:
                return exc.code, exc.headers.get_content_type(), exc.read()
            finally:
                exc.close()

    def test_status_and_frame_return_503_when_shm_missing(self):
        self.shm.unlink()
        code, ctype, body = self.get_status("/status")
        self.assertEqual((code, ctype), (503, "application/json"))
        self.assertIn("error", json.loads(body))
        code, ctype, _ = self.get_status("/frame.png")
        self.assertEqual((code, ctype), (503, "text/plain"))

    def test_status_returns_503_when_shm_invalid(self):
        with self.shm.open("r+b") as f:
            f.write(b"\0" * 8)  # clobber magic
        code, _, _ = self.get_status("/status")
        self.assertEqual(code, 503)
        code, _, _ = self.get_status("/frame.png")
        self.assertEqual(code, 503)

    def test_stream_waits_for_missing_shm(self):
        self.shm.rename(self.shm.with_suffix(".hold"))
        response = urlopen(self.base + "/stream.mjpg", timeout=10)
        try:
            self.assertEqual(response.status, 200)
            threading.Timer(0.5, lambda: self.shm.with_suffix(".hold").rename(self.shm)).start()
            first = read_mjpeg_part(response)
            self.assertTrue(first.startswith(b"\xff\xd8"))
        finally:
            response.close()

    def raw_post(self, path, body, headers):
        req = Request(self.base + path, data=json.dumps(body).encode(), headers=headers, method="POST")
        try:
            with urlopen(req, timeout=10) as response:
                return response.status
        except HTTPError as exc:
            exc.close()
            return exc.code

    def test_post_requires_json_content_type(self):
        for ctype in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x"):
            self.assertEqual(self.raw_post("/input/touch", {"phase": "began", "x": 1, "y": 1},
                                           {"Content-Type": ctype}), 415, ctype)
        self.assertEqual(self.raw_post("/input/text", {"text": "a"}, {"Content-Type": "text/plain"}), 415)
        self.assertFalse(self.pipe.exists())

    def test_post_rejects_foreign_origin_and_host(self):
        body = {"usage": 4, "down": True}
        json_hdr = {"Content-Type": "application/json"}
        self.assertEqual(self.raw_post("/input/key", body, {**json_hdr, "Origin": "https://evil.example"}), 403)
        self.assertEqual(self.raw_post("/input/key", body, {**json_hdr, "Origin": "null"}), 403)
        self.assertEqual(self.raw_post("/input/key", body, {**json_hdr, "Host": "evil.example"}), 403)
        self.assertEqual(self.raw_post("/input/key", body, {**json_hdr, "Host": "rebind.example:%d" % self.server.server_port,
                                                           "Origin": "http://rebind.example:%d" % self.server.server_port}), 403)
        self.assertFalse(self.pipe.exists())
        same_origin = {**json_hdr, "Origin": self.base}
        self.assertEqual(self.raw_post("/input/key", body, same_origin), 204)
        self.assertEqual(self.key_rows(), [{"type": "key", "usage": 4, "down": True}])

    def test_touch_rejects_boolean_coordinates(self):
        for body in ({"phase": "began", "x": True, "y": 10}, {"phase": "began", "x": 10, "y": False}):
            self.assertEqual(self.post_json("/input/touch", body), 400, body)
            with self.assertRaises(ValueError):
                viewer.append_touch(str(self.pipe), body)
        self.assertFalse(self.pipe.exists())

    def test_ctl_does_not_recreate_missing_pipe(self):
        self.assertFalse(self.pipe.exists())
        with patch("ctl.time.sleep"):
            with self.assertRaises(viewer.HidPipeUnavailable) as caught:
                ctl.tap(str(self.pipe), 10, 10)
        self.assertIn("does not exist", str(caught.exception))
        with self.assertRaises(viewer.HidPipeUnavailable):
            ctl.key(str(self.pipe), 4, down=True)
        with self.assertRaises(viewer.HidPipeUnavailable):
            ctl.text(str(self.pipe), "a")
        self.assertFalse(self.pipe.exists())
        self.assertFalse(self.pipe.parent.joinpath("hid.pipe").exists())
        argv = ["ctl.py", "--hid-pipe", str(self.pipe), "--url", "http://127.0.0.1:9", "key", "4", "--down"]
        with patch("sys.argv", argv), self.assertRaises(SystemExit) as exited:
            ctl.main()
        self.assertIn("does not exist", str(exited.exception.code))
        self.assertFalse(self.pipe.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
