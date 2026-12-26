"""Measure how the agent reads the accessibility tree. Records samples only; it never asserts a timing.

usage: run.py SUITE   (cause | screens | change | flow, with -load, -debuggable or -api34 behind it)
Environment: SOURCE_ROOT, APK_DIR (built files), OUT_DIR.
"""
import base64, json, multiprocessing, os, random, re, secrets, select, socket, statistics, subprocess, sys, time, traceback, zipfile
from pathlib import Path

ROOT = Path(os.environ["SOURCE_ROOT"]).resolve()
BUILT = Path(os.environ["APK_DIR"]).resolve()
OUT = Path(os.environ["OUT_DIR"]).resolve()
sys.path.insert(0, str(ROOT))
from scripts.ci_emulator import EmulatorSupervisor, sdk_root

SUITE = sys.argv[1]
BUDGET = float(os.environ.get("BUDGET_SECONDS", "1620"))
STARTED = time.monotonic()
DEBUGGABLE, MEASURE, SHIPPED, TREE = "dev.ashnazg.agentm", "dev.ashnazg.agentr", "dev.ashnazg.agent", "dev.ashnazg.bigtree"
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
        self.p = subprocess.Popen([str(BUILT / binary), "mcp", "--ui-extensions"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, bufsize=1 << 20)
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
            if not shell("pidof dev.ashnazg.agentm dev.ashnazg.agentr dev.ashnazg.agent dev.ashnazg.agentb dev.ashnazg.agentf; true").strip():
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
        self.counts = {}
        found = self.rpc.call("bench", settings)
        self.counts = {k: v[1] for k, v in found.items()}
        return {k: round(v[0], 3) for k, v in found.items()}

    def close(self):
        if hasattr(self, "rpc"): self.rpc.close()
        shell(f"am force-stop {self.package}", check=False)
        self.p.terminate(); self.p.wait(10)
        adb("forward", "--remove", f"tcp:{self.port}", check=False)
        self.log.close()


def quantile(values, part):
    values = sorted(values)
    return values[min(len(values) - 1, round(part * (len(values) - 1)))]



# ---------------------------------------------------------------- the ways to read a child

ARMS = {"base": 0, "depth": 1, "depth whole": 2, "hybrid whole": 3, "breadth whole": 4, "depth whole + siblings": 5, "depth whole, root first": 6}
FEW = ("base", "depth whole")
COMPOSE, NATIVE_RN = "com.ashnazg.fixture.compose", "com.ashnazg.fixture.reactnative"


class Tree:
    def __init__(self):
        shell(f"am start -W -n {TREE}/.MainActivity"); time.sleep(1.5)
        self.port = int(adb("forward", "tcp:0", "tcp:7801").strip())
        self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=120); self.file = self.sock.makefile("rb")

    def send(self, line):
        self.sock.sendall(line.encode() + b"\n")
        reply = self.file.readline().split()
        if len(reply) != 2 or reply[0] != b"ok": raise RuntimeError("tree app did not answer")
        return int(reply[1])

    def log(self):
        self.sock.sendall(b"log\n")
        return self.file.readline().split()[1].decode()


def binder_sent(pid):
    """Binder calls sent by one process so far, from the kernel's own counters."""
    text = shell("su 0 sh -c 'cat /dev/binderfs/binder_logs/stats || cat /sys/kernel/debug/binder/stats'", check=False)
    block = re.search(r"^proc %d\n(.*?)(?=^proc |\Z)" % pid, text, re.M | re.S)
    if not block: return None
    return sum(int(n) for n in re.findall(r"^\s*BC_TRANSACTION(?:_SG)?: (\d+)", block[1], re.M))


def still(agent, least=2, limit=25):
    """Wait until the same tree is read three times."""
    end, seen = time.monotonic() + limit, []
    while time.monotonic() < end:
        seen.append(agent.rpc.call("bench_dump"))
        if len(seen) > 2 and seen[-1] == seen[-2] == seen[-3] and len(seen[-1]["nodes"]) >= least: return seen[-1]
        time.sleep(0.4)
    raise RuntimeError(f"screen did not come to rest: {[len(s['nodes']) for s in seen][-5:]}")


def differences(a, b):
    left_, right = a["nodes"], b["nodes"]
    return {"visited": [a["visited"], b["visited"]], "nodes": [len(left_), len(right)], "examples": [[x[:200], y[:200]] for x, y in zip(left_, right) if x != y][:3]}


def equal_output(agent, case, arms):
    """Every arm against base on a screen at rest, hidden nodes included. Base is read before and after."""
    for arm in arms:
        agent.bench(strategy=0); before = agent.rpc.call("bench_dump")
        agent.bench(strategy=ARMS[arm]); found = agent.rpc.call("bench_dump")
        agent.bench(strategy=0); after = agent.rpc.call("bench_dump")
        tally = facts.setdefault("same output as base", {}).setdefault(arm, {"same": 0, "screen moved": 0, "different": []})
        if before != after: tally["screen moved"] += 1
        elif found == before: tally["same"] += 1
        else: tally["different"].append({"case": case, **differences(before, found)})


def sample_arms(agent, case, arms, count, tree=None, host=None, also=()):
    pid = int(shell(f"pidof {agent.package}").split()[0])
    calls = {}
    for arm in arms:
        for _ in range(2):
            agent.rpc.call("bench_clear"); agent.bench(strategy=ARMS[arm])
            sent = binder_sent(pid); agent.rpc.raw("ui_snapshot"); now = binder_sent(pid)
            if sent is not None and now is not None: calls.setdefault(arm, []).append(now - sent)
    facts.setdefault("binder calls sent in one uncached snapshot", {})[case] = calls or "unavailable"
    rng = random.Random(count)
    for i in range(count):
        if left() < 60: problems.append(f"time budget: stopped {case} at {i}"); break
        order = list(arms); rng.shuffle(order)
        for arm in order:
            agent.rpc.call("bench_clear"); agent.bench(strategy=ARMS[arm])
            if tree: tree.send("tick 0")
            took, line = agent.rpc.raw("ui_snapshot")
            row = {"case": f"{case}: new screen", "arm": arm, "via": "rpc", "ms": took, "bytes": len(line), "phases": agent.bench()}
            if tree: row["phases"]["app nodes built (count)"] = tree.send("tick 0")
            rows.append(row)
            if host and arm in ("base", "depth whole", "depth whole, root first"):
                agent.rpc.call("bench_clear"); agent.bench()
                took, _, size = host.tool("ui_snapshot", {})
                rows.append({"case": f"{case}: new screen", "arm": arm, "via": "mcp", "ms": took, "bytes": size, "phases": agent.bench()})
                took, _, size = host.tool("ui_snapshot", {})
                rows.append({"case": f"{case}: nothing changed", "arm": arm, "via": "mcp", "ms": took, "bytes": size, "phases": agent.bench()})


def cause_suite():
    agent, tree = Agent(MEASURE), Tree()
    try:
        for mode, sizes in (("cards", (4, 9, 18, 45)), ("scroll", (122, 492, 2440)), ("scrollnoid", (122, 492, 2440)), ("grid", (122, 492, 2440)), ("gridnoid", (122, 492, 2440))):
            for size in sizes:
                tree.send(f"build {mode} {size}"); time.sleep(1 + size / 500)
                agent.bench(strategy=2); nodes = still(agent, limit=120)["visited"]
                case = f"{mode} {nodes} nodes"
                arms = list(ARMS)[:6] if nodes < 3000 else ["base", "depth whole", "depth whole + siblings"]
                equal_output(agent, case, arms[1:])
                sample_arms(agent, case, arms, 20 if nodes < 700 else 8 if nodes < 3000 else 4, tree)
    finally:
        agent.close(); shell(f"am force-stop {TREE}")


SCREENS = {
    "settings home": ("am start -W -S -a android.settings.SETTINGS", 10), "settings network": ("am start -W -S -a android.settings.WIRELESS_SETTINGS", 5),
    "compose lazy feed": (f"am start -W -S -n {COMPOSE}/.MainActivity --ei cards 60 --ez lazy true", 20), "compose 20 cards": (f"am start -W -S -n {COMPOSE}/.MainActivity --ei cards 20", 40),
    "compose 50 cards": (f"am start -W -S -n {COMPOSE}/.MainActivity --ei cards 50", 40), "react native 10 cards": (f"am start -W -S -n {NATIVE_RN}/.MainActivity --ei cards 10", 30),
    "react native 40 cards": (f"am start -W -S -n {NATIVE_RN}/.MainActivity --ei cards 40", 120), "web 10 stories": (f"am start -W -S -n {TREE}/.WebActivity --ei cards 10", 40),
    "web 30 stories": (f"am start -W -S -n {TREE}/.WebActivity --ei cards 30", 120)}


def screens_suite():
    agent = Agent(MEASURE); host = Mcp("ashnazg-base", agent.port, agent.token)
    arms = ["base", "depth", "depth whole", "depth whole + siblings", "depth whole, root first"]
    def one(case, least):
        try:
            nodes = still(agent, least)["visited"]
            equal_output(agent, case, arms[1:]); equal_output(agent, case, arms[1:])
            sample_arms(agent, f"{case}, {nodes} nodes", arms, 20, host=host)
        except RuntimeError as exc: problems.append(f"{case}: {exc}")
    try:
        tree = Tree()
        for count in (4, 9, 18, 45):
            tree.send(f"build cards {count}"); time.sleep(1); one(f"native {count} cards", 20)
        tree.sock.close()
        for name, (command, least) in SCREENS.items():
            shell(command); time.sleep(3); one(name, least)
    finally:
        host.close(); agent.close()


def change_suite():
    agent, tree = Agent(MEASURE), Tree()
    try:
        # Screens that never stop changing. A tick changes every title in one step, so two ticks in one snapshot mean a torn read.
        for mode, size in (("scroll", 30), ("scroll", 122), ("grid", 122)):
            tree.send(f"build {mode} {size}"); time.sleep(1); nodes = still(agent)["visited"]
            for every in (16, 100):
                for i in range(16 if "load" in SUITE else 30):
                    if left() < 420: break
                    for arm in (FEW if i % 2 else FEW[::-1]):
                        agent.bench(strategy=ARMS[arm]); tree.send(f"storm {every} 100000")
                        time.sleep(0.05); agent.rpc.call("bench_clear")
                        took, result, size_ = agent.rpc.full("ui_snapshot", {"includeInvisible": True})
                        phases = agent.bench()
                        dump = agent.rpc.call("bench_dump")
                        texts = [n["text"] for n in result["nodes"]]
                        ticks = {t.split()[1] for t in texts if t.startswith("Changed ")}
                        paths = [n.split("|")[0] for n in dump["nodes"]]
                        items = [t.split()[-1] for t in texts if t.startswith("Changed ")]
                        tree.send("calm"); time.sleep(0.4)
                        # Warm cache against a fresh read by base: anything else is a stale answer.
                        warm = agent.rpc.call("bench_dump", {"clear": False}); agent.bench(strategy=0); fresh = agent.rpc.call("bench_dump")
                        rows.append({"case": f"{mode} {nodes} nodes, changes every {every} ms", "arm": arm, "via": "rpc", "ms": took, "bytes": size_, "phases": {**phases,
                                     "ticks in one snapshot (count)": len(ticks), "torn (0 or 1)": int(len(ticks) > 1), "rows seen twice": len(items) - len(set(items)),
                                     "rows missing": size - len(set(items)), "repeated paths": len(paths) - len(set(paths)), "stale after calm (0 or 1)": int(warm != fresh)}})
                        if warm != fresh: facts.setdefault("stale examples", {}).setdefault(arm, []).append(differences(fresh, warm))
        for key in ("torn (0 or 1)", "rows seen twice", "rows missing", "repeated paths", "stale after calm (0 or 1)"):
            facts.setdefault("snapshots with", {})[key] = {arm: f"{sum(r['phases'][key] > 0 for r in rows if r['arm'] == arm)} of {sum(r['arm'] == arm for r in rows)}" for arm in FEW}
        # A batch travels in one binder message, which has a size limit.
        for chars in (2000, 10000, 15000, 20000, 30000, 60000):
            count = 60
            tree.send(f"text {count} {chars}"); time.sleep(3)
            agent.bench(strategy=0); expected = agent.rpc.call("bench_dump")
            for i in range(4):
                for arm in FEW:
                    if left() < 90: break
                    agent.rpc.call("bench_clear"); agent.bench(strategy=ARMS[arm])
                    took, line = agent.rpc.raw("bench_dump")
                    found = json.loads(line).get("result", {"nodes": [], "visited": 0})
                    rows.append({"case": f"{count} texts of {chars} characters", "arm": arm, "via": "rpc", "ms": took, "bytes": len(line), "phases": {**agent.bench(), "missing nodes": len(expected["nodes"]) - len(found["nodes"]), "same as base (0 or 1)": int(found == expected)}})
    finally:
        agent.close(); shell(f"am force-stop {TREE}")


def flow_suite():
    """Open a screen, read it, change it, go back, wait: the real tool calls through the real host."""
    agent = Agent(DEBUGGABLE if "debuggable" in SUITE else MEASURE); host = Mcp("ashnazg-base", agent.port, agent.token)
    tree = Tree()
    seen = lambda text: {"condition": "visible", "target": {"text": text}, "timeoutMs": 5000}
    steps = [("tap to open, expect", "ui_act", {"action": "tap", "target": {"text": "Open 0"}, "expect": {"visible": {"text": "Detail header"}, "timeoutMs": 5000}}), ("snapshot", "ui_snapshot", {}),
             ("tap that changes one text", "ui_act", {"action": "tap", "target": {"text": "Like 0"}}), ("back", "ui_act", {"action": "back"}),
             ("wait visible", "ui_wait", seen("Main header")), ("deep link", "ui_act", {"action": "deep_link", "text": "bigtree://detail"}), ("back again", "ui_act", {"action": "back"})]
    try:
        for cards in (9, 18, 45):
            tree.send(f"build cards {cards}"); time.sleep(1); nodes = still(agent)["visited"]
            for i in range(21):
                if left() < 60: problems.append(f"time budget: stopped {cards} at {i}"); break
                for arm in (FEW if i % 2 else FEW[::-1]):
                    agent.bench(strategy=ARMS[arm]); total, walks, reads = 0, 0, 0
                    for name, tool, arguments in steps:
                        took, reply, size = host.tool(tool, arguments)
                        phases = agent.bench(); counts = agent.counts
                        content = reply["structuredContent"]
                        read = phases.get("walk", 0) + phases.get("navigation walk", 0)
                        phases["tree walks (count)"] = counts.get("walk", 0) + counts.get("navigation walk", 0); phases["all walks"] = read
                        phases["settled (0 or 1)"] = int(content.get("settled", True)); phases["matched (0 or 1)"] = int((content.get("postcondition") or content).get("matched", True))
                        total += took; walks += phases["tree walks (count)"]; reads += read
                        if i: rows.append({"case": f"{nodes} nodes: {name}", "arm": arm, "via": "mcp", "ms": took, "bytes": size, "phases": phases})
                    if i: rows.append({"case": f"{nodes} nodes: whole flow of {len(steps)} calls", "arm": arm, "via": "mcp", "ms": total, "phases": {"all walks": reads, "tree walks (count)": walks}})
    finally:
        host.close(); agent.close(); shell(f"am force-stop {TREE}")


# ---------------------------------------------------------------- navigation

NAV = {"base": 0, "abort": 16, "abort + window first": 48, "paced": 64, "both ends": 128, "no reads for 400 ms": 256}
CHOICES = ("base", "abort")  # the first run compared all of them


def navigate(agent, tree, arm, case, action, host=None, after=False):
    """One navigation. Times come from one clock: the agent's samples and the app's own notes."""
    agent.rpc.call("bench_nav"); agent.bench(flags=NAV[arm])
    if host:
        took, reply, size = host.tool("ui_act", action); result = reply["structuredContent"]
    else:
        took, result, size = agent.rpc.full("ui_act", action)
    phases, samples = agent.bench(), agent.rpc.call("bench_nav")["nav"]
    row = {"case": case, "arm": arm, "via": "mcp" if host else "rpc", "ms": took, "bytes": size, "samples": samples}
    if after:
        first = agent.rpc.call("bench_dump"); time.sleep(0.8)
        phases["screen changed within 0.8 s of the reply (0 or 1)"] = int(first != agent.rpc.call("bench_dump"))
    elif case.split(": ")[-1].startswith(("silent", "slow")): time.sleep(0.9 if "load" in SUITE else 0.5)
    marks = [m.rsplit(":", 1) for m in tree.log().split(",") if ":" in m]
    row["marks"] = marks = [[name, int(at)] for name, at in marks]
    sent = next((s[1] for s in samples if s[0] == "dispatch"), None)
    walks = [s for s in samples if s[0] not in ("before", "dispatch")]
    done = next((s[2] for s in samples if s[0] == "accepted"), None)
    phases.update({"settled (0 or 1)": int(result["settled"]), "reads (count)": len(walks), "reading": sum(s[2] - s[1] for s in walks)})
    phases["thrown away: moving"] = sum(s[2] - s[1] for s in walks if s[0] == "moving")
    if sent:
        for name, at in marks:
            if at >= sent and "app: " + name not in phases: phases["app: " + name] = at - sent
        if done:
            phases["dispatch to accepted"] = done - sent
            earlier = [at for name, at in marks if sent <= at <= done]
            if earlier:
                phases["truly still at accept"] = done - max(earlier)
                phases["still under 500 (0 or 1)"] = int(done - max(earlier) < 500)
    row["phases"] = phases; rows.append(row)
    return row


def shuffled(rounds, arms, seed=7):
    rng = random.Random(seed)
    for i in range(rounds):
        order = list(arms); rng.shuffle(order)
        yield i, order


BACK, OPEN = {"action": "back"}, {"action": "deep_link", "text": "bigtree://detail"}


def nav_suite():
    agent = Agent(MEASURE); host = Mcp("ashnazg-base", agent.port, agent.token); tree = Tree()
    sizes = (45,) if SUITE.startswith("navbig") else (9, 18) if "load" in SUITE else (9, 18, 45)
    share = left() / len(sizes)
    try:
        for n, cards in enumerate(sizes):
            tree.send(f"build cards {cards}"); time.sleep(1); nodes = still(agent)["visited"]
            for i, order in shuffled(41, CHOICES):
                if left() < max(60, share * (len(sizes) - 1 - n)): facts.setdefault("rounds", {})[nodes] = i - 1; break
                for arm in order:
                    a = navigate(agent, tree, arm, f"{nodes} nodes: deep link", OPEN, host); b = navigate(agent, tree, arm, f"{nodes} nodes: back", BACK, host)
                    if not i: rows.remove(a); rows.remove(b)
    finally:
        host.close(); agent.close(); shell(f"am force-stop {TREE}")


def truth_suite():
    """Changes that send no event, at random moments after the new screen is drawn."""
    agent, tree, rng = Agent(MEASURE), Tree(), random.Random(SUITE)
    try:
        tree.send("build cards 18"); time.sleep(1); still(agent)
        for i, order in shuffled(100, CHOICES, SUITE):
            # Changes fall anywhere from the first drawing to about the usual reply.
            last = 2600 if "load" in SUITE else 900
            plans = {"silent change once": (rng.randrange(0, last), -1, -1)}
            for back in (30, 100, 250): plans[f"silent there and back in {back} ms"] = (rng.randrange(0, last), back, -1)
            for name, plan in plans.items():
                for arm in order:
                    if left() < 60: facts["rounds"] = i; return
                    tree.send("plan %d %d %d" % plan)
                    navigate(agent, tree, arm, name, OPEN)
                    agent.rpc.call("ui_act", BACK); tree.log()
    finally:
        agent.close(); shell(f"am force-stop {TREE}")


def kinds_suite():
    for key in ("window_animation_scale", "transition_animation_scale", "animator_duration_scale"): shell(f"settings put global {key} 1")
    shell("settings put secure show_ime_with_hard_keyboard 1")
    agent, tree = Agent(MEASURE), Tree()
    try:
        tree.send("build cards 18"); time.sleep(1); still(agent)
        for i, order in shuffled(40, CHOICES, 5):
            for kind in ("detail", "dialog", "ime", "route", "web", "compose", "react native"):
                for arm in order:
                    if left() < 90: facts["rounds"] = i; return
                    if kind in ("dialog", "ime", "route"):
                        tree.send(kind); time.sleep(1.5); tree.log()
                        navigate(agent, tree, arm, f"animations on, {kind}: back", BACK, after=True)
                        if kind == "ime": tree.send("build cards 18"); time.sleep(0.5)
                        continue
                    link = {"detail": "bigtree://detail", "web": "bigtree://web", "compose": "composefeed://20", "react native": "rnfeed://10"}[kind]
                    package = {"compose": COMPOSE, "react native": NATIVE_RN}.get(kind)
                    # Only the first start of another app is cold. Later ones open a new screen in a running process.
                    for name, action in (("deep link", {"action": "deep_link", "text": link}), ("back", BACK)):
                        case = f"animations on, {kind}: {name}"
                        try: navigate(agent, tree, arm, case if i or not package else case + ", first start", action, after=True)
                        except RuntimeError as exc: facts.setdefault("tool errors", []).append([case, arm, str(exc)[:200]])
                    if package:
                        shell(f"am start -W -n {TREE}/.MainActivity"); time.sleep(0.5); tree.log()
    finally:
        agent.close(); shell(f"am force-stop {TREE}")


def ship_suite():
    """The agent of main against the agent of the fix, both exactly as built for users apart from the package name."""
    tree = Tree()
    try:
        for i, order in shuffled(40, ("dev.ashnazg.agentb", "dev.ashnazg.agentf")):
            for package in order:
                if left() < 90: facts["rounds"] = i; return
                agent = Agent(package); host = Mcp("ashnazg-base", agent.port, agent.token)
                try:
                    for cards, nodes in ((9, 107), (45, 503)):
                        tree.send(f"build cards {cards}"); time.sleep(1.5); host.tool("ui_snapshot", {})
                        for turn in range(3):
                            for name, action in (("deep link", OPEN), ("back", BACK)):
                                took, reply, size = host.tool("ui_act", action)
                                if turn: rows.append({"case": f"{nodes} nodes: {name}", "arm": "base" if package[-1] == "b" else "fix", "via": "mcp", "ms": took, "bytes": size,
                                                      "phases": {"settled (0 or 1)": int(reply["structuredContent"]["settled"])}})
                finally: host.close(); agent.close()
    finally: shell(f"am force-stop {TREE}")


# ---------------------------------------------------------------- report

def report():
    out = [f"### {SUITE}", "", "| Case | Arm | Via | n | p50 ms | p90 ms | min to max | reply bytes p50 | phases p50 (ms) |", "|---|---|---|---|---|---|---|---|---|"]
    for key in dict.fromkeys((r["case"], r["arm"], r["via"]) for r in rows):
        found = [r for r in rows if (r["case"], r["arm"], r["via"]) == key]
        ms = [r["ms"] for r in found]
        names = dict.fromkeys(name for r in found for name in {**r.get("phases", {}), **{"@" + k: 0 for k in r.get("device", {})}})
        value = lambda r, n: r.get("device", {}).get(n[1:]) if n[0] == "@" else r.get("phases", {}).get(n)
        phases = ", ".join(f"{n} {statistics.median([value(r, n) for r in found if value(r, n) is not None]):.1f}" if "(0 or 1)" not in n else f"{n} {sum(value(r, n) or 0 for r in found)} of {sum(value(r, n) is not None for r in found)}" for n in names)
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
        for name in ("agentb", "agentf", "agentm", "agentr", "bigtree", "compose", "reactnative"):
            adb("install", "-r", str(BUILT / f"{name}.apk"))
        time.sleep(20)  # late boot work
        workers = []
        if "load" in SUITE:
            workers = [multiprocessing.get_context("fork").Process(target=spin, daemon=True) for _ in range(os.cpu_count())]
            for worker in workers: worker.start()
        load = os.getloadavg()
        try:
            {"cause": cause_suite, "screens": screens_suite, "change": change_suite, "flow": flow_suite, "nav": nav_suite, "navbig": nav_suite, "truth": truth_suite, "truthb": truth_suite, "ship": ship_suite, "kinds": kinds_suite}[SUITE.split("-")[0]]()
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
