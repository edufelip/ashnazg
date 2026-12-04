#!/usr/bin/env python3
"""No-sudo live SimFramebuffer viewer and touch-command HTTP endpoint."""
from __future__ import annotations

import argparse
import json
import mmap
import os
import signal
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

from PIL import Image

MAGIC = 0x324556494C424653  # little-endian bytes: SFBLIVE2
VERSION = 2
WIDTH = 1206
HEIGHT = 2622
STRIDE = 4864
PIXEL_FORMAT_BGRA = 0x42475241
HEADER_SIZE = 64
SLOT_SIZE = HEIGHT * STRIDE
FILE_SIZE = HEADER_SIZE + 2 * SLOT_SIZE
HEADER = struct.Struct("<QIIIIIIQQ16s")
DEFAULT_SHM = os.environ.get("SFB_LIVE_SHM", "run/fb.shm")
DEFAULT_PIPE = os.environ.get("SFB_HID_PIPE", "run/hid.pipe")

HID_SHIFT = 225  # USB HID Usage Page 0x07, LeftShift
HID_ESCAPE = 41
HID_BACKSPACE = 42
HID_TAB = 43
HID_RETURN = 40
HID_SPACE = 44


class Frame(NamedTuple):
    pixels: bytes
    seq: int
    timestamp_ns: int
    width: int = WIDTH
    height: int = HEIGHT
    stride: int = STRIDE


class FrameBuffer:
    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        self.fd = os.open(self.path, os.O_RDONLY)
        self.size = os.fstat(self.fd).st_size
        if self.size < FILE_SIZE:
            os.close(self.fd)
            raise ValueError(f"shared memory too small: {self.size} < {FILE_SIZE}")
        self.map = mmap.mmap(self.fd, FILE_SIZE, access=mmap.ACCESS_READ)
        self._validate_header()

    def _header(self):
        fields = HEADER.unpack_from(self.map, 0)
        magic, version, width, height, stride, pixel_format, active, seq, timestamp, _ = fields
        return magic, version, width, height, stride, pixel_format, active, seq, timestamp

    def _validate_header(self):
        magic, version, width, height, stride, pixel_format, _, _, _ = self._header()
        expected = (MAGIC, VERSION, WIDTH, HEIGHT, STRIDE, PIXEL_FORMAT_BGRA)
        if (magic, version, width, height, stride, pixel_format) != expected:
            raise ValueError("invalid SimFramebuffer header: " + repr((magic, version, width, height, stride, pixel_format)))

    def snapshot(self, attempts: int = 8) -> Frame:
        for _ in range(attempts):
            before = self._header()
            active, seq, timestamp = before[6], before[7], before[8]
            if active not in (0, 1):
                raise ValueError(f"invalid active_slot {active}")
            start = HEADER_SIZE + active * SLOT_SIZE
            pixels = self.map[start:start + SLOT_SIZE]
            after = self._header()
            if seq == after[7] and active == after[6]:
                return Frame(pixels, seq, timestamp)
        raise RuntimeError("frame kept changing while reading shared memory")

    def metadata(self):
        h = self._header()
        return {"seq": h[7], "active_slot": h[6], "timestamp_ns": h[8]}

    def close(self):
        self.map.close()
        os.close(self.fd)


def frame_image(frame: Frame) -> Image.Image:
    return Image.frombytes("RGB", (frame.width, frame.height), frame.pixels, "raw", "BGRX", frame.stride)


def png_bytes(frame: Frame) -> bytes:
    import io
    out = io.BytesIO()
    frame_image(frame).save(out, format="PNG")
    return out.getvalue()


def jpeg_bytes(frame: Frame, quality: int = 82) -> bytes:
    import io
    out = io.BytesIO()
    frame_image(frame).save(out, format="JPEG", quality=quality, optimize=False)
    return out.getvalue()


def _build_ascii_keys() -> dict[str, tuple[int, bool]]:
    """Printable ASCII (plus \\n, \\t, \\b) -> (HID usage, needs_left_shift)."""
    keys: dict[str, tuple[int, bool]] = {}
    for i, (lower, upper) in enumerate(zip("abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ")):
        keys[lower] = (4 + i, False)
        keys[upper] = (4 + i, True)
    for i, (plain, shifted) in enumerate(zip("1234567890", "!@#$%^&*()")):
        keys[plain] = (30 + i, False)
        keys[shifted] = (30 + i, True)
    for plain, shifted, usage in (("-", "_", 45), ("=", "+", 46), ("[", "{", 47), ("]", "}", 48),
                                  ("\\", "|", 49), (";", ":", 51), ("'", '"', 52), ("`", "~", 53),
                                  (",", "<", 54), (".", ">", 55), ("/", "?", 56)):
        keys[plain] = (usage, False)
        keys[shifted] = (usage, True)
    keys.update({"\n": (HID_RETURN, False), "\r": (HID_RETURN, False), "\t": (HID_TAB, False),
                 "\b": (HID_BACKSPACE, False), " ": (HID_SPACE, False)})
    return keys


ASCII_KEYS = _build_ascii_keys()


LOOPBACK_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})


def _host_name(host_header: str) -> str:
    """Hostname part of a Host header (strips port and IPv6 brackets), lowercased."""
    value = host_header.strip().lower()
    if value.startswith("["):
        return value[1:value.find("]")] if "]" in value else value[1:]
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


class HidPipeUnavailable(OSError):
    """The HID pipe cannot be written; the viewer maps this to HTTP 503."""


def _append_jsonl(path: str | os.PathLike[str], records: list[dict], create: bool = True) -> None:
    """Append records as one write. With create=False a missing pipe is an error, never recreated."""
    target = Path(path)
    if not str(path):
        raise HidPipeUnavailable("hid pipe path is empty")
    lines = "".join(json.dumps(record, separators=(",", ":")) + "\n" for record in records)
    try:
        if create:
            target.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_APPEND | (os.O_CREAT if create else 0)
        fd = os.open(target, flags, 0o666)
        try:
            os.write(fd, lines.encode("utf-8"))
        finally:
            os.close(fd)
    except FileNotFoundError as exc:
        if not create:
            raise HidPipeUnavailable(f"hid pipe {target} does not exist (no simulator session running?); "
                                     "not recreating it") from exc
        raise HidPipeUnavailable(f"hid pipe unavailable: {target}: {exc}") from exc
    except OSError as exc:
        raise HidPipeUnavailable(f"hid pipe unavailable: {target}: {exc}") from exc


def append_touch(path: str | os.PathLike[str], command: dict, create: bool = True) -> None:
    if not isinstance(command, dict):
        raise ValueError("touch command must be a JSON object")
    phase = command.get("phase")
    x, y = command.get("x"), command.get("y")
    if phase not in ("began", "moved", "ended"):
        raise ValueError("phase must be began, moved or ended")
    if (isinstance(x, bool) or isinstance(y, bool)
            or not isinstance(x, (int, float)) or not isinstance(y, (int, float))):
        raise ValueError("x and y must be numeric logical-point coordinates")
    if not (0 <= x <= 402 and 0 <= y <= 874):
        raise ValueError("touch point outside 402x874 logical display")
    _append_jsonl(path, [{"phase": phase, "x": x, "y": y}], create=create)


def key_record(usage: int, down: bool) -> dict:
    if isinstance(usage, bool) or not isinstance(usage, int) or not 1 <= usage <= 255:
        raise ValueError("usage must be an integer in 1..255")
    if not isinstance(down, bool):
        raise ValueError("down must be a boolean")
    return {"type": "key", "usage": usage, "down": down}


def text_records(text: str) -> list[dict]:
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    records: list[dict] = []
    for char in text:
        entry = ASCII_KEYS.get(char)
        if entry is None:
            raise ValueError(f"unsupported character {char!r} (printable ASCII only)")
        usage, shifted = entry
        if shifted:
            records.append(key_record(HID_SHIFT, True))
        records.append(key_record(usage, True))
        records.append(key_record(usage, False))
        if shifted:
            records.append(key_record(HID_SHIFT, False))
    return records


def append_key(path: str | os.PathLike[str], usage: int, down: bool, create: bool = True) -> None:
    _append_jsonl(path, [key_record(usage, down)], create=create)


def append_text(path: str | os.PathLike[str], text: str, create: bool = True) -> int:
    records = text_records(text)
    _append_jsonl(path, records, create=create)
    return len(records)


def html_page() -> bytes:
    page = r'''<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>iPhone 17 Pro · Live Display</title><style>
:root{color-scheme:dark;font:14px system-ui,sans-serif;background:#101114;color:#e8e9ed}*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center}.shell{display:flex;align-items:center;gap:24px;padding:20px}
.phone{height:min(90vh,874px);aspect-ratio:402/874;max-width:90vw;border:1px solid #34363c;border-radius:34px;overflow:hidden;background:#000;box-shadow:0 20px 70px #000a;touch-action:none}
img{display:block;width:100%;height:100%;object-fit:contain;user-select:none;-webkit-user-drag:none}.meta{min-width:190px;color:#aeb0b9}.meta strong{display:block;color:#f4f4f6;font-size:16px;margin-bottom:7px}.value{font-variant-numeric:tabular-nums}
.event{margin-top:10px;font-size:12px;color:#8b8e97;overflow-wrap:anywhere;max-width:200px}
#type{margin-top:12px;width:100%;padding:8px 10px;border:1px solid #34363c;border-radius:8px;background:#181a1f;color:#e8e9ed;font:inherit}
#type:focus{outline:1px solid #4b8bf5;border-color:#4b8bf5}.hint{margin-top:6px;font-size:11px;color:#6f727b}
@media(max-width:600px){.shell{flex-direction:column;gap:12px}.phone{height:78vh}.meta{display:flex;flex-wrap:wrap;gap:12px;min-width:0}.event{max-width:none}}
</style></head><body><main class="shell"><div class="phone" id="screen"><img id="feed" src="/stream.mjpg" alt="Live iPhone display"></div><aside class="meta"><strong>iPhone 17 Pro</strong><div>Frame <span class="value" id="seq">—</span></div><div><span class="value" id="fps">0.0</span> fps</div><div>Age <span class="value" id="age">—</span></div><div class="event">Last: <span class="value" id="last" aria-live="polite">none</span></div><input id="type" placeholder="quick type, Enter sends" autocomplete="off" spellcheck="false"><div class="hint">Click the screen, then type. Esc sends Escape.</div></aside></main>
<script>
const box=document.querySelector('#screen'),img=document.querySelector('#feed'),typeBox=document.querySelector('#type'),lastBox=document.querySelector('#last');
let down=false,last=0,frames=0,stamp=performance.now();
img.addEventListener('load',()=>{const n=performance.now();frames++;if(n-stamp>1000){document.querySelector('#fps').textContent=(frames*1000/(n-stamp)).toFixed(1);frames=0;stamp=n;}});
function point(e){const r=box.getBoundingClientRect();return{x:Math.max(0,Math.min(402,(e.clientX-r.left)*402/r.width)),y:Math.max(0,Math.min(874,(e.clientY-r.top)*874/r.height))}}
function mark(t){lastBox.textContent=t}
let inputQueue=Promise.resolve();
function post(path,body){const payload=JSON.stringify(body);inputQueue=inputQueue.then(()=>fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:payload})).catch(()=>{});return inputQueue}
img.addEventListener('error',()=>{setTimeout(()=>{img.src='/stream.mjpg?t='+Date.now()},1000)});
function send(phase,e){const p=point(e);post('/input/touch',{phase,...p});mark(`touch ${phase} ${p.x.toFixed(0)},${p.y.toFixed(0)}`)}
function sendText(text){post('/input/text',{text});mark('text '+JSON.stringify(text))}
function sendKey(usage,down){post('/input/key',{usage,down});mark(`key ${usage} ${down?'down':'up'}`)}
box.addEventListener('pointerdown',e=>{down=true;box.setPointerCapture(e.pointerId);send('began',e)});box.addEventListener('pointermove',e=>{if(down)send('moved',e)});box.addEventListener('pointerup',e=>{if(down){send('ended',e);down=false}});box.addEventListener('pointercancel',e=>{if(down){send('ended',e);down=false}});
window.addEventListener('keydown',e=>{
  if(e.target===typeBox||e.ctrlKey||e.metaKey||e.altKey)return;
  if(e.key==='Enter'||e.key==='Tab'||e.key==='Backspace'){e.preventDefault();sendText(e.key==='Enter'?'\n':e.key==='Tab'?'\t':'\b');return}
  if(e.key==='Escape'){e.preventDefault();sendKey(41,true);sendKey(41,false);return}
  if(e.key.length===1&&e.key.charCodeAt(0)>=32&&e.key.charCodeAt(0)<128){e.preventDefault();sendText(e.key)}
});
typeBox.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();if(typeBox.value){sendText(typeBox.value+'\n');typeBox.value=''}}});
async function status(){try{const s=await(await fetch('/status')).json();document.querySelector('#seq').textContent=s.seq;document.querySelector('#age').textContent=s.age_ms==null?'waiting':`${s.age_ms} ms`;}catch{}}setInterval(status,500);status();
</script></body></html>'''
    return page.encode("utf-8")


def make_server(host: str, port: int, shm_path: str, hid_pipe: str) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        server_version = "SFBViewer/2"

        def log_message(self, fmt, *args):
            print("viewer:", fmt % args, flush=True)

        @property
        def framebuffer(self):
            return FrameBuffer(shm_path)

        def _unavailable(self, exc, content_type="application/json"):
            if content_type == "application/json":
                body = json.dumps({"error": f"framebuffer unavailable: {exc}"}).encode()
            else:
                body = f"framebuffer unavailable: {exc}\n".encode()
            self.send_response(503); self.send_header("Content-Type", content_type)
            self.send_header("Retry-After", "1")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/":
                body = html_page()
                self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
            elif path == "/frame.png":
                try:
                    fb = self.framebuffer
                except (FileNotFoundError, ValueError) as exc:
                    self._unavailable(exc, "text/plain; charset=utf-8"); return
                try: body = png_bytes(fb.snapshot())
                except (ValueError, RuntimeError) as exc:
                    self._unavailable(exc, "text/plain; charset=utf-8"); return
                finally: fb.close()
                self.send_response(200); self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
            elif path == "/status":
                try:
                    fb = self.framebuffer
                except (FileNotFoundError, ValueError) as exc:
                    self._unavailable(exc); return
                try:
                    m = fb.metadata(); age = max(0, (time.time_ns() - m["timestamp_ns"]) // 1_000_000) if m["timestamp_ns"] else None
                    body = json.dumps({"seq": m["seq"], "timestamp_ns": m["timestamp_ns"], "age_ms": age}).encode()
                finally: fb.close()
                self.send_response(200); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
            elif path == "/stream.mjpg":
                self.send_response(200); self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store"); self.end_headers()
                fb = None
                last_seq = None; last_emit = time.monotonic(); cached_jpeg = None
                try:
                    while True:
                        now = time.monotonic()
                        if fb is None:
                            # fb.shm may not exist yet (viewer starts before boot) or may be
                            # mid-recreation: keep the response open and retry until it is valid.
                            try:
                                fb = self.framebuffer
                            except (FileNotFoundError, ValueError):
                                time.sleep(0.25); continue
                        try:
                            seq = fb.metadata()["seq"]
                            changed = seq != last_seq
                            if changed:
                                frame = fb.snapshot()
                                cached_jpeg = jpeg_bytes(frame)
                                last_seq = frame.seq
                        except (ValueError, RuntimeError):
                            fb.close(); fb = None
                            time.sleep(0.25); continue
                        if cached_jpeg is not None and (changed or now - last_emit >= 1.0):
                            self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(cached_jpeg)).encode() + b"\r\n\r\n" + cached_jpeg + b"\r\n")
                            self.wfile.flush(); last_emit = now
                        time.sleep(1 / 30)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    if fb is not None: fb.close()
            else:
                self.send_error(404)

        def _read_json(self):
            n = int(self.headers.get("Content-Length", "0"))
            if n <= 0 or n > 4096: raise ValueError("invalid request body length")
            return json.loads(self.rfile.read(n))

        def _reply(self, status, body=None):
            self.send_response(status)
            if body is None:
                self.end_headers(); return
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        def _reject_post(self):
            """CSRF guard: JSON-only bodies, and same-origin loopback when bound to loopback."""
            ctype = self.headers.get("Content-Type", "")
            if not ctype.lower().startswith("application/json"):
                return 415, "Content-Type must be application/json"
            if loopback:
                host_header = self.headers.get("Host", "")
                if _host_name(host_header) not in LOOPBACK_NAMES:
                    return 403, "non-loopback Host header rejected"
                origin = self.headers.get("Origin")
                if origin is not None and origin != "null":
                    parsed = urlsplit(origin)
                    if parsed.scheme not in ("http", "https") or parsed.hostname not in LOOPBACK_NAMES \
                            or parsed.netloc.lower() != host_header.lower():
                        return 403, "cross-origin request rejected"
                elif origin == "null":
                    return 403, "cross-origin request rejected"
            return None

        def do_POST(self):
            if self.path.split("?", 1)[0].startswith("/input/"):
                rejected = self._reject_post()
                if rejected is not None:
                    self._reply(rejected[0], json.dumps({"error": rejected[1]}).encode()); return
            try:
                if self.path == "/input/touch":
                    append_touch(hid_pipe, self._read_json())
                elif self.path == "/input/key":
                    command = self._read_json()
                    if not isinstance(command, dict): raise ValueError("key command must be a JSON object")
                    append_key(hid_pipe, command.get("usage"), command.get("down"))
                elif self.path == "/input/text":
                    command = self._read_json()
                    if not isinstance(command, dict): raise ValueError("text command must be a JSON object")
                    append_text(hid_pipe, command.get("text"))
                else:
                    self.send_error(404); return
            except HidPipeUnavailable as exc:
                self._reply(503, json.dumps({"error": str(exc)}).encode()); return
            except (ValueError, json.JSONDecodeError, TypeError) as exc:
                self._reply(400, json.dumps({"error": str(exc)}).encode()); return
            self.send_response(204); self.end_headers()

    loopback = host.strip("[]").lower() in LOOPBACK_NAMES
    return ThreadingHTTPServer((host, port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shm", default=DEFAULT_SHM)
    parser.add_argument("--hid-pipe", default=DEFAULT_PIPE)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = make_server(args.host, args.port, args.shm, args.hid_pipe)
    print(f"SimFramebuffer viewer: http://{args.host}:{args.port}/ (shm={args.shm}, hid={args.hid_pipe})", flush=True)
    def request_shutdown(_signum, _frame):
        # shutdown() must run outside serve_forever's thread.
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)
    try: server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt: pass
    finally: server.server_close()


if __name__ == "__main__":
    main()
