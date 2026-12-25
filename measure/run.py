"""Measure performance leads on one CI emulator. Records samples only; it never asserts a timing.

usage: run.py SUITE   (logs | install | install-load | snapshot-grid | snapshot-scroll | screenshot | startup)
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
MEASURE, PLAIN, SHIPPED, TREE = "dev.ashnazg.agentm", "dev.ashnazg.agentr", "dev.ashnazg.agent", "dev.ashnazg.bigtree"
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
            if not shell("pidof dev.ashnazg.agentm dev.ashnazg.agentr dev.ashnazg.agent; true").strip():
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


# ---------------------------------------------------------------- logs

ODD_TAGS = ["plain", "My Tag", "a/b", "I/x", "x:", "x::", "I", "", " ", "sp ", "a\u00a0b", "\u00a0lead", "a\u2003b", "caf\u00e9", "\u65e5\u672c",
            ".*", "[", "(", "a+b", "\\s+", "tab\there", "vt\u000bx", "ff\u000cx", "fs\u001cx", "nel\u0085x"]
FILTERS = ["", " ", "sh", "SH", "sh:", "sh ", " sh", "s h", ".*", "s.", "[", "(", "*", "\\s+", "^sh$", "(?i)SH", "a|b", "Rare", "Rare.Tag", "plain", "My", "My Tag", "a/b", "b", "x",
           "I/x", "x:", "x::", "I", "a", "a\u00a0b", "a\u2003b", "caf\u00e9", "\u65e5\u672c", "\u0000", "\u00a0", "\ud83d\ude00", "z" * 10000]


def quote(text):
    return "'" + text.replace("'", "'\\''") + "'"


def fill(lines, width):
    """`lines` numbered log lines with tag sh, with 20 lines of tag Rare spread through them."""
    part = max(1, lines // 20)
    script = ("j=0; while [ $j -lt 20 ]; do logwrapper sh -c 'i=0; while [ $i -lt %d ]; do echo \"line $1 $i $2\"; i=$((i+1)); done' x $j %s >/dev/null; log -t Rare \"rare $j\"; j=$((j+1)); done"
              % (part, "x" * width))
    shell(script)
    time.sleep(1.5)


def logs_suite():
    cases = {"no filter": {}, "matches none": {"tagFilter": "Nope"}, "matches 20 lines": {"tagFilter": "Rare"}, "matches almost all": {"tagFilter": "sh"},
             "matches almost all, last moment only": {"tagFilter": "sh", "sinceMs": None}}
    # The first filtered call of a session runs cold code, which is what an occasional caller gets.
    for session in range(10):
        arm = ("base", "fix")[(session + session // 2) % 2]
        agent = Agent(MEASURE)
        try:
            fill(2100, 90)
            agent.bench(flags=0 if arm == "base" else 8)
            for i in range(4):
                took, result, size = agent.rpc.full("app_logs", {"tagFilter": "Rare"})
                rows.append({"case": f"call {i + 1} of a new session, full buffer, matches 20 lines", "arm": arm, "via": "rpc", "ms": took,
                             "lines": len(result["lines"]), "bytes": size, "phases": agent.bench()})
        finally:
            agent.close()
    agent = Agent(MEASURE)
    host = Mcp("ashnazg-base", agent.port, agent.token)
    compared, unequal, moving = 0, [], 0
    try:
        for buffer, lines, width, count in (("small buffer", 60, 90, 40), ("full buffer, short lines", 2100, 90, 40), ("full buffer, 3,000-character lines", 2100, 3000, 20)):
            shell("logcat -c"); fill(lines, width)
            held = agent.rpc.call("app_logs")["lines"]
            facts[buffer] = {"lines": len(held), "characters": sum(map(len, held))}
            cases["matches almost all, last moment only"]["sinceMs"] = int(float(shell("echo $EPOCHREALTIME")) * 1000)
            for i in range(count + 8):
                for case, params in cases.items():
                    for arm in (("base", "fix") if i % 2 else ("fix", "base")):
                        agent.bench(flags=0 if arm == "base" else 8)
                        took, result, size = agent.rpc.full("app_logs", params)
                        phases = agent.bench()
                        mcp, _, mcp_size = host.tool("app_logs", params)
                        if i >= 8:
                            rows.append({"case": f"{buffer}: {case}", "arm": arm, "via": "rpc", "ms": took, "lines": len(result["lines"]), "bytes": size, "phases": phases})
                            rows.append({"case": f"{buffer}: {case}", "arm": arm, "via": "mcp", "ms": mcp, "bytes": mcp_size, "phases": agent.bench()})
            if buffer.startswith("full buffer, short"):
                for i in range(40):
                    for name, params in (("ping", {}), ("ui_snapshot", {})):
                        rows.append({"case": f"reference: {name}", "arm": "base", "via": "rpc", "ms": agent.rpc.raw(name, params)[0]})
                    rows.append({"case": "reference: ui_snapshot", "arm": "base", "via": "mcp", "ms": host.tool("ui_snapshot", {})[0]})
        # Same results: unusual tags in the buffer, unusual filters, and wrong types.
        shell("logcat -c")
        for tag in ODD_TAGS:
            for level in "vdiwe":
                shell(f"log -p {level} -t {quote(tag)} 'message for the tag'", check=False)
        time.sleep(1)
        held = agent.rpc.call("app_logs")["lines"]
        facts["odd tags in the buffer"] = sorted({line[33:60] for line in held if "message for the tag" in line})
        for name in FILTERS + [5, None, True, [], {"a": 1}]:
            seen = []
            for flags in (0, 8, 0):
                agent.bench(flags=flags)
                seen.append(json.loads(agent.rpc.raw("app_logs", {"tagFilter": name})[1]))
            for s in seen: s.pop("id")
            if seen[0] != seen[2]: moving += 1; continue
            compared += 1
            if seen[0] != seen[1]:
                unequal.append({"filter": name, "base": str(seen[0])[:400], "fix": str(seen[1])[:400]})
            facts.setdefault("lines matched by filter", {})[str(name)[:20]] = len(seen[0].get("result", {}).get("lines", [])) if "result" in seen[0] else seen[0]["error"]["message"]
        # Generated lines, parsed on the device by both versions.
        rng = random.Random(10)
        alphabet = [" ", "  ", "\t", "\u000b", "\u000c", "\r", "\u001c", "\u001f", "\u0000", "\u0085", "\u00a0", "\u2003", "\u3000", "\u2028", "/", ":", "I", "E", "W/", "X", "tag", "1234", "1794749001.125", "\u00e9"]
        different, checked = [], 0
        plain = [" ", "  ", "\t", "\r", "\u000c", "/", ":", "I", "E", "W/", "X", "tag", "1234", "1794749001.125", "\u00e9"]
        for name, choose in (("ASCII", plain), ("control and Unicode spaces", alphabet)):
            different, checked = [], 0
            for _ in range(20):
                batch = ["".join(rng.choice(choose) for _ in range(rng.randint(0, 16))) for _ in range(1000)]
                reply = agent.rpc.call("bench_tags", {"lines": batch})
                checked += reply["checked"]; different += reply["different"]
            facts[f"generated lines, {name}"] = {"checked": checked, "different": len(different), "examples": different[:8]}
        real = agent.rpc.call("bench_tags", {"lines": held})
        facts["real lines with odd tags"] = {"checked": real["checked"], "different": len(real["different"]), "examples": real["different"][:12]}
    finally:
        facts["filter comparison"] = {"equal": compared - len(unequal), "different": unequal, "skipped because the buffer moved": moving}
        host.close(); agent.close()


# ---------------------------------------------------------------- app_install

def make_apks():
    work = Path(os.environ["RUNNER_TEMP"]) / "apks"; work.mkdir(exist_ok=True)
    tools = sdk_root() / "build-tools" / "35.0.0"
    key = work / "key.ks"
    subprocess.run(["keytool", "-genkeypair", "-keystore", str(key), "-storepass", "android", "-keypass", "android", "-alias", "k", "-dname", "CN=bench",
                    "-keyalg", "RSA", "-validity", "100"], check=True, capture_output=True)
    made = {}
    for name, megabytes in (("small", 0), ("100 MB", 100)):
        raw, out = work / "raw.apk", work / f"app{megabytes}.apk"
        with zipfile.ZipFile(BUILT / "fixture.apk") as source, zipfile.ZipFile(raw, "w") as target:
            for entry in source.infolist():
                if not entry.filename.startswith("META-INF/"):
                    target.writestr(entry.filename, source.read(entry), compress_type=entry.compress_type)
            for i in range(megabytes // 25):
                target.writestr(f"assets/pad{i}.bin", os.urandom(25 << 20), compress_type=0)
        subprocess.run([str(tools / "zipalign"), "-f", "-p", "4", str(raw), str(out)], check=True)
        subprocess.run([str(tools / "apksigner"), "sign", "--ks", str(key), "--ks-pass", "pass:android", str(out)], check=True)
        raw.unlink(); made[name] = str(out); facts[f"{name} APK bytes"] = out.stat().st_size
    return made


def direct_install(apk):
    """The same adb commands with a blocking wait: the floor, split by step."""
    package, steps, began = "dev.ashnazg.fixture", {}, time.perf_counter()
    def run(name, *command):
        t = time.perf_counter()
        subprocess.run(command, check=True, stdin=subprocess.DEVNULL, capture_output=True)
        steps[name] = round(ms_since(t), 2)
    aapt = sorted((sdk_root() / "build-tools").glob("*/aapt"))[-1]
    run("aapt", str(aapt), "dump", "badging", apk)
    run("adb install", ADB, "-s", SERIAL, "install", "-r", apk)
    intent = ["--brief", "-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER", "-p", package]
    run("query-activities", ADB, "-s", SERIAL, "shell", "cmd", "package", "query-activities", *intent)
    run("resolve-activity", ADB, "-s", SERIAL, "shell", "cmd", "package", "resolve-activity", *intent)
    run("am start -W", ADB, "-s", SERIAL, "shell", "am", "start", "-W", "-n", package + "/.MainActivity")
    return ms_since(began), steps


def install_suite():
    apks = make_apks()
    arms = ["base", "poll", "direct"]
    hosts = {arm: Mcp(f"ashnazg-{arm}", 9, "unused") for arm in arms[:2]}
    replies = {}
    try:
        for size, count in (("small", 40 if SUITE.endswith("load") else 60), ("100 MB", 12 if SUITE.endswith("load") else 24)):
            adb("uninstall", "dev.ashnazg.fixture", check=False)
            adb("install", apks[size])
            for i in range(count + 1):
                if left() < 60: problems.append(f"time budget: stopped {size} at {i}"); break
                order = arms[i % 3:] + arms[:i % 3]
                if i % 6 >= 3: order = order[::-1]
                for arm in order:
                    row = {"case": f"{size}: install and launch", "arm": arm, "round": i, "via": "mcp"}
                    if arm == "direct":
                        row["ms"], row["phases"] = direct_install(apks[size]); row["via"] = "adb"
                    else:
                        row["ms"], result, _ = hosts[arm].tool("app_install", {"path": apks[size], "launch": True})
                        replies.setdefault(arm, set()).add(json.dumps(result["structuredContent"], sort_keys=True))
                    if i: rows.append(row)
                if size == "small" and i % 2 == 0:
                    for arm in [a for a in order if a in ("base", "poll")]:
                        took = hosts[arm].tool("app_install", {"path": apks[size]})[0]
                        if i: rows.append({"case": f"{size}: install only", "arm": arm, "round": i, "via": "mcp", "ms": took})
        facts["replies by arm"] = {arm: sorted(found) for arm, found in replies.items()}
        # Failures must still fail in the same way.
        broken = Path(apks["small"]).with_name("broken.apk"); broken.write_bytes(b"not an apk")
        for arm in arms[:2]:
            for launch in (False, True):
                try: outcome = str(hosts[arm].tool("app_install", {"path": str(broken), "launch": launch}))
                except RuntimeError as exc: outcome = str(exc)
                facts.setdefault("broken APK", {})[f"{arm}, launch {launch}"] = outcome.replace(str(broken), "<apk>")[-220:]
    finally:
        for host in hosts.values(): host.close()


# ---------------------------------------------------------------- snapshot size

class Tree:
    def __init__(self):
        shell(f"am start -W -n {TREE}/.MainActivity"); time.sleep(1.5)
        self.port = int(adb("forward", "tcp:0", "tcp:7801").strip())
        self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=120); self.file = self.sock.makefile("rb")

    def send(self, line):
        self.sock.sendall(line.encode() + b"\n")
        if self.file.readline() != b"ok\n": raise RuntimeError("tree app did not answer")


def snapshot_suite(mode):
    agent, tree = Agent(MEASURE), None
    host = Mcp("ashnazg-base", agent.port, agent.token)
    sizes = {50: 11, 500: 122, 2000: 492, 10000: 2440}
    try:
        tree = Tree()
        for nodes, count in sizes.items():
            tree.send(f"build {mode} {count}"); time.sleep(1 + nodes / 2000); tree.send("tick 0")
            for _ in range(6): agent.rpc.raw("ui_snapshot")
            agent.bench()
            samples = 25 if nodes < 10000 else 20
            for i in range(samples):
                if left() < 90: problems.append(f"time budget: stopped {nodes} nodes at {i}"); break
                plan = [("nothing changed", 0, "rpc"), ("nothing changed", 0, "mcp"), ("all titles changed", 0, "mcp"),
                        ("new screen (cache empty)", 0, "rpc"), ("new screen (cache empty)", 0, "mcp"), ("new screen (cache empty)", 1, "rpc")]
                for case, flags, via in (plan if i % 2 else plan[::-1]):
                    if case.startswith("new"): agent.rpc.call("bench_clear")
                    if case.startswith("all"): tree.send("tick 100000"); time.sleep(0.25); tree.send("tick 0")
                    agent.bench(flags=flags)
                    if via == "rpc":
                        took, line = agent.rpc.raw("ui_snapshot"); size = len(line); result = json.loads(line)["result"]
                    else:
                        took, reply, size = host.tool("ui_snapshot", {}); result = reply["structuredContent"]
                    rows.append({"case": f"{nodes} nodes: {case}", "arm": "prefetch" if flags else "base", "via": via, "ms": took, "bytes": size,
                                 "nodes": len(result["nodes"]), "truncated": result["truncated"], "phases": agent.bench()})
                rows.append({"case": "reference: ping", "arm": "base", "via": "rpc", "ms": agent.rpc.raw("ping")[0]}); agent.bench()
        host.close(); agent.close()
        # Control: the shipped agent without timers.
        agent = Agent(SHIPPED); host = Mcp("ashnazg-base", agent.port, agent.token)
        tree.sock.close(); tree = Tree()
        for nodes in (500, 2000):
            tree.send(f"build {mode} {sizes[nodes]}"); time.sleep(2); tree.send("tick 0")
            for i in range(26):
                took, reply, size = host.tool("ui_snapshot", {})
                if i >= 6: rows.append({"case": f"{nodes} nodes: nothing changed", "arm": "shipped agent, no timers", "via": "mcp", "ms": took, "bytes": size, "nodes": len(reply["structuredContent"]["nodes"])})
    finally:
        host.close(); agent.close(); shell(f"am force-stop {TREE}")


def scale_suite():
    """How the cost of an uncached walk grows, and how much of it is a few slow child reads."""
    agent, tree = Agent(MEASURE), Tree()
    try:
        for mode in ("scroll", "grid"):
            for nodes in (500, 1000, 2000, 4000, 6000, 8000, 10000):
                tree.send(f"build {mode} {nodes * 61 // 250}"); time.sleep(1 + nodes / 2000); tree.send("tick 0")
                for i in range(10):
                    agent.rpc.call("bench_clear"); agent.bench()
                    took, line = agent.rpc.raw("ui_snapshot")
                    rows.append({"case": f"{mode}, {nodes} nodes: new screen (cache empty)", "arm": "base", "via": "rpc", "ms": took, "bytes": len(line), "phases": agent.bench()})
    finally:
        agent.close(); shell(f"am force-stop {TREE}")


# ---------------------------------------------------------------- screenshot

def screenshot_suite():
    crop = {"crop": {"target": {"text": "Checkout"}, "paddingPx": 24}, "somOverlay": True}
    variants = {  # name: (request, agent settings, also through the host)
        "webp": ({"format": "webp"}, {}, True), "webp, spliced JSON": ({"format": "webp"}, {"splice": True}, True),
        "jpeg 82": ({"format": "webp"}, {"enc": "jpeg:82"}, False), "jpeg 90": ({"format": "webp"}, {"enc": "jpeg:90"}, False),
        "png": ({"format": "png"}, {}, True), "png, fast 1 thread": ({"format": "png"}, {"enc": "pngfast:1:2:1"}, True),
        "png, fast 4 threads": ({"format": "png"}, {"enc": "pngfast:1:2:4"}, True),
        "webp crop with marks": ({"format": "webp", **crop}, {}, True), "webp crop with marks, crop first": ({"format": "webp", **crop}, {"cropFirst": True}, True),
        "png crop with marks": ({"format": "png", **crop}, {}, False), "png crop with marks, crop first": ({"format": "png", **crop}, {"cropFirst": True}, False)}
    plain = {"enc": "base", "splice": False, "cropFirst": False}
    (OUT / "images").mkdir(parents=True, exist_ok=True)
    agent = Agent(MEASURE); host = Mcp("ashnazg-base", agent.port, agent.token)
    rng = random.Random(4)
    try:
        for screen in ("text", "feed", "photo"):
            shell(f"am start -W -n {TREE}/.FeedActivity --es mode {screen}"); time.sleep(4)
            facts[f"{screen} nodes"] = [n["text"][:40] for n in agent.rpc.call("ui_snapshot")["nodes"]][-4:]
            for i in range(22):
                if left() < 60: problems.append(f"time budget: stopped {screen} at {i}"); break
                names = list(variants); rng.shuffle(names)
                for name in names:
                    request, settings, through_host = variants[name]
                    agent.bench(**{**plain, **settings})
                    took, line = agent.rpc.raw("ui_screenshot", request)
                    reply = json.loads(line)
                    if "error" in reply: raise RuntimeError(f"{name}: {reply['error']}")
                    image = base64.b64decode(reply["result"]["data"])
                    row = {"case": f"{screen}: {name}", "arm": "base" if not settings else "prototype", "via": "rpc", "ms": took, "bytes": len(line), "image_bytes": len(image), "phases": agent.bench()}
                    if i >= 2: rows.append(row)
                    if i in (2, 21): (OUT / "images" / f"{screen}-{re.sub('[^a-z0-9]+', '_', name)}-{i}.{'jpg' if image[:2] == bytes([255, 216]) else request['format']}").write_bytes(image)
                    if through_host:
                        took, _, size = host.tool("ui_screenshot", request)
                        if i >= 2: rows.append({**row, "via": "mcp", "ms": took, "bytes": size, "phases": agent.bench()})
    finally:
        host.close(); agent.close(); shell(f"am force-stop {TREE}")


# ---------------------------------------------------------------- debuggable build or not

def debuggable_suite():
    """The same timed agent source, built debuggable (as shipped) and not debuggable. Blocks alternate."""
    plain = {"enc": "base", "splice": False, "cropFirst": False, "flags": 0}
    shots = {"screenshot webp": ("webp", {}), "screenshot png": ("png", {}), "screenshot png, fast 1 thread + spliced JSON": ("png", {"enc": "pngfast:1:2:1", "splice": True}),
             "screenshot webp, spliced JSON": ("webp", {"splice": True})}
    tree = None
    try:
        for block in range(8):
            if left() < 150: problems.append(f"time budget: stopped at block {block}"); break
            for package in ((MEASURE, PLAIN) if block % 2 == 0 else (PLAIN, MEASURE)):
                arm = "debuggable" if package == MEASURE else "not debuggable"
                agent = Agent(package, poll=0.02)
                host = Mcp("ashnazg-base", agent.port, agent.token)
                def sample(case, name, arguments, settings=None, keep=True):
                    agent.bench(**{**plain, **(settings or {})})
                    took, reply, size = host.tool(name, arguments)
                    if keep: rows.append({"case": case, "arm": arm, "via": "mcp", "block": block, "ms": took, "bytes": size, "phases": agent.bench()})
                    return reply
                try:
                    rows.append({"case": "agent start: instrument to first ping", "arm": arm, "via": "adb", "ms": agent.marks["instrument to ping"]})
                    if tree: tree.sock.close()
                    tree = Tree()
                    for nodes in (50, 500):
                        tree.send(f"build grid {nodes * 61 // 250}"); time.sleep(1); tree.send("tick 0")
                        sample(f"first snapshots of a session, {nodes} nodes", "ui_snapshot", {})
                        for i in range(9):
                            sample(f"{nodes} nodes: nothing changed", "ui_snapshot", {}, keep=i >= 3)
                            agent.rpc.call("bench_clear")
                            sample(f"{nodes} nodes: new screen (cache empty)", "ui_snapshot", {}, keep=i >= 3)
                    fill(2100, 90)
                    for i in range(8):
                        for case, filters in (("logs, no filter", {}), ("logs, filter matches 20 lines", {"tagFilter": "Rare"})):
                            sample(case, "app_logs", filters, keep=i >= 2)
                            sample(case + ", new tag parser", "app_logs", filters, {"flags": 8}, keep=i >= 2 and bool(filters))
                    for screen in ("text", "feed"):
                        shell(f"am start -W -n {TREE}/.FeedActivity --es mode {screen}"); time.sleep(3)
                        for i in range(5):
                            for case, (kind, settings) in shots.items():
                                sample(f"{screen}: {case}", "ui_screenshot", {"format": kind}, settings, keep=i >= 1)
                        for i in range(3):
                            sample(f"{screen}: tap", "ui_act", {"action": "tap", "target": {"text": "Checkout"}}, keep=i >= 1)
                finally:
                    host.close(); agent.close()
    finally:
        shell(f"am force-stop {TREE}")


# ---------------------------------------------------------------- startup

def device_points(log_text, package):
    """Device-clock moments of the last agent start, in ms after the shell command began."""
    began = float(re.findall(r"DEVICE_START ([\d.]+)", log_text)[-1])
    text = shell("logcat -d -v epoch -b main,system,events")
    points = {}
    for line in text.splitlines():
        stamp = re.match(r"\s*([\d.]+)\s", line)
        if not stamp or float(stamp[1]) < began: continue
        at = round((float(stamp[1]) - began) * 1000, 1)
        if "am_proc_start" in line and package + "," in line: points.setdefault("process start asked", at)
        if "am_proc_bound" in line and package + "," in line: points.setdefault("process attached", at)
        if "listening on loopback" in line: points["listening"] = at
    return points


def startup_suite():
    shell("am start -W -n dev.ashnazg.fixture/.MainActivity")
    states = ["agent installed", "agent reinstalled first", "agent not installed"]
    for i in range(11):
        if left() < 60: problems.append(f"time budget: stopped at {i}"); break
        for state in states[i % 3:] + states[:i % 3]:
            shell(f"am force-stop {SHIPPED}")
            if state == "agent not installed": adb("uninstall", SHIPPED)
            shell("logcat -c -b main,system,events"); time.sleep(1)
            phases, began = {}, time.perf_counter()
            if state != "agent installed":
                t = time.perf_counter(); adb("install", "-r", str(BUILT / "agent.apk")); phases["adb install"] = ms_since(t)
            agent = Agent(SHIPPED, poll=0.02)
            try:
                phases.update(agent.marks)
                host_began = time.perf_counter()
                host = Mcp("ashnazg-base", agent.port, agent.token)
                try:
                    phases.update(host.times)
                    phases["first ui_snapshot"], first, _ = host.tool("ui_snapshot", {})
                    total, host_total = ms_since(began), ms_since(host_began)
                    if not first["structuredContent"]["nodes"]: raise RuntimeError("empty first snapshot")
                    second = host.tool("ui_snapshot", {})[0]
                finally: host.close()
                # The host alone, against an agent that is already warm.
                t = time.perf_counter(); host = Mcp("ashnazg-base", agent.port, agent.token)
                try: warm = host.times; warm["first ui_snapshot"] = host.tool("ui_snapshot", {})[0]; warm_total = ms_since(t)
                finally: host.close()
                agent.log.flush(); agent.log.seek(0)
                points = device_points(agent.log.read().decode("utf-8", "replace"), SHIPPED)
            finally: agent.close()
            if i:
                rows.append({"case": f"{state}: everything to the first result", "arm": "base", "via": "mcp", "ms": total, "phases": phases, "device": points})
                rows.append({"case": f"{state}: ashnazg launch to the first result", "arm": "base", "via": "mcp", "ms": host_total})
                rows.append({"case": "ashnazg launch to the first result, agent already used", "arm": "base", "via": "mcp", "ms": warm_total, "phases": warm})
                rows.append({"case": "second ui_snapshot", "arm": "base", "via": "mcp", "ms": second})
        for name, command in (("process spawn: true", ["true"]), ("process spawn: ashnazg --version", [str(BUILT / "ashnazg-base"), "--version"]), ("process spawn: adb shell true", [ADB, "-s", SERIAL, "shell", "true"])):
            for _ in range(3):
                t = time.perf_counter(); subprocess.run(command, check=True, capture_output=True); rows.append({"case": name, "arm": "base", "via": "-", "ms": ms_since(t)})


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
        for name in ("agentm", "agentr", "agent", "bigtree", "fixture"):
            adb("install", "-r", str(BUILT / f"{name}.apk"))
        time.sleep(20)  # late boot work
        workers = []
        if SUITE.endswith("load"):
            workers = [multiprocessing.get_context("fork").Process(target=spin, daemon=True) for _ in range(os.cpu_count())]
            for worker in workers: worker.start()
        load = os.getloadavg()
        try:
            {"logs": logs_suite, "install": install_suite, "install-load": install_suite, "screenshot": screenshot_suite, "startup": startup_suite, "snapshot-scale": scale_suite, "debuggable": debuggable_suite, "debuggable-load": debuggable_suite,
             "snapshot-grid": lambda: snapshot_suite("grid"), "snapshot-scroll": lambda: snapshot_suite("scroll")}[SUITE]()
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
