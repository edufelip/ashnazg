"""Single-owner, fresh-device trial. The live Darling installation is never a target."""
import argparse
from contextlib import contextmanager, suppress
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import time

from verify_app import verify_app

ENGINE = Path(__file__).resolve().with_name("engine")
GIB = 1 << 30


class ResourceLimit(Exception):
    """A host guard must unwind the trial, even inside a retryable CLI poll."""


def write(path, data):
    tmp = path.with_name(path.name + ".new")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)


@contextmanager
def defer_stop():
    """Finish teardown on repeated signals, then honor cancellation before another trial."""
    pending = []
    def remember(signum, frame):
        pending.append(signum)
    old = {sig: signal.signal(sig, remember) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)
    if pending:
        raise KeyboardInterrupt


def end_command(proc):
    # Popen starts a new session. Descendants can hold the output pipes open.
    with suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.communicate(timeout=2)
    except subprocess.TimeoutExpired:
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=5)
        for stream in (proc.stdout, proc.stderr):
            stream.close()


def load_flow(path):
    from journey import _validate
    flow = json.loads(path.read_text())
    if not isinstance(flow, dict):
        raise ValueError("expected a flow object")
    _validate(flow.get("steps"))
    return flow


def tail(path, limit=65536):
    with path.open("rb") as stream:
        stream.seek(max(0, os.fstat(stream.fileno()).st_size - limit))
        return stream.read(limit)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def available():
    return int(next(s.split()[1] for s in Path("/proc/meminfo").read_text().splitlines()
                    if s.startswith("MemAvailable:"))) * 1024


def members(group):
    pids = set()
    for f in group.rglob("cgroup.procs"):
        try:
            pids.update(f.read_text().split())
        except FileNotFoundError:
            continue
    return pids


def owned_listeners(pids):
    # Only attribute a listening port if a process in the device scope holds its socket.
    sockets = set()
    for pid in pids:
        for fd in Path("/proc", pid, "fd").glob("*"):
            try:
                link = os.readlink(fd)
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                continue
            if link.startswith("socket:["):
                sockets.add(link[8:-1])
    ports = set()
    for table in ("tcp", "tcp6"):
        for row in Path("/proc/net", table).read_text().splitlines()[1:]:
            fields = row.split()
            if fields[3] == "0A" and fields[9] in sockets:
                ports.add(int(fields[1].split(":")[1], 16))
    return sorted(ports)


def helper_processes(state):
    for path in state.glob("mtlvk*.pid"):
        try:
            pid = path.read_text().strip()
            if not pid.isdecimal():
                continue
            cmd = Path("/proc", pid, "cmdline").read_bytes().split(b"\0")
            if len(cmd) > 1 and cmd[1] == os.fsencode(path.with_suffix(".sock")):
                yield pid
        except OSError:
            continue


def check_host(report):
    if report.get("schema") != 1 or report.get("ready") is not True:
        failed = [c["name"] for c in report.get("checks", []) if c["level"] == "fail"]
        if "Darling user namespace" in failed:
            raise RuntimeError("Darling user namespace preflight failed")
        raise RuntimeError("host check failed: " + ", ".join(failed))
    status = report["limits"]
    limits = status["limits"]
    if not status["can_boot"] or limits["max_devices"] != 1 or limits["min_free_mb"] < 6144:
        raise RuntimeError("budget or concurrency check failed")
    if status["usage"]["devices"] or report.get("phones") != []:
        raise RuntimeError("experiment requires an empty private device directory")


def foreground(state, bundle):
    return state.get("locked") is not True and any(
        a["bundle_id"] == bundle and a["installed"] and a["running"]
        and any(p["state"] == "foreground" for p in a.get("processes", []))
        for a in state["apps"])


def ready_element(result, bundle, target):
    return any(e["app"] == bundle and e.get("id") == target and not e.get("covered")
               and not e.get("offscreen") and min(e["frame"][2:]) > 0
               for e in result["elements"])


def other_ci_active(proc=Path("/proc")):
    """Ignore idle listeners and the worker that launched this very canary."""
    ancestors = set()
    pid = os.getpid()
    while pid and pid not in ancestors:
        ancestors.add(pid)
        try:
            status = (proc / str(pid) / "status").read_text(errors="replace")
            pid = int(next(s.split()[1] for s in status.splitlines() if s.startswith("PPid:")))
        except (OSError, StopIteration, ValueError):
            break
    for entry in proc.iterdir():
        if entry.name.isdecimal() and int(entry.name) not in ancestors:
            with suppress(OSError):
                if (entry / "comm").read_bytes().strip() == b"Runner.Worker":
                    return True
    return False


def wait_for_capacity(seconds, cpus, quiet=False):
    """Wait before allocating a run. The engine still performs its full admission check."""
    deadline = time.monotonic() + seconds
    load_limit = min(cpus, 10) if quiet else cpus
    memory_floor = (16 if quiet else 14) * GIB
    while (os.getloadavg()[0] >= load_limit or available() < memory_floor
           or (quiet and other_ci_active())):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("host busy before trial allocation")
        time.sleep(min(10, remaining))


@contextmanager
def device_slot(root, wait, quiet):
    """Wait outside the device lock. Never hold up a running CI job while idle."""
    deadline = time.monotonic() + wait
    with (root / "trial.lock").open("a") as lock:
        while True:
            if wait:
                wait_for_capacity(max(0, deadline - time.monotonic()), len(os.sched_getaffinity(0)), quiet)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise
                time.sleep(min(5, left))
        if (root / "interactive.json").exists():
            raise RuntimeError("stop the interactive session before running a trial")
        yield


def wait_for_dev_api(sample, *, config=False):
    """Warm the same resolver and DEV origin before Meer starts its five-second config request."""
    endpoint = ["https://api.dev.guiabrecho.com.br/actuator/health"]
    if config:
        # Same public client metadata as Meer DEV. The host check runs before
        # app capture and never contributes to the device's response count.
        endpoint = [
            "-H", "X-Push-Environment: DEV", "-H", "X-App-Package: com.edufelip.meer",
            "-H", "X-Meer-Platform: ios", "-H", "X-Meer-App-Version: 1.14.0",
            "-H", "X-App-Version: 1.14.0", "-H", "X-Meer-Api-Contract: 3",
            "https://api.dev.guiabrecho.com.br/mobile/config",
        ]
    deadline = time.monotonic() + 90
    attempts = []
    while True:
        sample()
        left = deadline - time.monotonic()
        if left <= 0:
            break
        probe = {"ready": False}
        attempts.append(probe)
        try:
            result = subprocess.run(
                ["curl", "-q", "--silent", "--proto", "=https", "--max-filesize", "65536",
                 "--max-time", str(min(5, left)), "--write-out",
                 r"\n%{http_code} %{time_namelookup} %{time_total}",
                 *endpoint],
                capture_output=True, text=True, timeout=min(6, left))
            probe["rc"] = result.returncode
            body, _, timings = result.stdout.rpartition("\n")
            code, dns, elapsed = timings.split()
            dns, elapsed = float(dns), float(elapsed)
            if not (math.isfinite(elapsed) and 0 <= dns <= elapsed):
                raise ValueError("invalid health timing")
            probe.update(status=int(code), dns_s=dns, total_s=elapsed)
            if result.returncode == 0 and code == "200" and elapsed < 2:
                data = json.loads(body)
                field, value = ("environment", "DEV") if config else ("status", "UP")
                probe["ready"] = isinstance(data, dict) and data.get(field) == value
        except subprocess.TimeoutExpired:
            probe["timeout"] = True
        except ValueError:
            probe["invalid_response"] = True
        left = deadline - time.monotonic()
        if left <= 0:
            break
        if probe["ready"]:
            return attempts
        time.sleep(min(1, left))
    kind = "configuration" if config else "health"
    raise TimeoutError(f"DEV {kind} check missed 90 s deadline after {len(attempts)} probes")


class Trial:
    def __init__(self, root):
        # Keep the translated Darwin socket path inside sockaddr_un.sun_path.
        for _ in range(32):
            self.name = "ax" + secrets.token_hex(2)
            self.out = root / "runs" / self.name
            try:
                self.out.mkdir(mode=0o700, parents=True)
                break
            except FileExistsError:
                continue
        else:
            raise FileExistsError("could not allocate a fresh run directory")
        self._bind(root)
        self.start = time.monotonic()
        self.report = {"device": self.name, "stages": {}, "result": "failed"}
        print(self.out, flush=True)

    @classmethod
    def resume(cls, root, name):
        """Reattach to a session after the caller has acquired trial.lock."""
        if not re.fullmatch(r"ax[0-9a-f]{4}", name):
            raise ValueError("invalid private session name")
        self = cls.__new__(cls)
        self.name = name
        self.out = root / "runs" / name
        self._bind(root)
        self.report = json.loads((self.out / "result.json").read_text())
        if self.report["device"] != name or self.report.get("result") != "interactive":
            raise RuntimeError("session receipt mismatch")
        self.start = self.report["started_at"]
        return self

    def _bind(self, root):
        self.var = root / "state/data/x86sim/var"
        self.state = self.var / ("run-a64-" + self.name)
        self.prefix = root / "state/cache/x86sim" / ("a64prefix-" + self.name)
        self.device = self.var / ("device-a64-" + self.name)
        if len(os.fsencode("/Volumes/SystemRoot" + str(self.state.resolve() / "mtlvk.sock"))) > 103:
            raise ValueError("choose a shorter X86SIM_TRIAL_ROOT to keep Metal available")
        self.cg = None
        self.scopes = set()
        self.helpers = {}
        self.stopping = False
        self.next_sample = 0

    def stage(self, name):
        if name in self.report["stages"]:
            name = "repeat_" + name
        self.report["stages"][name] = round(time.monotonic() - self.start, 3)
        write(self.out / "result.json", self.report)
        print(name, self.report["stages"][name], flush=True)

    def sample(self):
        if self.stopping or time.monotonic() < self.next_sample:
            return
        self.next_sample = time.monotonic() + 1
        free = available()
        if free < 6 * GIB:
            raise ResourceLimit("host memory reserve crossed")
        scope = self.state / "scope"
        if self.cg is None and scope.is_file():
            unit = scope.read_text().strip()
            if not re.fullmatch(r"x86sim-\d+\.scope", unit):
                raise RuntimeError("invalid device scope")
            group = subprocess.check_output(
                ["systemctl", "--user", "show", unit, "-p", "ControlGroup", "--value"],
                text=True, timeout=5).strip()
            if group and group.endswith("/x86sim.slice/" + unit):
                self.cg = Path("/sys/fs/cgroup") / group.lstrip("/")
                self.scopes.add(self.cg)
                self.report["scope"] = unit
        data = {"t": round(time.monotonic() - self.start, 2), "available": free}
        if self.cg and self.cg.exists():
            data["scope"] = self.cg.name
            for field in ("memory.current", "memory.peak", "memory.max", "memory.swap.current",
                          "memory.swap.max"):
                data[field] = (self.cg / field).read_text().strip()
            if data["memory.max"] == "max" or int(data["memory.max"]) > 12 * GIB:
                raise ResourceLimit("device memory cap missing")
            pids = members(self.cg)
            gpu = set(helper_processes(self.state))
            for pid in gpu:
                self.helpers[pid] = self.state
            if not hasattr(self, "ports_at") or time.monotonic() - self.ports_at > 5:
                self.ports_at = time.monotonic()
                self.report["observed_tcp_ports"] = sorted(
                    set(self.report.get("observed_tcp_ports", [])) | set(owned_listeners(pids | gpu)))
            data["cpu_usec"] = int((self.cg / "cpu.stat").read_text().split()[1])
            data["scope_processes"] = len(pids)
            pss = []
            for pid in pids | gpu:
                try:
                    lines = Path("/proc", pid, "smaps_rollup").read_text().splitlines()
                    values = [int(l.split()[1]) for l in lines if l.startswith("Pss:")]
                    if pid in pids:
                        pss.extend(values)
                    if pid in gpu and values:
                        data.setdefault("gpu_helper_pss_kb", {})[pid] = values[0]
                except (PermissionError, ProcessLookupError, FileNotFoundError):
                    continue  # short-lived or unreadable process, report count below
            data.update(pss_kb=sum(pss) if pss else None, measured_pids=len(pss))
        with (self.out / "metrics.jsonl").open("a") as f:
            print(json.dumps(data), file=f)

    def command(self, *args, timeout=30, accept=(0,)):
        started = time.monotonic()
        # Do not spend a short per-key deadline walking every process's smaps.
        # Still guard host memory and resume full sampling on the next long call.
        if not self.stopping and args[:2] == ("--phone", self.name) and timeout <= 8:
            if available() < 6 * GIB:
                raise ResourceLimit("host memory reserve crossed")
        else:
            self.sample()
        proc = subprocess.Popen([ENGINE, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace", start_new_session=True)
        completed = False
        try:
            while True:
                left = timeout - (time.monotonic() - started)
                if left <= 0:
                    raise RuntimeError(f"{args[0]} deadline after {timeout}s")
                try:
                    out, err = proc.communicate(timeout=min(left, 1))
                    completed = True
                    break
                except subprocess.TimeoutExpired:
                    self.sample()
        finally:
            # A leader can exit before descendants release the capture pipes.
            if not completed:
                with defer_stop():
                    end_command(proc)
            logged = (*args[:3], "[redacted]") if args[2:3] in (("type",), ("openurl",)) else args
            with (self.out / "commands.jsonl").open("a") as f:
                print(json.dumps({"args": logged, "rc": proc.returncode,
                                  "seconds": round(time.monotonic() - started, 3)}), file=f)
        if proc.returncode not in accept:
            if logged != args:
                raise RuntimeError(f"{args[2]}: exit {proc.returncode}")
            raise RuntimeError(f"{args}: exit {proc.returncode}: {(err or out)[-600:]}")
        return out

    def phone(self, *args, **kwargs):
        return self.command("--phone", self.name, *args, **kwargs)

    def query(self, *args, timeout=20):
        result = json.loads(self.phone(*args, "--json", timeout=timeout))
        if result.get("schema") != 1 or result.get("phone") != self.name:
            raise RuntimeError("unexpected device or schema")
        return result

    def wait(self, predicate, seconds, what):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.5)
        raise RuntimeError("timeout awaiting " + what)

    def boot(self):
        self.command("start", self.name, timeout=90)
        self.phone("wait", "home", "300", timeout=315)
        self.stage("booted")

        def healthy():
            doc = json.loads(self.command("device", "list", "--json"))
            phone = next(p for p in doc["phones"] if p["name"] == self.name)
            write(self.out / "device.json", phone)
            return (phone["state"] == "running" and phone["home"] and phone["os"] == "iOS 27.2"
                    and phone.get("responsive") and phone.get("input") == "ready"
                    and phone.get("backboardd") and self.cg and self.cg.exists())

        self.wait(healthy, 50, "SpringBoard, input, backboardd and device scope")
        write(self.out / "gpu.json", self.query("gpu"))
        self.stage("services_ready")

    def install(self, app, bundle):
        if bundle in self.query("listapps")["apps"]:
            raise RuntimeError("app already present on fresh device")
        self.stage("install_requested")
        failure = None
        try:
            out = self.phone("install", str(app), timeout=330)
            (self.out / "install.log").write_text(out)
        except RuntimeError as exc:
            failure = str(exc)
        # The 0.13.1 host can give up at 120s while the guest still waits for 300s.
        # Preserve a missing reply as a failure even if registration later succeeds.
        if failure:
            self.report["install_error"] = failure
            elapsed = time.monotonic() - self.start - self.report["stages"]["install_requested"]
            remaining = max(1, 305 - elapsed) if elapsed >= 115 else 1
            self.wait(lambda: bundle in self.query("listapps")["apps"], remaining, "late registration")
            self.stage("registered_after_error")
            raise RuntimeError(failure)
        if bundle not in self.query("listapps")["apps"]:
            raise RuntimeError("install returned without LaunchServices registration")
        self.stage("installed")

    def launch(self, bundle, target):
        self.stage("launch_requested")
        result = self.phone("launch", "--oslog", bundle, timeout=260)
        repeat = "repeat_launch_requested" in self.report["stages"]
        (self.out / ("repeat-launch.log" if repeat else "launch.log")).write_text(result)
        self.stage("launch_returned")

        def active():
            doc = self.query("app-state", bundle)
            name = "repeat-app-state" if repeat else "app-state"
            write(self.out / (name + ".json"), doc)
            if bundle == "com.edufelip.meer.dev" and not foreground(doc, bundle):
                for path in (self.device / "data/var/log").glob("oslog.Meer.*.log"):
                    if b"Application failed to launch: UIScene life cycle is required" in tail(path):
                        raise RuntimeError("UIKit requires UIScene lifecycle for this Meer build")
            return foreground(doc, bundle)

        self.wait(active, 90, "foreground app")
        self.stage("foreground")
        def interactive():
            snap = self.query("snapshot")
            self.report["last_visible_ids"] = sorted({
                el["id"] for el in snap["elements"] if el.get("app") == bundle
                and el.get("id") and not el.get("offscreen") and not el.get("covered")
            })[:80]
            if bundle == "org.ashnazg.x86probe":
                for el in snap["elements"]:
                    if el["app"] == bundle and el.get("id") == "probe-error":
                        raise RuntimeError("Keychain: " + str(el.get("label")))
            return ready_element(snap, bundle, target)

        self.wait(interactive, 60, "interactive " + target)
        self.report.setdefault("visible_targets", []).append(target)
        self.stage("test_ready")

    def save_diagnostics(self):
        # Device deletion removes the engine logs. Keep bounded tails in the private run folder.
        boot = self.prefix.parent / f"launcher-boot-{self.device.name}.log"
        files = [boot, self.state / "lsim.out", self.state / "mtlvk.log",
                 self.state / "mdnsresponder.log",
                 self.state / "boot-failed", self.state / "oom.txt", self.state / "jetsam.log"]
        apps = ["Meer", "KeyProbe"]
        executable = self.report.get("executable")
        if isinstance(executable, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_. -]*", executable):
            apps.append(executable)
        for app in apps:
            files.extend((self.device / "data/var/log").glob(f"oslog.{app}.*.log"))
            files.extend((self.prefix / "private/var/tmp/x86sim-a64").glob(f"{app}.*.log"))
        for path in files:
            try:
                if not path.is_file() or path.is_symlink():
                    continue
                # A burst of image logs can push the startup timeout out of 64 KiB.
                limit = 8 << 20 if path.name.startswith("oslog.Meer.") else 65536
                (self.out / path.name).write_bytes(tail(path, limit))
            except OSError as exc:
                self.report.setdefault("diagnostic_errors", []).append(str(exc))

    def cleanup(self, *, stopped_template=None):
        self.stopping = True
        errors = []
        if self.device.exists():
            try:
                self.command("stop", self.name, timeout=90)
                self.stage("stopped")
            except RuntimeError as exc:
                errors.append(str(exc))
            try:
                self.command("device", "delete", self.name, "--stop", timeout=100)
            except RuntimeError as exc:
                errors.append(str(exc))
        paths = [self.device, self.state, self.prefix, Path(str(self.prefix) + ".workdir"),
                 Path(os.environ["XDG_RUNTIME_DIR"]) / f"x86sim-a64-{self.name}-simfb.ring"]
        paths.extend(self.scopes)
        for pid, state in self.helpers.items():
            try:
                args = Path("/proc", pid, "cmdline").read_bytes().split(b"\0")
                if len(args) > 1 and os.path.dirname(args[1]) == os.fsencode(state):
                    errors.append(f"GPU helper {pid} still running")
            except FileNotFoundError:
                pass
        remaining = [str(p) for p in paths if os.path.lexists(p)]
        data = json.loads(self.command("device", "list", "--json"))
        expected = [] if stopped_template is None else [stopped_template]
        if [d["name"] for d in data["phones"]] != expected or data["limits"]["usage"]["devices"]:
            errors.append("unexpected device list after cleanup")
        for table in ("tcp", "tcp6"):
            for row in Path("/proc/net", table).read_text().splitlines()[1:]:
                fields = row.split()
                port = int(fields[1].split(":")[1], 16)
                if fields[3] == "0A" and port in self.report.get("observed_tcp_ports", []):
                    errors.append(f"previously owned port {port} still listening")
        if remaining:
            errors.append("leftovers: " + ", ".join(remaining))
        if errors:
            raise RuntimeError("; ".join(errors))
        self.stage("cleaned")

    def run(self, app, bundle, flow=None, target="login-guest-cta", warm=False, map_test=False, auth_port=None, performance=False):
        try:
            check = json.loads(self.command("check", "--json", timeout=90, accept=(0, 1)))
            write(self.out / "host.json", check)
            check_host(check)
            self.stage("preflight")
            if self.device.exists() or self.prefix.exists() or self.state.exists():
                raise RuntimeError("device name collision")
            try:
                self.command("device", "create", "--model", "iPhone 17 Pro", self.name, timeout=180)
                self.stage("created")
                self.boot()
                if performance:
                    import perf
                    perf.run(self, app, bundle, measure_clone=True)
                elif warm:
                    self.command("stop", self.name, timeout=90)
                    self.stage("cold_stop")
                    self.cg = None
                    self.stage("warm_start")
                    self.boot()
                if app and not performance:
                    self.install(app, bundle)
                    if flow and flow.get("name") == "ios-linux-sim-guest-smoke":
                        self.report["dev_health"] = wait_for_dev_api(self.sample)
                        self.report["dev_config_preflight"] = wait_for_dev_api(self.sample, config=True)
                    if flow and flow.get("name") == "et634-key-by-key":
                        self.phone("keyboard", "hardware", "connect")
                    if (flow or auth_port) and "profile" not in self.report:
                        self.phone("net", "capture", bundle, "on", "--limit", "0")
                    if bundle == "org.ashnazg.x86probe":
                        self.launch(bundle, "probe-written")
                        self.phone("terminate", bundle)
                        self.wait(lambda: not any(a["running"] for a in
                                  self.query("app-state", bundle)["apps"]), 20, "process exit")
                        self.launch(bundle, "probe-persisted")
                    else:
                        self.launch(bundle, target)
                    if auth_port:
                        from auth_check import auth_check
                        auth_check(self, bundle, auth_port)
                    if map_test:
                        from map_check import map_check
                        map_check(self, bundle)
                    if flow:
                        from journey import run_flow
                        self.report["journey"] = run_flow(
                            self.phone, bundle, flow["steps"], self.out,
                            mdns_log=self.state / "mdnsresponder.log",
                            app_log_dir=self.device / "data/var/log",
                        )
                        if flow.get("name") == "ios-linux-sim-guest-smoke":
                            stream = self.report["journey"][-1]
                            if not stream["details"].get("dev_config", {}).get("verified"):
                                raise RuntimeError("Meer DEV configuration GET missing, failed or late")
                        self.stage("flow_done")
                        if flow.get("name") == "et634-key-by-key":
                            from journey import verify_submission
                            submission = verify_submission(self.phone, bundle, "brecho")
                            self.report["submission"] = submission
                            if not submission["verified"]:
                                raise RuntimeError("expected one successful DEV store search for brecho")
                            self.stage("submission_verified")
            except Exception as exc:
                self.report["failure"] = str(exc)
                if self.device.exists() and available() >= 6 * GIB:
                    try:
                        self.phone("screenshot", str(self.out / "failure.png"), timeout=10)
                    except RuntimeError as capture:
                        self.report["capture_error"] = str(capture)
                raise
            finally:
                with defer_stop():
                    try:
                        self.save_diagnostics()
                    finally:
                        self.cleanup()
            steps = self.report.get("journey", [])
            # A successful swipe cannot establish that the map rendered tiles.
            if map_test or any(step["status"] != "pass" for step in steps):
                self.report["result"] = "inconclusive"
            else:
                self.report["result"] = "pass"
        except KeyboardInterrupt:
            self.report["error"] = "trial interrupted by signal"
            raise
        except Exception as exc:
            self.report["error"] = str(exc)
            raise
        finally:
            write(self.out / "result.json", self.report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path)
    parser.add_argument("--flow", type=Path)
    parser.add_argument("--profile", metavar="NAME",
                        help="run housegains, mychampions, comradia or easypolitics on a fresh device")
    parser.add_argument("--performance", action="store_true",
                        help="measure reboot and same-device registered app reuse")
    parser.add_argument("--warm", action="store_true")
    parser.add_argument("--map", action="store_true")
    parser.add_argument("--mock-auth-port", type=int, metavar="PORT",
                        help="verify sign-in, links, session restoration and logout using a loopback mock build")
    parser.add_argument("--count", type=int, default=1, choices=range(1, 301), metavar="N")
    parser.add_argument("--wait-for-host", type=int, default=0, metavar="SECONDS",
                        help="before each trial wait for load below CPU count and 14 GiB available")
    parser.add_argument("--quiet-host", action="store_true",
                        help="require load below 10, 16 GiB available and no other active Actions worker")
    args = parser.parse_args()
    if args.quiet_host and not args.wait_for_host:
        parser.error("--quiet-host requires --wait-for-host SECONDS")
    if args.wait_for_host < 0:
        parser.error("--wait-for-host must be nonnegative")
    if args.performance and (not args.app or args.flow or args.map or args.warm or args.mock_auth_port):
        parser.error("--performance requires a standalone Meer app trial")
    if args.mock_auth_port is not None and (
            not 1024 <= args.mock_auth_port <= 65535 or not args.app or args.flow or args.map or args.count != 1):
        parser.error("mock authentication needs one separate app trial and loopback port 1024-65535")
    if args.flow and args.map:
        parser.error("map and journey each need their own fresh login")
    if not args.app and (args.map or args.flow or args.mock_auth_port or args.count > 1):
        parser.error("--flow and repeated trials require an app")
    root = Path(os.environ["X86SIM_TRIAL_ROOT"]).resolve(strict=True)
    profile = None
    if args.profile is not None:
        from app_profiles import get_profile, check_fixture
        if not args.app or args.flow or args.warm or args.map or args.mock_auth_port or args.performance:
            parser.error("--profile requires a standalone app without other flow options")
        try:
            profile = get_profile(args.profile)
        except ValueError as exc:
            parser.error(str(exc))
    bundle = None
    if args.app:
        args.app = args.app.resolve(strict=True)
        info = verify_app(args.app)
        if profile:
            try:
                check_fixture(args.app, info, profile)
            except ValueError as exc:
                parser.error(str(exc))
        elif not info["valid"] or info["bundle_id"] not in ("com.edufelip.meer.dev", "org.ashnazg.x86probe"):
            parser.error(f"expected Meer DEV simulator app: {info['errors']}")
        bundle = info["bundle_id"]
        if bundle == "org.ashnazg.x86probe" and (args.performance or args.map or args.flow or args.mock_auth_port or args.count > 1):
            parser.error("keychain probe is a single separate trial")
    flow = load_flow(args.flow) if args.flow else profile
    os.umask(0o077)
    for _ in range(args.count):
        with device_slot(root, args.wait_for_host, args.quiet_host):
            trial = Trial(root)
            if args.app:
                trial.report["sha256"] = {
                    p.name: digest(p)
                    for p in [args.app / info["executable"]["path"], args.app / "main.jsbundle"] if p.is_file()}
            if profile:
                trial.report.update(profile=profile["name"], bundle=bundle, executable=info["executable"]["path"])
            trial.run(args.app, bundle, flow, target=profile["target"] if profile else "login-guest-cta",
                      warm=args.warm, map_test=args.map, auth_port=args.mock_auth_port,
                      performance=args.performance)
            if trial.report["result"] != "pass":
                raise SystemExit(2)


def interrupt(*_):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupt)
    main()
