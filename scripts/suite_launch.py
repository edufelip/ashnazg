"""Process-bound launch of a pinned fixture under a real Android worker lease."""
import os
import re
import select
import sys
import time

from .ci_emulator import focused_application_window
from .suite_android import AndroidWorker, COUNTER, PACKAGE, check_steps
from .suite_io import decode, encode, persist, read, sha
from .suite_plan import MAX_MANIFEST


def ready_step(case):
    step = check_steps(case).steps[0]
    if (step.op not in {"assert_visible", "assert_text", "text", "tap"}
            or set(step.target or {}) != {"testId"}
            or not re.fullmatch(re.escape(PACKAGE) + r":id/[a-z][a-z0-9_]*", step.target["testId"])):
        raise ValueError("a held launch must start at a fixture test ID")
    return step


def publish(observation):
    sys.stdout.buffer.write(encode(observation))
    sys.stdout.buffer.flush()


def read_command(fd, cancelled, deadline):
    """One bounded, request/reply JSON line. Never wait indefinitely for a newline."""
    data = bytearray()
    while not cancelled.is_set() and (remaining := deadline - time.monotonic()) > 0:
        if not select.select([fd], [], [], min(.2, remaining))[0]:
            continue
        part = os.read(fd, 1025 - len(data))
        if not part:
            raise RuntimeError("control stream closed")
        data.extend(part)
        if len(data) > 1024:
            raise ValueError("oversized control message")
        if b"\n" in data:
            if data.count(b"\n") != 1 or data[-1] != 10:
                raise ValueError("expected a single reply")
            return decode(bytes(data))
    raise RuntimeError("launch canceled or expired")


class LaunchWorker(AndroidWorker):
    """Keep the authority and the only action channel inside the launch process."""

    def __init__(self, *args, hold):
        super().__init__(*args)
        self.hold = hold

    def bind_assignment(self, root, index, record):
        self.root, self.index, self.assignment = root, index, record.copy()
        self.launch_hashes = {}

    def _record(self, name, observation):
        data = encode(observation)
        persist(self.root / f"{self.index}.{name}.json", data)
        self.launch_hashes[name] = sha(data)

    def _fence(self):
        self._check()
        if any(self.lease[key] != self.assignment[key]
               for key in ("session_id", "generation", "owner_id", "backend", "mode")):
            raise RuntimeError("launch lease changed")
        if self._boot_id() != self.boot_id:
            raise RuntimeError("launch guest changed")
        self._check()

    def _command(self, *args):
        self._fence()
        text = self.device.adb_cmd("shell", *args, timeout=10).stdout.strip()
        self._fence()
        return text

    def _installed(self):
        for key, package in (("agent", "dev.ashnazg.agent"), ("fixture", PACKAGE)):
            path = self._command("pm", "path", package)
            if not re.fullmatch(r"package:/data/app/(?:[a-zA-Z0-9~_+=.-]+/){1,4}base\.apk", path):
                raise RuntimeError("unexpected installed package")
            path = path.removeprefix("package:")
            if (".." in path.split("/") or "." in path.split("/")
                    or self._command("sha256sum", path).split() != [self.inputs[key], path]):
                raise RuntimeError("installed APK identity mismatch")

    def _install(self):
        self._check("bind-fixture " + self.inputs["fixture"])
        super()._install()
        self._installed()

    def _observe(self, selector, sequence):
        self.stage = "ready_selector"
        if (read(self.root / f"{self.index}.assigned") != encode(self.assignment)
                or sha(read(self.root / "manifest.json", MAX_MANIFEST)) != self.assignment["manifest_sha256"]):
            raise RuntimeError("launch identity changed")
        self._check("check-fixture " + self.inputs["fixture"])
        self._installed()
        snapshot = self._snapshot()
        self._confirm_counter(snapshot, 0)
        # The default snapshot protocol omits invisible nodes.
        snapshot = self._snapshot()
        if snapshot.get("truncated") is not False or type(snapshot.get("snapshotId")) is not int:
            raise RuntimeError("incomplete launch snapshot")
        nodes = [n for n in snapshot["nodes"] if n.get("testId") == selector]
        if (len(nodes) != 1 or nodes[0].get("enabled") is not True
                or nodes[0].get("visible", True) is not True):
            raise RuntimeError("expected one visible enabled launch target")
        window = focused_application_window(self._command("dumpsys", "input"))
        if not window or not re.fullmatch(r"[0-9a-fA-F]+ " + re.escape(PACKAGE) + r"/\S+", window):
            raise RuntimeError("launch package lost focus")
        self._fence()
        # Assignment identity is public to the caller. Neither the lease
        # proof nor the agent token or any text from the app leaves the worker.
        return dict(self.assignment, schema=1, status="ready" if sequence == 1 else "observed",
                    sequence=sequence, selector={"testId": selector},
                    snapshot_id=snapshot["snapshotId"], package=PACKAGE,
                    boot_sha256=sha(self.boot_id.encode()),
                    app_sha256=self.inputs["fixture"], agent_sha256=self.inputs["agent"],
                    diagnostic=f"recordings/{self.index}", held=self.hold)

    def perform(self, case, cancelled):
        flow = check_steps(case)
        selector = ready_step(case).target["testId"] if self.hold else COUNTER
        self._start()
        if cancelled.is_set():
            return "canceled", []
        message = self._observe(selector, 1)
        self._record("ready", message)
        if self.hold:
            deadline = time.monotonic() + 60
            for sequence in range(1, 17):
                self.stage = "await_control"
                publish(message)
                command = read_command(sys.stdin.fileno(), cancelled, deadline)
                if (not isinstance(command, dict)
                        or set(command) != {"op", "session_id", "generation", "sequence"}
                        or type(command["sequence"]) is not int or command["sequence"] != sequence
                        or type(command["generation"]) is not int
                        or command["session_id"] != message["session_id"]
                        or command["generation"] != message["generation"]
                        or command["op"] not in ("observe", "continue", "release")):
                    raise ValueError("invalid launch control")
                if command["op"] == "release":
                    return "canceled", []
                current = self._observe(selector, sequence + 1)
                if (time.monotonic() >= deadline or cancelled.is_set()
                        or current["snapshot_id"] <= message["snapshot_id"]):
                    raise RuntimeError("expired or stale observation")
                if command["op"] == "continue":
                    self._record("continued", current)
                    break
                message = current
            else:
                raise RuntimeError("launch control limit")
        self._fence()
        self._check("check-fixture " + self.inputs["fixture"])
        return self._run_steps(flow, cancelled)
