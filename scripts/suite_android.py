"""Explicit, dedicated-emulator fixture worker for the public suite runner."""
import contextlib
import os
import select
import subprocess
import time
import uuid

from .agent_session_benchmark import COUNTER, PACKAGE, frame_count
from .benchmark import McpProcess, NoActiveWindow, assert_fixture_count, mcp_snapshot_payload
from .flow_spec import parse_flow, resolve_flow
from .harness import DeviceHarness
from .session_status import produce_android_status
from .suite_io import decode, sha

OPS = {"tap", "text", "assert_visible", "assert_text", "assert_absent", "screenshot"}
TIMING_EVENTS = (
    "request", "admission", "provisioning", "guest_ready", "install", "bundle_ready",
    "first_useful_snapshot", "startup_pixels", "input_requested", "accepted_reply",
    "confirmed_state", "fresh_pixels", "last_assertion", "cleanup",
    "capacity_released", "restored_pool_capacity",
)


def check_steps(case):
    flow = resolve_flow(parse_flow(case["flow"]), "android")
    if any(step.op not in OPS for step in flow.steps):
        raise ValueError("unsupported fixture operation")
    return flow


def matches(snapshot, step):
    if snapshot.get("truncated") or not isinstance(snapshot.get("nodes"), list):
        raise ValueError("incomplete snapshot")
    nodes = [n for n in snapshot["nodes"] if all(n.get(k) == v for k, v in step.target.items())]
    if step.op == "assert_absent":
        return not nodes
    return len(nodes) == 1 and (step.op == "assert_visible"
                                or nodes[0].get("text") == step.fields["equals"])


class AndroidWorker:
    """One process-bound reservation covers a fixture's entire clean-state attempt."""
    def __init__(self, binary, serial, paths, inputs):
        self.teardown = None
        self.flight = None
        self.stage = "acquire"
        self.inputs = inputs
        self.binary, self.serial, self.paths = binary, serial, paths
        self.host = self.device = self.mcp = None
        self.boot_id = None
        self.owns_fixture = False
        self.admitted = False
        self.lease = None
        self._agent_observation = None
        self._reserve_observation = None
        self._cleanup_observation = None
        self._timing = {}
        self._timeouts = []
        self.capacity_refused = False

    def _mark(self, event):
        if event in TIMING_EVENTS:
            self._timing[event] = time.monotonic_ns()

    def set_recorder(self, recorder):
        self.flight = recorder

    def _receive(self, seconds=30):
        if not select.select([self.host.stdout], [], [], seconds)[0]:
            self._timeouts.append({"stage": self.stage, "at_ns": time.monotonic_ns()})
            raise TimeoutError("lease unavailable")
        line = self.host.stdout.readline(4096)
        if not line.endswith(b"\n"):
            raise RuntimeError("lease rejected")
        return decode(line)

    def _check(self, message="check"):
        self.host.stdin.write(message.encode() + b"\n")
        self.host.stdin.flush()
        if self._receive().get("ok") is not True:
            raise RuntimeError("operation no longer admitted")

    def acquire(self, index, case):
        # A worker object may be reused after a verified release.  Never carry
        # an earlier lease or observation into a new assignment (or into a
        # setup-failure sidecar).
        self.lease = None
        self._agent_observation = None
        self._reserve_observation = None
        self._cleanup_observation = None
        self._timing = {}
        self._timeouts = []
        self.capacity_refused = False
        self.admitted = False
        self._mark("request")
        project = sha(os.fsencode(os.getcwd()))[:32]
        args = [self.binary, "capacity", "--hold", uuid.uuid4().hex, "--project", project,
                "--timeout", "300",
                "--resource", f"device.{self.serial}"]
        for lock in sorted(case["locks"]):
            args += ["--resource", f"test.{lock}"]
        self.teardown = None
        self.host = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            lease = self._receive(330)
        except TimeoutError:
            self.capacity_refused = True
            raise
        self._mark("admission")
        self.admitted = True
        self.lease = lease
        self._reserve_observation = {"admitted": True}
        return lease

    def _boot_id(self):
        return str(uuid.UUID(self.device.adb_cmd("shell", "cat", "/proc/sys/kernel/random/boot_id",
                                                 timeout=5).stdout.strip()))

    def _install(self):
        self.device.install(*self.paths)

    def _start(self):
        self._check()
        self.stage = "preflight"
        self._mark("provisioning")
        self.device = d = DeviceHarness(local_port=0, serial=self.serial)
        d.assert_available()
        if d.adb_cmd("shell", "getprop", "ro.kernel.qemu", timeout=5).stdout.strip() != "1":
            raise RuntimeError("dedicated emulator required")
        if d.adb_cmd("shell", "getprop", "sys.boot_completed", timeout=5).stdout.strip() != "1":
            raise RuntimeError("guest boot is not complete")
        package_service = d.adb_cmd("shell", "cmd", "package", "list", "packages",
                                    check=False, timeout=10)
        if (package_service.returncode != 0 or not package_service.stdout.strip()
                or package_service.stdout.lstrip().startswith("Error:")):
            raise RuntimeError("package service unavailable")
        d.wait_for_stable_configuration()
        self.boot_id = self._boot_id()
        self._agent_observation = {
            "state": "starting",
            "target": self.serial,
            "checked_at": str(time.time_ns()),
        }
        for field, prop in (("api", "ro.build.version.sdk"), ("abi", "ro.product.cpu.abi")):
            actual = d.adb_cmd("shell", "getprop", prop, timeout=5).stdout.strip()
            if field in self.inputs and str(self.inputs[field]) != actual:
                raise RuntimeError("device configuration differs from the request")
        for package in (PACKAGE, "dev.ashnazg.agent"):
            pid = d.adb_cmd("shell", "pidof", package, timeout=5, check=False)
            if pid.returncode != 1 or pid.stdout.strip():
                raise RuntimeError("fixture already in use or unavailable")
        self._mark("guest_ready")
        self._check()
        self.stage = "install"
        self._mark("install")
        self._install()
        self._check()
        self.stage = "reset"
        if d.adb_cmd("shell", "pm", "clear", PACKAGE).stdout.strip() != "Success":
            raise RuntimeError("fixture reset failed")
        self.stage = "instrumentation"
        d.start(*self.paths, install=False)
        self._mark("bundle_ready")
        self._check(f"bound {d.local_port}")
        self.stage = "launch"
        self.owns_fixture = True
        d.adb_cmd("shell", "am", "start", "-W", "-n", f"{PACKAGE}/.MainActivity", timeout=60)
        self.stage = "connect"
        self.mcp = McpProcess(self.binary, d)
        self.stage = "readiness"
        initial = self._snapshot()
        self._mark("first_useful_snapshot")
        self._confirm_counter(initial, 0)
        self._check("ready")
        self._agent_observation = {
            "state": "ready",
            "target": self.serial,
            "checked_at": str(time.time_ns()),
        }

    def _snapshot(self):
        for attempt in range(5):
            self._check()
            try:
                snap = mcp_snapshot_payload(self.mcp.call_tool("ui_snapshot", {}))
                break
            except NoActiveWindow:
                if attempt == 4:
                    raise
                time.sleep(.08)
        self._check()
        if not any(n.get("testId") == COUNTER for n in snap["nodes"]):
            raise RuntimeError("unexpected foreground app")
        return snap

    def _confirm_counter(self, snap, count):
        assert_fixture_count(snap, count, "fixture counter")
        if count:
            self._mark("confirmed_state")
        deadline = time.monotonic() + 15
        for attempt in range(25):
            if time.monotonic() >= deadline:
                break
            if attempt:
                # Window insets may have moved the marker since the last read.
                snap = self._snapshot()
                assert_fixture_count(snap, count, "fixture counter while waiting for pixels")
            self._check()
            try:
                png = self.mcp.screenshot("png")
            except NoActiveWindow:
                # Reacquire the counter and geometry before another read.
                # A lost action reply or a mismatched request ID must propagate.
                self._check()
                if attempt == 24:
                    raise
                time.sleep(.08)
                continue
            self._check()
            try:
                seen = frame_count(png, snap)
            except RuntimeError:
                # SurfaceFlinger can still be drawing the launch animation.
                # Reobserve pixels only. Never repeat a mutation to fix a stale frame.
                seen = None
            if time.monotonic() > deadline:
                break
            if seen == count:
                self._mark("fresh_pixels" if count else "startup_pixels")
                if self.flight is not None:
                    self.flight.event("frame", {"id": "counter", "seq": count, "sha256": sha(png),
                                                "observed_ns": time.monotonic_ns()})
                return
            if seen is not None and seen != count - 1:
                break
            time.sleep(.08)
        raise RuntimeError("pixel marker does not match the counter")

    def perform(self, case, cancelled):
        flow = check_steps(case)
        self._start()
        return self._run_steps(flow, cancelled)

    def _run_steps(self, flow, cancelled):
        assertions = []
        count = 0
        for step in flow.steps:
            self.stage = step.id
            if self.flight is not None:
                self.flight.event("action", {"id": step.id, "op": step.op,
                                             "target": dict(step.target or {})})
            if cancelled.is_set():
                return "canceled", assertions
            self._check()
            if step.op.startswith("assert_"):
                deadline = time.monotonic() + step.timeout_ms/1000
                while True:
                    matched = matches(self._snapshot(), step)
                    if time.monotonic() > deadline:
                        matched = False
                        break
                    if matched:
                        break
                    if cancelled.wait(.05):
                        return "canceled", assertions
                assertions.append({"id": step.id, "status": "passed" if matched else "failed"})
                self._mark("last_assertion")
                if not matched:
                    return "failed", assertions
            elif step.op == "screenshot":
                frame = self.mcp.screenshot("png")
                self._check()
                if self.flight is not None:
                    self.flight.event("frame", {"id": step.id, "sha256": sha(frame)})
            else:
                params = {"action": "tap" if step.op == "tap" else "type", "target": dict(step.target)}
                if step.op == "text":
                    params["text"] = step.fields["value"]
                if self._boot_id() != self.boot_id:
                    raise RuntimeError("device replaced")
                self._check()
                # A second action cannot borrow the first action's confirmation.
                for event in ("accepted_reply", "confirmed_state", "fresh_pixels"):
                    self._timing.pop(event, None)
                self._mark("input_requested")
                result = mcp_snapshot_payload(self.mcp.call_tool("ui_act", params))
                self._check()
                if result.get("dispatch", {}).get("outcome") != "accepted":
                    return "inconclusive", assertions
                self._mark("accepted_reply")
                if result.get("settled") is not True:
                    return "inconclusive", assertions
                if step.op == "tap" and step.target.get("testId") == COUNTER:
                    count += 1
                    self._confirm_counter(result["snapshot"], count)
        self._check()
        return "passed", assertions

    def release(self):
        clean = False
        stopped_packages = []
        port = None
        self._cleanup_observation = {"state": "unknown"}
        self._mark("cleanup")
        try:
            if self.mcp is not None:
                self.mcp.close()
            d = self.device
            if d is not None:
                self._check("teardown")
                if self.boot_id is not None and self._boot_id() != self.boot_id:
                    raise RuntimeError("device replaced")
                if self.owns_fixture:
                    d.adb_cmd("shell", "am", "force-stop", PACKAGE, timeout=15)
                port = d.local_port if d.forward_created else None
                if port:
                    mapping = f"{self.serial} tcp:{port} tcp:7777"
                    forwards = d.adb_cmd("forward", "--list", timeout=5).stdout.splitlines()
                    if mapping not in (line.strip() for line in forwards):
                        raise RuntimeError("forward no longer owned")
                d.cleanup()
                if port:
                    remaining = d.adb_cmd("forward", "--list", timeout=5).stdout.splitlines()
                    if mapping in (line.strip() for line in remaining):
                        raise RuntimeError("forward survived cleanup")
                for package in ([PACKAGE] if self.owns_fixture else []) + (
                        ["dev.ashnazg.agent"] if d.instrumentation is not None else []):
                    stopped = d.adb_cmd("shell", "pidof", package, timeout=5, check=False)
                    if stopped.returncode != 1 or stopped.stdout.strip():
                        raise RuntimeError("cleanup unverified")
                    stopped_packages.append(package)
            if self.admitted:
                self.host.stdin.write(b"released-json\n")
                self.host.stdin.flush()
                final = self._receive(60)
                clean = (self.host.wait(timeout=60) == 0 and final["state"] == "released"
                         and not final["endpoints"] and all(final[k] == self.lease[k] for k in
                             ("session_id", "generation", "owner_id", "backend", "mode")))
                self.teardown = {"authority": final, "stopped": sorted(stopped_packages),
                                 "boot_sha256": sha(self.boot_id.encode()) if self.boot_id else None,
                                 "forward": "removed" if port else "not_created"}
                device_empty = self.owns_fixture and PACKAGE in stopped_packages
                helpers_empty = (d is not None and d.instrumentation is not None
                                 and "dev.ashnazg.agent" in stopped_packages)
                if clean and device_empty and helpers_empty:
                    self._cleanup_observation = {
                        "state": "clean",
                        "device_empty": True,
                        "helpers_empty": True,
                    }
                else:
                    # A final authority response that did not satisfy every
                    # observed teardown predicate is a failure, never a clean
                    # claim.  Missing teardown evidence remains unknown.
                    self._cleanup_observation = {"state": "failed"}
                if clean:
                    self._mark("capacity_released")
            return clean
        except Exception:
            # The exception may mean that no cleanup receipt was observed at
            # all.  Keep the sidecar at unknown rather than converting a
            # missing observation into a failure or clean claim.
            raise
        finally:
            # An invalid fence forbids guest cleanup. Reap only local children
            # still owned by this worker even when the remote identity changed.
            if self.device is not None:
                process = self.device.instrumentation
                if process is not None and process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                self.device.instrument_log.close()
            if self.host:
                with contextlib.suppress(OSError):
                    self.host.stdin.close()
                self.host.stdout.close()
                if self.host.poll() is None:
                    try:
                        self.host.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self.host.kill()
                        self.host.wait()
            self.host = self.device = self.mcp = None
            self.owns_fixture = self.admitted = False
            self.boot_id = None

    def normalized_status(self):
        """Return status only from the lease and observations this worker made.

        A lease by itself is not readiness evidence.  Likewise, a missing or
        partial teardown is represented as ``unknown`` by the status producer;
        this method never upgrades it to ``clean``.
        """
        if (not isinstance(self.lease, dict)
                or self._agent_observation is None
                or self._reserve_observation is None
                or self._cleanup_observation is None):
            return None
        return produce_android_status(
            self.lease,
            agent=self._agent_observation,
            reserve=self._reserve_observation,
            cleanup=self._cleanup_observation,
            backend=self.inputs.get("backend", "adb"),
        )

    def timing_snapshot(self):
        """Return monotonic lifecycle events and explicit unmeasured phases."""

        return {
            "clock": "monotonic_ns",
            "events": dict(self._timing),
            "timeouts": list(self._timeouts),
            "unmeasured": [event for event in TIMING_EVENTS if event not in self._timing],
        }
