"""Measure performance leads on one CI emulator. Records samples only; it never asserts a timing.

usage: run.py SUITE   (tree | tree-load | shots | shots-load)
Environment: SOURCE_ROOT, APK_DIR (built files), OUT_DIR.
"""
import json, multiprocessing, os, re, secrets, socket, statistics, subprocess, sys, time, traceback
from pathlib import Path

ROOT = Path(os.environ["SOURCE_ROOT"]).resolve()
BUILT = Path(os.environ["APK_DIR"]).resolve()
OUT = Path(os.environ["OUT_DIR"]).resolve()
sys.path.insert(0, str(ROOT))
from scripts.ci_emulator import EmulatorSupervisor, sdk_root

SUITE = sys.argv[1]
BUDGET = float(os.environ.get("BUDGET_SECONDS", "1620"))
STARTED = time.monotonic()
SHIPPED, TREE = "dev.ashnazg.agent", "dev.ashnazg.bigtree"
SERIAL = "emulator-5554"
ADB = str(sdk_root() / "platform-tools" / "adb")
rows, problems, facts = [], [], {}


def left():
    return BUDGET - (time.monotonic() - STARTED)


def adb(*args, check=True, timeout=180):
    return subprocess.run([ADB, "-s", SERIAL, *args], check=check, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=timeout).stdout


def shell(command, **kw):
    return adb("shell", command, **kw)


def ms_since(t):
    return (time.perf_counter() - t) * 1000


class Rpc:
    """Raw line RPC. The timed part does not include parsing the reply in Python."""
    def __init__(self, port, token, timeout=90):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.file, self.token, self.n = self.sock.makefile("rb", 1 << 20), token, 0

    def raw(self, method, params=None):
        self.n += 1
        wire = json.dumps({"jsonrpc": "2.0", "id": self.n, "token": self.token, "method": method, "params": params or {}}).encode() + b"\n"
        t = time.perf_counter()
        self.sock.sendall(wire)
        line = self.file.readline()
        took = ms_since(t)
        if not line:
            raise RuntimeError("agent closed the connection")
        return took, line

    def full(self, method, params=None):
        took, line = self.raw(method, params)
        reply = json.loads(line)
        if "error" in reply:
            raise RuntimeError(json.dumps(reply["error"])[:300])
        return took, reply["result"], len(line)

    def call(self, method, params=None):
        return self.full(method, params)[1]

    def close(self):
        self.file.close(); self.sock.close()


class Mcp:
    """One long-lived `ashnazg mcp` stdio process."""
    def __init__(self, binary, port, token, adb_path=ADB, handshake=True):
        env = dict(os.environ, ASHNAZG_TOKEN=token, ASHNAZG_AGENT_ADDR=f"127.0.0.1:{port}", ANDROID_SERIAL=SERIAL, ASHNAZG_ADB=adb_path)
        env.pop("ASHNAZG_AAPT", None)
        self.times = {}
        t = time.perf_counter()
        self.p = subprocess.Popen([str(BUILT / binary), "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, bufsize=1 << 20)
        self.times["spawn"] = ms_since(t)
        self.n = 0
        if handshake:
            t = time.perf_counter()
            self.request("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "measure", "version": "1"}})
            self.times["initialize"] = ms_since(t)
            self.p.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'); self.p.stdin.flush()
            t = time.perf_counter()
            self.request("tools/list", {})
            self.times["tools/list"] = ms_since(t)

    def request(self, method, params):
        self.n += 1
        wire = json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}).encode() + b"\n"
        t = time.perf_counter()
        self.p.stdin.write(wire); self.p.stdin.flush()
        line = self.p.stdout.readline()
        self.took = ms_since(t)
        if not line:
            raise RuntimeError("host closed stdout")
        return line

    def tool(self, name, arguments):
        """(ms, parsed result, reply bytes)"""
        line = self.request("tools/call", {"name": name, "arguments": arguments})
        reply = json.loads(line)
        if "error" in reply or reply["result"].get("isError"):
            raise RuntimeError(f"{name}: {json.dumps(reply)[:400]}")
        return self.took, reply["result"], len(line)

    def close(self):
        self.p.terminate()
        try: self.p.wait(5)
        except subprocess.TimeoutExpired: self.p.kill(); self.p.wait()


class Agent:
    """An agent run that is started from a stopped state."""
    def __init__(self, package, poll=0.05):
        self.package, self.token, self.marks = package, secrets.token_urlsafe(24), {}
        for _ in range(100):
            if not shell("pidof dev.ashnazg.agent; true").strip():
                break
            time.sleep(0.1)
        t = time.perf_counter()
        self.port = int(adb("forward", "tcp:0", "tcp:7777").strip())
        self.marks["forward"] = ms_since(t)
        t = time.perf_counter()
        self.log = open(OUT / "instrument.log", "ab+")
        self.p = subprocess.Popen([ADB, "-s", SERIAL, "shell", "echo DEVICE_START $EPOCHREALTIME; exec am instrument -w -e token " + self.token
                                   + f" {package}/dev.ashnazg.agent.AgentInstrumentation"], stdin=subprocess.DEVNULL, stdout=self.log, stderr=subprocess.STDOUT)
        end, error = time.monotonic() + 60, None
        while True:
            try:
                self.rpc = Rpc(self.port, self.token); self.rpc.call("ping"); break
            except Exception as exc:
                error = exc
                if time.monotonic() > end or self.p.poll() is not None:
                    self.close(); raise RuntimeError(f"agent not ready: {error}")
                time.sleep(poll)
        self.marks["instrument to ping"] = ms_since(t)

    def bench(self, **settings):
        time.sleep(0.003)  # the agent notes the write time just after the reply arrives
        return {k: round(v[0], 3) for k, v in self.rpc.call("bench", settings).items()}

    def close(self):
        if hasattr(self, "rpc"): self.rpc.close()
        shell(f"am force-stop {self.package}", check=False)
        self.p.terminate(); self.p.wait(10)
        adb("forward", "--remove", f"tcp:{self.port}", check=False)
        self.log.close()


def quantile(values, part):
    values = sorted(values)
    return values[min(len(values) - 1, round(part * (len(values) - 1)))]


def fill(lines, width):
    """`lines` numbered log lines with tag sh, with 20 lines of tag Rare spread through them."""
    part = max(1, lines // 20)
    script = ("j=0; while [ $j -lt 20 ]; do logwrapper sh -c 'i=0; while [ $i -lt %d ]; do echo \"line $1 $i $2\"; i=$((i+1)); done' x $j %s >/dev/null; log -t Rare \"rare $j\"; j=$((j+1)); done"
              % (part, "x" * width))
    shell(script)
    time.sleep(1.5)


# ---------------------------------------------------------------- snapshot size

class Tree:
    def __init__(self):
        shell(f"am start -W -n {TREE}/.MainActivity"); time.sleep(1.5)
        self.port = int(adb("forward", "tcp:0", "tcp:7801").strip())
        self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=120); self.file = self.sock.makefile("rb")

    def send(self, line):
        self.sock.sendall(line.encode() + b"\n")
        if self.file.readline() != b"ok\n": raise RuntimeError("tree app did not answer")


# ---------------------------------------------------------------- the two shipped agents

def install_agent(arm):
    """Both APKs have the same package and key, so each switch is an in-place update."""
    shell(f"am force-stop {SHIPPED}")
    t = time.perf_counter()
    adb("install", "-r", str(BUILT / f"agent-{arm}.apk"))
    took = ms_since(t)
    flags = shell(f"dumpsys package {SHIPPED}")
    debuggable = "DEBUGGABLE" in flags
    if debuggable != (arm == "base"): raise RuntimeError(f"{arm} installed with debuggable={debuggable}")
    return took


def memory(arm, block, when):
    text = shell(f"dumpsys meminfo {SHIPPED}")
    rows.append({"case": f"memory {when}: total PSS (MB, not ms)", "arm": arm, "via": "dumpsys", "block": block,
                 "ms": int(re.search(r"TOTAL PSS:\s+(\d+)", text)[1]) / 1024})


def blocks(count, body):
    for block in range(count):
        if left() < 150: problems.append(f"time budget: stopped at block {block}"); break
        for arm in (("base", "fix") if block % 2 == 0 else ("fix", "base")):
            rows.append({"case": "adb install -r of the agent", "arm": arm, "via": "adb", "block": block, "ms": install_agent(arm)})
            agent = Agent(SHIPPED, poll=0.02)
            host = Mcp("ashnazg-base", agent.port, agent.token)
            def sample(case, name, arguments, keep=True):
                took, reply, size = host.tool(name, arguments)
                if keep: rows.append({"case": case, "arm": arm, "via": "mcp", "block": block, "ms": took, "bytes": size})
                return reply
            try:
                rows.append({"case": "agent start: instrument to first ping", "arm": arm, "via": "adb", "block": block, "ms": agent.marks["instrument to ping"]})
                body(arm, block, sample)
            finally:
                host.close(); agent.close()


def tree_suite():
    def body(arm, block, sample):
        shell(f"am force-stop {TREE}"); tree = Tree()
        try:
            for nodes in (50, 500):
                rows_wanted = nodes * 61 // 250
                for i in range(7):
                    tree.send(f"build grid {rows_wanted}"); time.sleep(0.7)
                    reply = sample(f"{nodes} nodes: new screen" + (" (first of a session)" if i == 0 else ""), "ui_snapshot", {})
                    got = len(reply["structuredContent"]["nodes"])
                    if not nodes * 0.9 < got < nodes * 1.1: raise RuntimeError(f"{got} nodes, wanted about {nodes}")
                    sample(f"{nodes} nodes: nothing changed", "ui_snapshot", {}, keep=i >= 2)
            memory(arm, block, "after snapshots")
        finally:
            tree.sock.close()
        shell(f"am start -W -n {TREE}/.FeedActivity --es mode text"); time.sleep(2)
        for i in range(4):
            sample("tap", "ui_act", {"action": "tap", "target": {"text": "Checkout"}}, keep=i >= 1)
    blocks(10, body)


def shots_suite():
    def body(arm, block, sample):
        shell("logcat -c"); fill(2100, 90)
        for i in range(7):
            for case, filters in (("logs, no filter", {}), ("logs, filter matches 20 lines", {"tagFilter": "Rare"})):
                sample(case + (" (first of a session)" if i == 0 else ""), "app_logs", filters)
        for screen in ("text", "feed"):
            shell(f"am start -W -n {TREE}/.FeedActivity --es mode {screen}"); time.sleep(3)
            for i in range(5):
                for kind in ("webp", "png"):
                    sample(f"{screen}: screenshot {kind}", "ui_screenshot", {"format": kind}, keep=i >= 1)
        memory(arm, block, "after screenshots")
    blocks(8, body)


# ---------------------------------------------------------------- report

def report():
    out = [f"### {SUITE}", "", "| Case | Arm | Via | n | p50 ms | p90 ms | min to max | reply bytes p50 | phases p50 (ms) |", "|---|---|---|---|---|---|---|---|---|"]
    for key in dict.fromkeys((r["case"], r["arm"], r["via"]) for r in rows):
        found = [r for r in rows if (r["case"], r["arm"], r["via"]) == key]
        ms = [r["ms"] for r in found]
        names = dict.fromkeys(name for r in found for name in {**r.get("phases", {}), **{"@" + k: 0 for k in r.get("device", {})}})
        value = lambda r, n: r.get("device", {}).get(n[1:]) if n[0] == "@" else r.get("phases", {}).get(n)
        phases = ", ".join(f"{n} {statistics.median([value(r, n) for r in found if value(r, n) is not None]):.1f}" for n in names)
        sizes = [r["bytes"] for r in found if "bytes" in r]
        out.append(f"| {' | '.join(key)} | {len(ms)} | {statistics.median(ms):.1f} | {quantile(ms, .9):.1f} | {min(ms):.1f} to {max(ms):.1f} | {statistics.median(sizes) if sizes else '-'} | {phases} |")
    out += ["", "```", json.dumps({"facts": facts, "problems": problems}, indent=1, ensure_ascii=True)[:30000], "```", ""]
    return "\n".join(out)


def spin():
    while True: pass


class Supervisor(EmulatorSupervisor):
    def run_checks(self):
        self.tests_started = True
        os.environ["ANDROID_SERIAL"] = self.serial
        OUT.mkdir(parents=True, exist_ok=True)
        for name in ("agent-base", "bigtree"):
            adb("install", "-r", str(BUILT / f"{name}.apk"))
        time.sleep(20)  # late boot work
        workers = []
        if SUITE.endswith("load"):
            workers = [multiprocessing.get_context("fork").Process(target=spin, daemon=True) for _ in range(os.cpu_count())]
            for worker in workers: worker.start()
        load = os.getloadavg()
        try:
            {"tree": tree_suite, "shots": shots_suite}[SUITE.removesuffix("-load")]()
        except Exception:
            problems.append(traceback.format_exc()[-3000:]); traceback.print_exc()
        finally:
            for worker in workers: worker.terminate()
            facts["run"] = {"cpus": os.cpu_count(), "busy workers": len(workers), "load before": load, "load after": os.getloadavg(),
                            "seconds": round(time.monotonic() - STARTED), "anr": "ANR time" in adb("shell", "dumpsys", "activity", "lastanr", check=False)}
            (OUT / f"{SUITE}.json").write_text(json.dumps({"suite": SUITE, "facts": facts, "problems": problems, "build": json.loads((BUILT / "build.json").read_text()), "rows": rows}) + "\n")
            text = report(); (OUT / f"{SUITE}.md").write_text(text); print(text)


supervisor = Supervisor(sdk=sdk_root(), output_dir=OUT / "emulator", port=5554)
try:
    supervisor.start()
    supervisor.run_checks()
finally:
    supervisor.stop()
if problems or not rows:
    raise SystemExit("see the recorded problems")
