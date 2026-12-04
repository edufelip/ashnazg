#!/usr/bin/env python3
"""Flow-driven automated UI test runner for the p2 Linux iOS simulator.

Boots (or attaches to) a simulator session via p2/run-sim.sh, drives it through
p2/live-display/ctl.py, and writes PNG screenshots, results.json, junit.xml and
report.html. Standard library plus PIL.Image only.

    runner.py --flow flows/meer-guest-smoke.json --out /tmp/run1 \
              --boot /path/Meer-nomap.app --label ui1 --port 8770 --stream-process Meer
    runner.py --flow flows/meer-guest-smoke.json --out /tmp/run2 --attach \
              --mdns-log /mnt/nvme-work/.../session-ui1/mdns-shim.log \
              --stream-log /tmp/run2/meer-stream.log
    runner.py --flow flows/meer-guest-smoke.json --out /tmp/run3 --warm \
              --warm-app /path/Meer-nomap.app --warm-reset --stream-process Meer
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

RESEARCH = Path(os.environ.get("IOS_SIM_RESEARCH", Path(__file__).resolve().parents[2]))
RUN_SIM = RESEARCH / "p2" / "run-sim.sh"
CTL = RESEARCH / "p2" / "live-display" / "ctl.py"
SIM_CTL = RESEARCH / "p2" / "sim-ctl.sh"
SESSION_ENV = RESEARCH / "p2" / "run" / "session.env"
SIM_ENV = RESEARCH / "a8" / "tools" / "sim-env-sv5.py"
LAUNCHER = RESEARCH / "a3" / "local-darling" / "bin" / "darling"
SIMSPAWN = RESEARCH / "a5" / "launchd-sim" / "probe" / "simspawn.macos.x86_64"
HOST_RT = RESEARCH / "iOS-26.5-universal.simruntime" / "Contents" / "Resources" / "RuntimeRoot"
DEFAULT_SESSION_ROOT = Path(os.environ.get("M_OUT", "/mnt/nvme-work/ios-sim-linux-tmp/p2"))
DEFAULT_W = Path(os.environ.get("W", "/mnt/nvme-work/ios-sim-linux-tmp/screen/session-root"))
DEFAULT_SHM = RESEARCH / "p2" / "run" / "fb.shm"
DEFAULT_PIPE = RESEARCH / "p2" / "run" / "hid.pipe"
DEFAULT_INSPECTOR_PORT = 8790

# Same inspector client the ctl.py CLI uses, so tree/tap-id cannot drift apart.
CTL_DIR = CTL.parent
if str(CTL_DIR) not in sys.path:
    sys.path.insert(0, str(CTL_DIR))
from ctl import fetch_tree, find_element  # noqa: E402

# USB HID usage page 0x07 names accepted by the `key` step.
KEY_USAGES = {
    "enter": 40, "return": 40, "tab": 43, "space": 44, "escape": 41, "esc": 41,
    "backspace": 42, "delete": 42, "arrowup": 82, "arrowdown": 81,
    "arrowleft": 80, "arrowright": 79,
}
HTTP_200 = re.compile(r"response_status=200|\bstatus 200\b")
METAL_NIL = re.compile(r"CAMetalLayer.*nil")
SHOT_NAME = re.compile(r"^[\w.-]+$")
# XML 1.0 forbids these code points even when escaped.
XML_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class StepError(Exception):
    """A flow step failed. `extra` carries whatever was measured before failing."""

    def __init__(self, message, **extra):
        super().__init__(message)
        self.extra = extra


def nonwhite_pct(path, threshold: int = 245) -> float:
    """Percentage of pixels darker than `threshold` (0 = pure white)."""
    try:
        with Image.open(path) as image:
            histogram = image.convert("L").histogram()
    except OSError as exc:
        raise StepError(f"cannot read screenshot {path}: {exc}")
    total = sum(histogram)
    if not total:
        return 0.0
    return 100.0 * (total - sum(histogram[threshold:])) / total


def md5_file(path) -> str:
    return hashlib.md5(Path(path).read_bytes(), usedforsecurity=False).hexdigest()


def load_flow(path):
    """Load a JSON flow, or YAML when PyYAML happens to be installed."""
    text = Path(path).read_text()
    if str(path).lower().endswith((".yaml", ".yml")):
        try:
            import yaml
        except ImportError:  # pragma: no cover - only on hosts without PyYAML
            raise SystemExit(f"{path}: YAML flows need PyYAML installed")
        return yaml.safe_load(text)
    return json.loads(text)


def read_session_env(path=None) -> dict:
    """Parse a p2/run/session.env (bash printf %q quoting) into a dict."""
    values = {}
    for line in Path(path or SESSION_ENV).read_text(errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            words = shlex.split(line)
        except ValueError:
            continue
        if len(words) == 1 and "=" in words[0]:
            key, value = words[0].split("=", 1)
            values[key] = value
    return values


def guest_env(device: str) -> list[str]:
    """Guest bootstrap environment pairs for a device, via a8/tools/sim-env-sv5.py."""
    done = subprocess.run([sys.executable, "-I", str(SIM_ENV), device],
                          capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise StepError(f"sim-env-sv5.py failed: {done.stderr.strip()[-400:]}")
    return [line for line in done.stdout.splitlines() if "=" in line]


def start_log_stream(device, prefix, service, session_root, stream_log, process,
                     timeout: float = 90.0):
    """Spawn `log stream` in the guest via simspawn; returns (process, file handle)."""
    envargs = [arg for pair in guest_env(device) for arg in ("--env", pair)]
    cmd = [str(LAUNCHER), "exec", str(Path(session_root) / "build" / "asuser501"),
           f"/Volumes/SystemRoot{SIMSPAWN}", service, *envargs, "--",
           f"/Volumes/SystemRoot{HOST_RT}/usr/bin/log", "stream", "--style", "compact",
           "--level", "default", "--predicate", f'process == "{process}"']
    env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "DPREFIX": prefix,
           "DARLING_ROOTLESS": "1", "TMPDIR": str(Path(session_root) / "tmp"),
           "DSERVER_LOG_LEVEL": "error", "DSERVER_LOG_CATEGORIES": "process"}
    stream_log = Path(stream_log)
    stream_log.parent.mkdir(parents=True, exist_ok=True)
    handle = open(stream_log, "wb")
    proc = subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=handle, stderr=subprocess.STDOUT, env=env,
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
    # The simspawn banner appears before any log line; not proof of content, just of life.
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if stream_log.exists() and stream_log.stat().st_size:
            return proc, handle
        if proc.poll() is not None:
            handle.close()
            raise StepError(f"log stream exited {proc.returncode} (see {stream_log})")
        time.sleep(0.25)
    proc.terminate()
    handle.close()
    raise StepError(f"log stream produced no output within {timeout:g}s "
                    f"(empty {stream_log})")


class CtlDriver:
    """Thin subprocess wrapper around p2/live-display/ctl.py."""

    def __init__(self, port: int = 8765, shm=None, pipe=None, ctl=None, timeout: float = 120.0,
                 inspector_port: int = DEFAULT_INSPECTOR_PORT):
        self.ctl = Path(ctl or CTL)
        self.shm = str(shm or DEFAULT_SHM)
        self.pipe = str(pipe or DEFAULT_PIPE)
        self.url = f"http://127.0.0.1:{port}"
        self.timeout = timeout
        self.inspector_port = inspector_port

    def _ctl(self, *args):
        cmd = [sys.executable, str(self.ctl), "--shm", self.shm, "--hid-pipe", self.pipe,
               "--url", self.url, *[str(a) for a in args]]
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout)
        if done.returncode != 0:
            detail = (done.stderr or done.stdout).strip()
            raise StepError(f"ctl.py {' '.join(str(a) for a in args)} exited {done.returncode}: "
                            f"{detail[-400:]}")
        return done.stdout

    def screenshot(self, path):
        self._ctl("screenshot", str(path))

    def status(self) -> dict:
        out = self._ctl("status")
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            raise StepError(f"ctl.py status printed non-JSON: {out[:200]!r}")

    def tap(self, x, y):
        self._ctl("tap", x, y)

    def tree(self) -> list:
        payload = fetch_tree(self.inspector_port)
        elements = payload.get("elements")
        if not isinstance(elements, list):
            raise StepError(f"inspector returned no element list: {payload!r}")
        return elements

    def swipe(self, x1, y1, x2, y2, duration_ms):
        self._ctl("swipe", x1, y1, x2, y2, duration_ms)

    def text(self, string):
        self._ctl("text", string)

    def key(self, name):
        usage = KEY_USAGES.get(str(name).lower())
        if usage is None:
            if str(name).isdigit():
                usage = int(name)
            else:
                raise StepError(f"unknown key {name!r}; known: {', '.join(sorted(KEY_USAGES))}")
        self._ctl("key", usage)


class SimSession:
    """One p2/run-sim.sh session, always torn down with SIGINT."""

    def __init__(self, app, label="uitest", port=8765, out_root=None, session_root=None,
                 stream_log=None, sim_log=None, session_dir=None, boot_timeout=300.0,
                 sim_script=None, **popen):
        self.app = Path(app)
        self.label = label
        self.port = port
        self.out_root = Path(out_root or DEFAULT_SESSION_ROOT)
        self.session_root = Path(session_root or DEFAULT_W)
        self.session_dir = Path(session_dir or (self.out_root / f"session-{label}"))
        self.stream_log = Path(stream_log) if stream_log else self.session_dir / "meer-stream.log"
        self.sim_log = Path(sim_log) if sim_log else self.session_dir / "runner-sim.log"
        self.boot_timeout = boot_timeout
        self.sim_script = Path(sim_script or RUN_SIM)
        self.popen_kw = popen
        self.proc = None
        self.stream = None
        self.boot_s = None
        self._log = None

    def start(self) -> float:
        self.sim_log.parent.mkdir(parents=True, exist_ok=True)
        self._log = open(self.sim_log, "wb")
        cmd = [str(self.sim_script), "--app", str(self.app), "--label", self.label,
               "--port", str(self.port)]
        started = time.monotonic()
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=self._log, stderr=subprocess.STDOUT,
            # Own process group so teardown signals reach every child run-sim.sh spawns.
            start_new_session=True,
            # run-sim.sh traps SIGINT; reset it so os.kill(pid, SIGINT) is not ignored.
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
            **self.popen_kw)
        while True:
            log = self.sim_log.read_text(errors="replace") if self.sim_log.exists() else ""
            if "iOS simulator is up" in log:
                self.boot_s = time.monotonic() - started
                return self.boot_s
            if self.proc.poll() is not None:
                raise StepError(f"run-sim.sh exited {self.proc.returncode} before the simulator "
                                f"came up; tail of {self.sim_log}:\n{log[-1200:]}")
            if time.monotonic() - started > self.boot_timeout:
                raise StepError(f"simulator not up after {self.boot_timeout:.0f}s "
                                f"(log: {self.sim_log})")
            time.sleep(0.5)

    def boot_info(self) -> dict:
        info = {}
        boot_txt = self.session_dir / "boot.txt"
        if not boot_txt.exists():
            return info
        for line in boot_txt.read_text(errors="replace").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                info[key.strip()] = value.strip()
        return info

    def guest_env(self) -> list[str]:
        return guest_env(self.boot_info().get("device", ""))

    def start_stream(self, process: str, timeout: float = 90.0) -> Path:
        """Spawn `log stream` in the guest via simspawn; assert_stream reads its output."""
        info = self.boot_info()
        prefix, service = info.get("prefix"), info.get("service")
        if not prefix or not service:
            raise StepError(f"{self.session_dir / 'boot.txt'} lacks prefix/service")
        self.stream, self._stream_fh = start_log_stream(
            info.get("device", ""), prefix, service, self.session_root, self.stream_log,
            process, timeout)
        return self.stream_log

    def stop(self):
        """SIGINT the session and wait for its clean exit. Returns (exit_code, teardown_s)."""
        started = time.monotonic()
        if self.stream and self.stream.poll() is None:
            self.stream.terminate()
            try:
                self.stream.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.stream.kill()
                self.stream.wait()
        if self.stream and getattr(self, "_stream_fh", None):
            self._stream_fh.close()
        code = None
        if self.proc and self.proc.poll() is None:
            self._signal_group(signal.SIGINT)
            try:
                self.proc.wait(timeout=120)
            except subprocess.TimeoutExpired:
                self._signal_group(signal.SIGTERM)
                try:
                    self.proc.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    self._signal_group(signal.SIGKILL)
                    self.proc.wait(timeout=20)
        if self.proc:
            code = self.proc.returncode
        if self._log:
            self._log.close()
        return code, time.monotonic() - started

    def _signal_group(self, sig):
        """Signal run-sim.sh's whole process group (it is a session leader)."""
        try:
            os.killpg(self.proc.pid, sig)
        except ProcessLookupError:
            pass
        except PermissionError:
            self.proc.send_signal(sig)


class WarmSession:
    """An already booted p2/run-sim.sh session, described by p2/run/session.env.

    Never boots and never tears the simulator down: stop() only stops the log stream.
    """

    def __init__(self, session_env=None, stream_log=None, session_root=None,
                 sim_ctl=None):
        self.env_path = Path(session_env or SESSION_ENV)
        if not self.env_path.exists():
            raise StepError(f"no warm session: {self.env_path} is missing "
                            f"(start p2/run-sim.sh first)")
        self.info = read_session_env(self.env_path)
        for key in ("PREFIX", "SVC", "DEVICE", "PORT", "OUT"):
            if not self.info.get(key):
                raise StepError(f"{self.env_path} lacks {key} (stale descriptor?)")
        root = session_root or self.info.get("SESSION_ROOT") or os.environ.get("W") or DEFAULT_W
        self.session_root = Path(root)
        self.session_dir = Path(self.info["OUT"])
        self.stream_log = Path(stream_log) if stream_log else self.session_dir / "meer-stream.log"
        self.sim_ctl = Path(sim_ctl or SIM_CTL)
        self.stream = None
        self._stream_fh = None

    def setup_app(self, app, reset: bool = False) -> float:
        """Install (or --warm-reset) an app into the warm session; returns elapsed seconds."""
        command = ["reset" if reset else "install", str(Path(app).resolve())]
        started = time.monotonic()
        done = subprocess.run([str(self.sim_ctl), *command], capture_output=True, text=True)
        elapsed = time.monotonic() - started
        if done.returncode != 0:
            detail = (done.stderr or done.stdout).strip()
            raise StepError(f"sim-ctl.sh {' '.join(command)} exited {done.returncode}: "
                            f"{detail[-400:]}")
        return elapsed

    def start_stream(self, process: str, timeout: float = 90.0) -> Path:
        self.stream, self._stream_fh = start_log_stream(
            self.info["DEVICE"], self.info["PREFIX"], self.info["SVC"], self.session_root,
            self.stream_log, process, timeout)
        return self.stream_log

    def stop(self):
        """Stop only the log stream; the warm simulator keeps running. Returns (None, s)."""
        started = time.monotonic()
        if self.stream and self.stream.poll() is None:
            self.stream.terminate()
            try:
                self.stream.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.stream.kill()
                self.stream.wait()
        if self._stream_fh:
            self._stream_fh.close()
        return None, time.monotonic() - started


class Runner:
    """Executes flow steps against a driver and collects per-step results."""

    def __init__(self, flow, out_dir, driver, mdns_log=None, stream_log=None,
                 clock=None, sleep=None):
        self.flow = flow
        self.out = Path(out_dir)
        self.driver = driver
        self.mdns_log = Path(mdns_log) if mdns_log else None
        self.stream_log = Path(stream_log) if stream_log else None
        self.clock = clock or time.monotonic
        self.sleep = sleep or time.sleep
        self.steps = []
        self.shots = []
        self.images = []

    def run(self) -> list[dict]:
        self.out.mkdir(parents=True, exist_ok=True)
        for index, step in enumerate(self.flow.get("steps") or [], 1):
            self.steps.append(self._run_step(index, step))
        return self.steps

    def _run_step(self, index: int, step: dict) -> dict:
        action = step.get("action")
        name = step.get("name") or f"{index:02d}-{action}"
        started = self.clock()
        extra, error, status = {}, None, "pass"
        try:
            handler = getattr(self, f"_step_{action}", None)
            if handler is None:
                raise StepError(f"unknown action {action!r}")
            extra = handler(step) or {}
        except StepError as exc:
            status, error, extra = "fail", str(exc), exc.extra
        except Exception as exc:  # timeouts, bad step fields, missing files, ...
            status, error, extra = "fail", f"{type(exc).__name__}: {exc}", {}
        record = {"index": index, "name": name, "action": action, "status": status,
                  "duration_s": round(self.clock() - started, 3),
                  "seq": extra.get("seq"), "md5": extra.get("md5"), "error": error}
        record.update({k: v for k, v in extra.items() if k not in record})
        return record

    # ---- steps ---------------------------------------------------------
    def _step_wait_nonwhite(self, step):
        min_pct = float(step.get("min_pct", 3.0))
        timeout = float(step.get("timeout_s", 30))
        poll = self.out / ".poll.png"
        started = self.clock()
        try:
            while True:
                self.driver.screenshot(poll)
                pct = nonwhite_pct(poll)
                if pct >= min_pct:
                    return {"nonwhite_pct": round(pct, 2),
                            "waited_s": round(self.clock() - started, 2)}
                if self.clock() - started >= timeout:
                    raise StepError(f"only {pct:.2f}% non-white after {timeout:g}s "
                                    f"(need {min_pct:g}%)", nonwhite_pct=round(pct, 2))
                self.sleep(0.5)
        finally:
            poll.unlink(missing_ok=True)

    def _step_tap(self, step):
        self.driver.tap(float(step["x"]), float(step["y"]))
        return {}

    def _wait_element(self, *, timeout_s, **criteria):
        """Poll the inspector tree until the element shows up or time runs out."""
        timeout = float(timeout_s)
        if criteria.get("element_id") is None and criteria.get("text") is None:
            raise StepError("element lookup needs an id or text")
        started = self.clock()
        while True:
            element = find_element(self.driver.tree(), **criteria)
            if element is not None:
                return element
            if self.clock() - started >= timeout:
                label = criteria.get("element_id") or criteria.get("text")
                raise StepError(f"{label!r} not visible after {timeout:g}s")
            self.sleep(0.5)

    def _element_extra(self, element):
        return {"id": element.get("id"), "label": element.get("label"),
                "cx": element["cx"], "cy": element["cy"]}

    def _step_tap_id(self, step):
        element = self._wait_element(element_id=step["id"],
                                     timeout_s=step.get("timeout_s", 10))
        self.driver.tap(element["cx"], element["cy"])
        return self._element_extra(element)

    def _step_tap_text(self, step):
        element = self._wait_element(text=step["text"], timeout_s=step.get("timeout_s", 10))
        self.driver.tap(element["cx"], element["cy"])
        return self._element_extra(element)

    def _step_assert_visible(self, step):
        element = self._wait_element(element_id=step.get("id"), text=step.get("text"),
                                     timeout_s=step.get("timeout_s", 10))
        return self._element_extra(element)

    def _step_swipe(self, step):
        self.driver.swipe(float(step["x1"]), float(step["y1"]), float(step["x2"]),
                          float(step["y2"]), int(step.get("duration_ms", 300)))
        return {}

    def _step_text(self, step):
        self.driver.text(step["text"])
        return {}

    def _step_key(self, step):
        self.driver.key(step["key"])
        return {}

    def _step_sleep(self, step):
        seconds = float(step.get("seconds", 1))
        self.sleep(seconds)
        return {"seconds": seconds}

    def _mdns_text(self) -> str:
        if not self.mdns_log or not self.mdns_log.exists():
            raise StepError(f"mDNS log not found: {self.mdns_log}")
        return self.mdns_log.read_text(errors="replace")

    def _step_wait_dns(self, step):
        host = step["host"]
        timeout = float(step.get("timeout_s", 25))
        pattern = re.compile(r"addrinfo_request '" + re.escape(host) + r"'")
        started = self.clock()
        while True:
            if pattern.search(self._mdns_text()):
                return {"host": host, "waited_s": round(self.clock() - started, 2)}
            if self.clock() - started >= timeout:
                raise StepError(f"{host!r} never resolved within {timeout:g}s "
                                f"({self.mdns_log})")
            self.sleep(0.5)

    def _step_assert_dns(self, step):
        text = self._mdns_text()
        hosts = list(step.get("hosts") or [])
        missing = [h for h in hosts if not re.search(r"addrinfo_request '" + re.escape(h) + r"'", text)]
        if missing:
            raise StepError(f"hosts never resolved: {', '.join(missing)}",
                            hosts_ok=len(hosts) - len(missing), missing=missing)
        return {"hosts_ok": len(hosts)}

    def _step_assert_stream(self, step):
        if not self.stream_log or not self.stream_log.exists():
            raise StepError(f"log stream not found: {self.stream_log}")
        lines = self.stream_log.read_text(errors="replace").splitlines()
        http_200 = sum(1 for line in lines if HTTP_200.search(line))
        timeout_1001 = sum(1 for line in lines if "Code=-1001" in line)
        metal_nil = sum(1 for line in lines if METAL_NIL.search(line))
        counts = {"http_200": http_200, "timeout_1001": timeout_1001, "metal_nil": metal_nil}
        problems = []
        if http_200 < int(step.get("min_http_200", 0)):
            problems.append(f"http_200={http_200} < {step['min_http_200']}")
        if timeout_1001 > int(step.get("max_timeout_1001", 0)):
            problems.append(f"timeout_1001={timeout_1001} > {step['max_timeout_1001']}")
        if metal_nil > int(step.get("max_metal_nil", 0)):
            problems.append(f"metal_nil={metal_nil} > {step['max_metal_nil']}")
        if problems:
            raise StepError("; ".join(problems), **counts)
        return counts

    def _step_screenshot(self, step):
        name = step.get("name") or f"shot-{len(self.shots) + 1:02d}"
        if not SHOT_NAME.match(str(name)):
            raise StepError(f"invalid screenshot name {name!r}: use letters, digits, '_', '.', '-'")
        path = self.out / f"{name}.png"
        self.driver.screenshot(path)
        if not path.exists():
            raise StepError(f"ctl.py screenshot wrote no file: {path}")
        status = self.driver.status()
        seq, md5 = status.get("seq"), md5_file(path)
        extra = {"seq": seq, "md5": md5, "status_age_ms": status.get("age_ms"), "png": path.name}
        self.images.append({"name": name, "png": path.name})
        previous = self.shots[-1] if self.shots else None
        if step.get("assert_changed") and previous:
            if seq is None or previous["seq"] is None or seq <= previous["seq"]:
                raise StepError(f"frame seq did not advance ({previous['seq']} -> {seq})", **extra)
            if md5 == previous["md5"]:
                raise StepError(f"screenshot identical to {previous['png']} (md5 {md5})", **extra)
        self.shots.append({"name": name, "png": path.name, "seq": seq, "md5": md5})
        return extra


# ---- artifacts ---------------------------------------------------------
def write_artifacts(out, summary, images):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(summary, indent=2) + "\n")
    _write_junit(out / "junit.xml", summary)
    _write_report(out / "report.html", summary, images)


def _xml_text(text) -> str:
    return XML_ILLEGAL.sub("", str(text))


def _write_junit(path, summary):
    steps = summary.get("steps") or []
    session_error = summary.get("error")
    if not session_error and not steps:
        session_error = "flow produced no steps"
    suite = ET.Element("testsuite", {
        "name": _xml_text(summary["flow"]),
        "tests": str(len(steps) + (1 if session_error else 0)),
        "failures": str(sum(1 for s in steps if s["status"] != "pass")),
        "errors": "1" if session_error else "0",
        "skipped": "0",
        "time": f"{summary.get('total_s') or 0:.3f}",
        "timestamp": summary.get("started_at", ""),
    })
    if session_error:
        case = ET.SubElement(suite, "testcase", {
            "classname": _xml_text(summary["flow"]), "name": "session", "time": "0.000"})
        message = _xml_text(session_error)
        error = ET.SubElement(case, "error", {
            "message": (message.splitlines() or ["error"])[0][:500]})
        error.text = message
    for step in steps:
        case = ET.SubElement(suite, "testcase", {
            "classname": _xml_text(summary["flow"]), "name": _xml_text(step["name"]),
            "time": f"{step['duration_s']:.3f}"})
        if step["status"] != "pass":
            message = _xml_text(step["error"] or "failed")
            failure = ET.SubElement(case, "failure", {
                "message": (message.splitlines() or ["failed"])[0][:500]})
            failure.text = message
    ET.indent(suite, space="  ")
    ET.ElementTree(suite).write(path, encoding="utf-8", xml_declaration=True)


def _write_report(path, summary, images):
    esc = html.escape
    ok = summary["pass"]
    badge = "PASS" if ok else "FAIL"
    rows = "\n".join(
        f"<tr class='{esc(s['status'])}'><td>{s['index']}</td><td><code>{esc(s['name'])}</code></td>"
        f"<td>{esc(str(s['action']))}</td><td>{esc(s['status'].upper())}</td>"
        f"<td>{s['duration_s']:.2f}s</td><td>{esc(str(s.get('seq') or '—'))}</td>"
        f"<td>{esc(str(s.get('md5') or '—'))}</td>"
        f"<td>{esc((s['error'] or '').replace(chr(10), ' '))}</td></tr>"
        for s in summary.get("steps") or [])
    figures = "\n".join(
        f"<figure><img src='{esc(urllib.parse.quote(image['png']))}' alt='{esc(image['name'])}'>"
        f"<figcaption>{esc(image['name'])}</figcaption></figure>"
        for image in images)
    meta = " &middot; ".join(
        f"{esc(k)}: <b>{esc(str(v))}</b>" for k, v in (
            ("mode", summary.get("mode")), ("boot", f"{summary.get('boot_s') or 0:.1f}s"),
            ("teardown", f"{summary.get('teardown_s') or 0:.1f}s"),
            ("sim exit", summary.get("exit_code")),
            ("total", f"{summary.get('total_s') or 0:.1f}s"),
            ("started", summary.get("started_at"))))
    alerts = "".join(
        f"<div class='alert'><b>{esc(label)}:</b> <pre>{esc(str(summary[key]))}</pre></div>"
        for key, label in (("error", "Session error"), ("stream_error", "Log stream error"))
        if summary.get(key))
    path.write_text(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(summary['flow'])} — {badge}</title>
<style>
 body{{font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
   margin:0;padding:32px;background:#0f1115;color:#e6e9ef}}
 h1{{font-size:24px;margin:0 0 4px}} h2{{font-size:17px;margin:36px 0 12px}}
 .meta{{color:#8b93a7;font-size:13px}}
 .alert{{margin:14px 0 0;padding:10px 14px;border-radius:8px;background:#3a1414;
   border:1px solid #7f1d1d;color:#fecaca;font-size:13px}}
 .alert pre{{margin:6px 0 0;white-space:pre-wrap;font:12px ui-monospace,Menlo,monospace}} .badge{{display:inline-block;padding:4px 14px;
   border-radius:999px;font-weight:700;letter-spacing:.06em;font-size:13px;margin-bottom:14px}}
 .pass-badge{{background:#12351f;color:#4ade80;border:1px solid #1f6b3a}}
 .fail-badge{{background:#3a1414;color:#f87171;border:1px solid #7f1d1d}}
 table{{border-collapse:collapse;width:100%;background:#161a21;border-radius:10px;overflow:hidden}}
 th,td{{text-align:left;padding:9px 12px;border-bottom:1px solid #232936;font-size:13px;
   vertical-align:top}} th{{background:#1c222c;color:#9aa4b8;font-weight:600}}
 tr.pass td:nth-child(4){{color:#4ade80}} tr.fail td:nth-child(4){{color:#f87171}}
 tr.fail{{background:#1e1417}} code{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}}
 .gallery{{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:18px}}
 figure{{margin:0;background:#161a21;border:1px solid #232936;border-radius:10px;padding:10px}}
 figure img{{width:100%;border-radius:6px;display:block;background:#000}}
 figcaption{{color:#9aa4b8;font-size:12px;margin-top:8px;text-align:center}}
</style></head><body>
<span class="badge {'pass-badge' if ok else 'fail-badge'}">{badge}</span>
<h1>{esc(summary['flow'])}</h1>
<div class="meta">{meta}</div>
{alerts}
<h2>Steps</h2>
<table><thead><tr><th>#</th><th>Step</th><th>Action</th><th>Status</th><th>Duration</th>
<th>Seq</th><th>MD5</th><th>Error</th></tr></thead>
<tbody>{rows}</tbody></table>
<h2>Screenshots</h2>
<div class="gallery">{figures or '<p class="meta">No screenshots in this flow.</p>'}</div>
</body></html>
""")


# ---- CLI ---------------------------------------------------------------
def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--flow", required=True, help="flow JSON (or YAML) file")
    p.add_argument("--out", required=True, help="output directory")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--boot", metavar="APP", help="App bundle to boot a session with")
    mode.add_argument("--attach", action="store_true", help="use an already running session")
    mode.add_argument("--warm", action="store_true",
                      help="reuse the running session in p2/run/session.env (no boot, no teardown)")
    p.add_argument("--warm-app", metavar="APP",
                   help="with --warm: install this app before the flow")
    p.add_argument("--warm-reset", action="store_true",
                   help="with --warm-app: wipe the app's data container first")
    p.add_argument("--label", default="uitest", help="run-sim.sh session label")
    p.add_argument("--port", type=int, default=8765, help="viewer port (--warm: from session.env)")
    p.add_argument("--inspector-port", type=int, default=None,
                   help="SimInspector TCP port (default: 8790; --warm: session.env INSPECTOR_PORT)")
    p.add_argument("--stream-process", help="guest process to stream logs from")
    p.add_argument("--mdns-log", help="mdns-shim.log to assert DNS against")
    p.add_argument("--stream-log", help="log stream output (boot: <out>/meer-stream.log)")
    p.add_argument("--session-dir", help="run-sim session dir (default: $M_OUT/session-<label>)")
    p.add_argument("--session-root", help="W root holding build/asuser501")
    p.add_argument("--boot-timeout", type=float, default=300.0, help="seconds to wait for boot")
    p.add_argument("--shm", help="framebuffer shm path")
    p.add_argument("--hid-pipe", help="HID command pipe path")
    args = p.parse_args(argv)
    if not (args.boot or args.attach or args.warm):
        p.error("pass exactly one of --boot APP, --attach or --warm")
    if (args.warm_app or args.warm_reset) and not args.warm:
        p.error("--warm-app and --warm-reset need --warm")
    if args.warm_reset and not args.warm_app:
        p.error("--warm-reset needs --warm-app APP")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    load_error = None
    try:
        flow = load_flow(args.flow)
        if not isinstance(flow, dict):
            raise ValueError(f"flow root must be an object, got {type(flow).__name__}")
    except (Exception, SystemExit) as exc:
        flow, load_error = {}, f"{type(exc).__name__}: {exc}"
    summary = {
        "flow": flow.get("name") or Path(args.flow).stem,
        "flow_file": str(Path(args.flow).resolve()),
        "mode": "warm" if args.warm else ("attach" if args.attach else "boot"),
        "pass": False, "boot_s": None, "teardown_s": None, "exit_code": None,
        "total_s": None, "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "steps": [],
    }
    if load_error:
        summary["error"] = load_error
    started = time.monotonic()
    session = None
    runner = None
    mdns_log = args.mdns_log
    stream_log = args.stream_log or str(out / "meer-stream.log")
    port, shm, pipe = args.port, args.shm, args.hid_pipe
    inspector_port = args.inspector_port or DEFAULT_INSPECTOR_PORT
    try:
        if load_error:
            raise StepError(load_error)
        if args.boot:
            session = SimSession(
                args.boot, label=args.label, port=args.port,
                session_root=args.session_root, session_dir=args.session_dir,
                stream_log=stream_log, sim_log=out / "sim.log",
                boot_timeout=args.boot_timeout)
            summary["boot_s"] = round(session.start(), 2)
            if args.stream_process:
                try:
                    session.start_stream(args.stream_process)
                except Exception as exc:
                    # Not fatal: the flow still runs, assert_stream then reports the gap.
                    print(f"warning: log stream not started: {exc}", file=sys.stderr)
                    summary["stream_error"] = (str(exc) if isinstance(exc, StepError)
                                               else f"{type(exc).__name__}: {exc}")
            if not mdns_log:
                mdns_log = str(session.session_dir / "mdns-shim.log")
        elif args.warm:
            session = WarmSession(session_root=args.session_root, stream_log=stream_log)
            info = session.info
            port = int(info["PORT"])
            shm = shm or info.get("FB_SHM")
            pipe = pipe or info.get("HID_PIPE")
            if args.inspector_port is None and info.get("INSPECTOR_PORT"):
                inspector_port = int(info["INSPECTOR_PORT"])
            if args.stream_process:
                try:
                    session.start_stream(args.stream_process)
                except Exception as exc:
                    print(f"warning: log stream not started: {exc}", file=sys.stderr)
                    summary["stream_error"] = (str(exc) if isinstance(exc, StepError)
                                               else f"{type(exc).__name__}: {exc}")
            if not mdns_log:
                mdns_log = info.get("MDNS_LOG")
            if args.warm_app:
                summary["app_setup"] = ("reset " if args.warm_reset else "install ") + str(args.warm_app)
                summary["app_setup_s"] = round(session.setup_app(args.warm_app, args.warm_reset), 2)
        runner = Runner(flow, out, CtlDriver(port=port, shm=shm, pipe=pipe,
                                             inspector_port=inspector_port),
                        mdns_log=mdns_log, stream_log=stream_log)
        summary["steps"] = runner.run()
    except StepError as exc:
        summary["error"] = str(exc)
    except Exception as exc:  # never leave a run without results.json/junit.xml/report.html
        summary["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if session:
            try:
                summary["exit_code"], teardown_s = session.stop()
                summary["teardown_s"] = round(teardown_s, 2)
            except Exception as exc:
                summary["teardown_error"] = f"{type(exc).__name__}: {exc}"
    if runner and not summary["steps"]:
        summary["steps"] = runner.steps  # partial progress if run() itself raised
    summary["total_s"] = round(time.monotonic() - started, 2)
    summary["pass"] = not summary.get("error") and bool(summary["steps"]) and all(s["status"] == "pass" for s in summary["steps"])
    write_artifacts(out, summary, runner.images if runner else [])
    if summary.get("error"):
        print(f"error: {summary['error']}", file=sys.stderr)
    if summary.get("app_setup_s") is not None:
        print(f"app setup {summary['app_setup_s']:.2f}s ({summary.get('app_setup')})")
    if summary["boot_s"] is not None:
        print(f"boot {summary['boot_s']:.1f}s  teardown {summary['teardown_s'] or 0:.1f}s  "
              f"sim exit {summary['exit_code']}")
    for step in summary["steps"]:
        print(f"[{step['status'].upper():4}] {step['name']} ({step['duration_s']:.2f}s)"
              + (f" — {step['error']}" if step.get("error") else ""))
    print(f"{'PASS' if summary['pass'] else 'FAIL'} {summary['flow']} — {out/'report.html'}")
    return 0 if summary["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
