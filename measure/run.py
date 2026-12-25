"""Compare PNG screenshots before and after on one hosted emulator. Records samples; never asserts a timing.
usage: run.py idle|load|lab      Environment: APK_DIR, OUT_DIR"""
import base64, hashlib, io, json, multiprocessing, os, random, re, secrets, socket, statistics, subprocess, sys, time, traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILT, OUT = (Path(os.environ[k]).resolve() for k in ("APK_DIR", "OUT_DIR"))
sys.path.insert(0, str(ROOT))
from scripts.ci_emulator import EmulatorSupervisor, sdk_root

SUITE, SERIAL, TREE = sys.argv[1], "emulator-5554", "dev.ashnazg.bigtree"
ADB = str(sdk_root() / "platform-tools" / "adb")
AGENTS = sorted(p.stem for p in BUILT.glob("*.apk") if re.fullmatch(r"(base|fix|json|lab)[dn]", p.stem))
ARMS = [a for a in AGENTS if not a.startswith("lab")]
BUDGET, STARTED = 2700, time.monotonic()
rows, problems, facts = [], [], {}


def adb(*args, check=True, timeout=180):
    return subprocess.run([ADB, "-s", SERIAL, *args], check=check, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=timeout).stdout


def shell(command, **kw):
    return adb("shell", command, **kw)


class Agent:
    """A new agent process and a new host process in front of it."""
    def __init__(self, name):
        self.package, self.token, self.n = "dev.ashnazg." + name, secrets.token_urlsafe(24), 0
        for _ in range(100):
            if not shell("pidof " + " ".join("dev.ashnazg." + a for a in AGENTS) + "; true").strip(): break
            time.sleep(0.1)
        self.port = int(adb("forward", "tcp:0", "tcp:7777").strip())
        self.log = open(OUT / "instrument.log", "ab")
        self.p = subprocess.Popen([ADB, "-s", SERIAL, "shell", f"am instrument -w -e token {self.token} {self.package}/dev.ashnazg.agent.AgentInstrumentation"],
                                  stdin=subprocess.DEVNULL, stdout=self.log, stderr=subprocess.STDOUT)
        end = time.monotonic() + 60
        while True:
            try: self.rpc("ping"); break
            except Exception as error:
                if time.monotonic() > end: self.close(); raise RuntimeError(f"agent not ready: {error}")
                time.sleep(0.05)
        self.host = subprocess.Popen([str(BUILT / "ashnazg-base"), "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=1 << 20,
                                     env=dict(os.environ, ASHNAZG_TOKEN=self.token, ASHNAZG_AGENT_ADDR=f"127.0.0.1:{self.port}", ANDROID_SERIAL=SERIAL, ASHNAZG_ADB=ADB))
        self.request("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "measure", "version": "1"}})
        self.host.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')

    def rpc(self, method, params=None, timeout=600):
        with socket.create_connection(("127.0.0.1", self.port), timeout=timeout) as sock:
            sock.sendall(json.dumps({"jsonrpc": "2.0", "id": 'x","result":{"data":"', "token": self.token, "method": method, "params": params or {}}).encode() + b"\n")
            line = sock.makefile("rb").readline()
        reply = json.loads(line)
        if "result" not in reply: raise RuntimeError(str(reply)[:300])
        assert reply["id"] == 'x","result":{"data":"'
        return reply["result"]

    def request(self, method, params):
        self.n += 1
        wire = json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}).encode() + b"\n"
        began = time.perf_counter()
        self.host.stdin.write(wire); self.host.stdin.flush()
        line = self.host.stdout.readline()
        self.took = (time.perf_counter() - began) * 1000
        if not line: raise RuntimeError("host closed stdout")
        return line

    def shot(self, arguments):
        reply = json.loads(self.request("tools/call", {"name": "ui_screenshot", "arguments": arguments}))
        if "error" in reply or reply["result"].get("isError"): raise RuntimeError(json.dumps(reply)[:400])
        return self.took, base64.b64decode(next(c["data"] for c in reply["result"]["content"] if c["type"] == "image"))

    def close(self):
        if hasattr(self, "host"): self.host.terminate(); self.host.wait(10)
        shell(f"am force-stop {self.package}", check=False)
        self.p.terminate(); self.p.wait(10); self.log.close()
        adb("forward", "--remove", f"tcp:{self.port}", check=False)


def show(screen):
    shell(f"am start -W -n {TREE}/.FeedActivity --es mode {screen}"); time.sleep(4 if screen == "photo" else 2.5)


CROP = {"crop": {"target": {"text": "Checkout"}, "paddingPx": 24}}
CASES = {"PNG": {"format": "png"}, "PNG with marks": {"format": "png", "somOverlay": True}, "PNG crop with marks": {"format": "png", "somOverlay": True, **CROP},
         "WebP": {"format": "webp"}, "WebP crop with marks": {"format": "webp", "somOverlay": True, **CROP}}


def order(i):
    """Every arm takes every position, and each order also runs backwards."""
    turned = ARMS[i % len(ARMS):] + ARMS[:i % len(ARMS)]
    return turned if i // len(ARMS) % 2 == 0 else turned[::-1]


def compare_suite():
    blocks, each = 2 * len(ARMS), 4
    rng, images = random.Random(5), {}
    for block in range(blocks):
        for arm in order(block):
            if BUDGET - (time.monotonic() - STARTED) < 120: problems.append(f"time budget: stopped in block {block}"); return
            agent = Agent(arm)
            try:
                for screen in ("text", "feed"):
                    show(screen)
                    for i in range(each + 1):
                        names = list(CASES); rng.shuffle(names)
                        if i == 0: names = list(CASES)
                        for case in names:
                            took, image = agent.shot(CASES[case])
                            first = i == 0 and screen == "text" and case == "PNG"
                            if i or first: rows.append({"case": f"{screen}: {case}" + (", first call of a session" if first else ""), "arm": arm, "block": block, "ms": took, "bytes": len(image)})
                            images.setdefault((screen, case), {}).setdefault(arm, {})[hashlib.sha256(image).hexdigest()] = image
            finally: agent.close()
    for i in range(len(ARMS) * (2 if SUITE == "idle" else 0)):
        for arm in order(i):
            if BUDGET - (time.monotonic() - STARTED) < 60: problems.append(f"time budget: stopped first calls at {i}"); break
            agent = Agent(arm)
            try: took, image = agent.shot({"format": "png"}); rows.append({"case": "feed: PNG, first call of a session", "arm": arm, "block": i, "ms": took, "bytes": len(image)})
            finally: agent.close()
    fidelity(images)


def fidelity(images):
    from PIL import Image
    from scripts.map_evidence import _decode
    from scripts.native_cli_acceptance import decode_png
    from scripts.experience.divergence import _png_info
    from scripts.experience.flight_recorder import _png_dimensions
    for (screen, case), arms in images.items():
        look = {}
        for arm, files in arms.items():
            seen = set()
            for image in files.values():
                picture = Image.open(io.BytesIO(image)); picture.load(); seen.add((picture.mode, picture.size, hashlib.sha256(picture.tobytes()).hexdigest()[:16]))
            look[arm] = sorted(map(str, seen)); image = next(iter(files.values()))
            (OUT / "images").mkdir(exist_ok=True)
            (OUT / "images" / re.sub(r"[^a-z0-9]+", "_", f"{screen}-{case}-{arm}".lower())).with_suffix(".png" if "PNG" in case else ".webp").write_bytes(image)
            if "PNG" in case and arm.startswith("fix") and "crop" in case:
                rgb = Image.open(io.BytesIO(image)).convert("RGB"); width, height, rgba = _png_info(image)
                agree = Image.frombytes("RGBA", (width, height), rgba).convert("RGB").tobytes() == rgb.tobytes()
                decode_png(image); _decode(image)
                facts.setdefault("repo PNG readers", {})[f"{screen}: {case} {arm}"] = "same pixels as Pillow" if agree else "DIFFERENT"
        every = {x for v in look.values() for x in v}
        facts.setdefault("decoded pixels", {})[f"{screen}: {case}"] = "identical in every arm and sample" if len(every) == 1 else look


def lab_suite():
    for arm in ("labd", "labn"):
        agent = Agent(arm)
        try:
            show("feed"); result = agent.rpc("lab"); facts[f"selftest {arm}"] = result
            bad = [c for c in result["checks"] + result["limits"] if not c["ok"]]
            if bad: problems.append(f"{arm} selftest: {bad}")
            # A request id that looks like the start of the image, on Android's own JSON classes.
            for kind, start in (("png", b"\x89PNG"), ("webp", b"RIFF")):
                reply = agent.rpc("ui_screenshot", {"format": kind, "somOverlay": True, "trace": True})
                image = base64.b64decode(reply["data"], validate=True)
                facts[f"hostile request id {arm} {kind}"] = {"valid": image.startswith(start), "bytes": len(image), "fields": sorted(reply)}
            for screen in ("text", "feed", "photo"):
                show(screen); agent.rpc("lab", {"rounds": 3})
                for name, data in agent.rpc("lab", {"rounds": 20}).items():
                    rows.extend({"case": f"{screen}: {name}", "arm": arm, "ms": ms, "bytes": data["bytes"]} for ms in data["ms"])
        finally: agent.close()
    # Largest memory of the agent process while it answers five PNG calls, from the kernel's own mark.
    adb("root"); time.sleep(10); adb("wait-for-device"); facts["heap"] = shell("getprop | grep dalvik.vm.heap"); memory = {}
    for i in range(len(ARMS)):
        for arm in order(i):
            for screen in ("feed", "photo") if i % 2 else ("photo", "feed"):
                show(screen); agent = Agent(arm)
                try:
                    pid = shell(f"pidof {agent.package}").strip()
                    read = lambda name: int(re.search(name + r":\s+(\d+)", shell(f"cat /proc/{pid}/status"))[1])
                    agent.rpc("ui_snapshot"); shell(f"echo 5 > /proc/{pid}/clear_refs"); before = read("VmRSS")
                    shell("logcat -c", check=False)
                    try:
                        for n in range(5):
                            agent.shot({"format": "png"})
                            if n == 0: once = read("VmHWM")
                        memory.setdefault(f"{screen} {arm}", []).append([before, once, read("VmHWM")])
                    except RuntimeError as error:
                        log = shell("logcat -d -b main,system,crash,events | grep -iE 'ashnazg|OutOfMemory|lowmemorykiller|am_kill|am_crash|AndroidRuntime|adbd' | tail -60", check=False)
                        facts.setdefault("agent lost during the memory check", []).append({"arm": arm, "screen": screen, "round": i, "call": n + 1, "error": str(error)[:200], "log": log[-5000:]})
                finally: agent.close()
    facts["agent memory KiB [before, peak after 1 call, peak after 5]"] = memory
    facts["agent memory, median rise in MiB after 1 call and after 5"] = {k: [round(statistics.median(x[n] - x[0] for x in v) / 1024, 1) for n in (1, 2)] for k, v in memory.items()}
    facts["agent memory, median peak in MiB after 5"] = {k: round(statistics.median(x[2] for x in v) / 1024, 1) for k, v in memory.items()}


def report():
    out = [f"### {SUITE}", "", "| Case | Arm | n | p50 ms | p90 ms | min to max | image bytes |", "|---|---|---|---|---|---|---|"]
    for case, arm in sorted({(r["case"], r["arm"]) for r in rows}):
        found = [r for r in rows if (r["case"], r["arm"]) == (case, arm)]; ms = sorted(r["ms"] for r in found)
        out.append(f"| {case} | {arm} | {len(ms)} | {statistics.median(ms):.1f} | {ms[round(.9 * (len(ms) - 1))]:.1f} | {ms[0]:.1f} to {ms[-1]:.1f} | {statistics.median(r['bytes'] for r in found):.0f} |")
    return "\n".join(out + ["", "```", json.dumps({"facts": facts, "problems": problems}, indent=1)[:60000], "```", ""])


def spin():
    while True: pass


class Supervisor(EmulatorSupervisor):
    def run_checks(self):
        self.tests_started = True
        os.environ["ANDROID_SERIAL"] = self.serial
        for name in AGENTS + ["bigtree"]: adb("install", "-r", str(BUILT / f"{name}.apk"))
        # A still status bar, so that whole pictures can be compared.
        shell("settings put global sysui_demo_allowed 1")
        for extra in ("enter", "clock -e hhmm 1200", "notifications -e visible false", "battery -e level 100 -e plugged false", "network -e wifi show -e level 4 -e mobile hide"):
            shell("am broadcast -a com.android.systemui.demo -e command " + extra)
        time.sleep(20)
        workers = [multiprocessing.get_context("fork").Process(target=spin, daemon=True) for _ in range(os.cpu_count() if SUITE == "load" else 0)]
        for worker in workers: worker.start()
        load = os.getloadavg()
        try: lab_suite() if SUITE == "lab" else compare_suite()
        except Exception: problems.append(traceback.format_exc()[-3000:]); traceback.print_exc()
        finally:
            for worker in workers: worker.terminate()
            facts["run"] = {"cpus": os.cpu_count(), "busy workers": len(workers), "load before": load, "load after": os.getloadavg(), "seconds": round(time.monotonic() - STARTED)}
            (OUT / f"{SUITE}.json").write_text(json.dumps({"facts": facts, "problems": problems, "build": json.loads((BUILT / "build.json").read_text()), "rows": rows}) + "\n")
            text = report(); (OUT / f"{SUITE}.md").write_text(text); print(text)


OUT.mkdir(parents=True, exist_ok=True)
supervisor = Supervisor(sdk=sdk_root(), output_dir=OUT / "emulator", port=5554)
try: supervisor.start(); supervisor.run_checks()
finally: supervisor.stop()
if problems or not rows: raise SystemExit("see the recorded problems")
