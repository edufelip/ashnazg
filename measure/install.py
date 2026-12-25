"""Measure `app_install` on one CI emulator, base against fix. Records samples only; it never asserts a timing.

usage: install.py (small | large | small-load | large-load | faults-base | faults-fix)
Environment: SOURCE_ROOT, APK_DIR (built files), OUT_DIR.
"""
import json, multiprocessing, os, random, signal, statistics, subprocess, sys, time, traceback, zipfile
from pathlib import Path

ROOT = Path(os.environ["SOURCE_ROOT"]).resolve()
BUILT = Path(os.environ["APK_DIR"]).resolve()
OUT = Path(os.environ["OUT_DIR"]).resolve()
sys.path.insert(0, str(ROOT))
from scripts.ci_emulator import EmulatorSupervisor, sdk_root

SUITE = sys.argv[1]
BUDGET = 1500
STARTED = time.monotonic()
SERIAL, PACKAGE = "emulator-5554", "dev.ashnazg.fixture"
ADB = str(sdk_root() / "platform-tools" / "adb")
rows, problems, facts = [], [], {}


def adb(*args, check=True, timeout=180):
    return subprocess.run([ADB, "-s", SERIAL, *args], check=check, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=timeout).stdout


def ms_since(t):
    return (time.perf_counter() - t) * 1000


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



def cpu_ms(pid):
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return (int(fields[11]) + int(fields[12])) * 1000 / os.sysconf("SC_CLK_TCK")


def compare(size, count):
    """Alternating arms on one emulator: base first in even rounds, fix first in odd ones."""
    apk = make_apks()[size]
    hosts = {arm: Mcp(f"ashnazg-{arm}", 9, "unused") for arm in ("base", "fix")}
    adb("uninstall", PACKAGE, check=False); adb("install", apk)
    replies, before = {}, {}
    try:
        for i in range(count + 1):  # round 0 warms up and is not recorded
            if time.monotonic() - STARTED > BUDGET: problems.append(f"time budget: stopped at {i}"); break
            if i == 1: before = {arm: cpu_ms(host.p.pid) for arm, host in hosts.items()}
            for arm in (("base", "fix"), ("fix", "base"))[i % 2]:
                took, result, _ = hosts[arm].tool("app_install", {"path": apk, "launch": True})
                replies.setdefault(arm, set()).add(json.dumps(result["structuredContent"], sort_keys=True))
                if i: rows.append({"case": f"{size}: install and launch", "arm": arm, "round": i, "ms": took})
        facts["host CPU ms per install"] = {arm: (cpu_ms(host.p.pid) - before[arm]) / i for arm, host in hosts.items()}
        facts["replies"] = {arm: sorted(found) for arm, found in replies.items()}
        if size == "small":
            for i in range(count // 2):
                for arm in (("base", "fix"), ("fix", "base"))[i % 2]:
                    rows.append({"case": "small: install only", "arm": arm, "round": i, "ms": hosts[arm].tool("app_install", {"path": apk})[0]})
    finally:
        for host in hosts.values(): host.close()


def faults(arm, supervisor):
    """What the caller sees and which adb commands run, with a logging adb in between."""
    apks = make_apks()
    broken = Path(apks["small"]).with_name("broken.apk"); broken.write_bytes(b"not an apk")
    log, wrapper = OUT / "adb.log", OUT / "adb-logged"
    wrapper.write_text(f'#!/bin/sh\necho "$3 $4 $5 $6" >> {log}\n{ADB} "$@"\ncode=$?\necho "  exit $code" >> {log}\nexit $code\n'); wrapper.chmod(0o755)
    host = Mcp(f"ashnazg-{arm}", 9, "unused", adb_path=str(wrapper))
    adb("uninstall", PACKAGE, check=False)

    def attempt(name, arguments, during=None):
        log.write_text(""); t = time.perf_counter()
        host.n += 1
        host.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": host.n, "method": "tools/call", "params": {"name": "app_install", "arguments": arguments}}).encode() + b"\n"); host.p.stdin.flush()
        if during: during()
        line = host.p.stdout.readline().decode()
        facts[name] = {"reply": line.replace(str(broken), "<apk>").strip()[-300:], "seconds": round(time.perf_counter() - t, 1), "adb": log.read_text().split("\n")[:-1]}

    attempt("install and launch", {"path": apks["small"], "launch": True})
    attempt("broken APK", {"path": str(broken)})
    attempt("broken APK, launch", {"path": str(broken), "launch": True, "package": PACKAGE})
    attempt("launch a package that is not there", {"path": apks["small"], "launch": True, "package": "com.example.missing"})

    def cancel():
        time.sleep(.4)
        host.p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": host.n, "reason": "test"}}).encode() + b"\n")
        time.sleep(12)  # long enough for whatever is still running
        host.n += 1
        host.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": host.n, "method": "ping"}).encode() + b"\n"); host.p.stdin.flush()
    attempt("cancelled after 0.4 s", {"path": apks["100 MB"], "launch": True}, cancel)
    facts["cancelled after 0.4 s"]["first reply"] = facts["cancelled after 0.4 s"]["reply"]
    while f'"id":{host.n}' not in facts["cancelled after 0.4 s"]["reply"]:
        facts["cancelled after 0.4 s"]["reply"] = host.p.stdout.readline().decode().strip()[-300:]
        facts["cancelled after 0.4 s"]["also replied"] = True

    def vanish():
        time.sleep(.12)
        os.killpg(supervisor.process.pid, signal.SIGKILL)
    attempt("emulator killed after 0.12 s", {"path": apks["100 MB"], "launch": True}, vanish)
    host.close()


def summary():
    out, pick = [f"### {SUITE}", ""], random.Random(1)
    for case in dict.fromkeys(r["case"] for r in rows):
        ms = {arm: {r["round"]: r["ms"] for r in rows if r["case"] == case and r["arm"] == arm} for arm in ("base", "fix")}
        for arm, found in ms.items():
            values = sorted(found.values())
            out.append(f"- {case}, {arm}: n={len(values)} p50 {statistics.median(values):.0f} p90 {statistics.quantiles(values, n=10, method='inclusive')[-1]:.0f} mean {statistics.mean(values):.0f} range {values[0]:.0f}-{values[-1]:.0f} ms")
        gaps = [ms["base"][i] - ms["fix"][i] for i in ms["base"] if i in ms["fix"]]
        means = sorted(statistics.mean(pick.choices(gaps, k=len(gaps))) for _ in range(10000))
        out.append(f"- {case}: mean saving {statistics.mean(gaps):.0f} ms, 95% [{means[250]:.0f}, {means[9749]:.0f}] (paired by round)")
    return "\n".join(out + ["", "```", json.dumps({"facts": facts, "problems": problems}, indent=1), "```", ""])


def spin():
    while True: pass


class Supervisor(EmulatorSupervisor):
    def run_checks(self):
        self.tests_started = True
        os.environ["ANDROID_SERIAL"] = self.serial
        OUT.mkdir(parents=True, exist_ok=True)
        time.sleep(20)  # late boot work
        workers = []
        if SUITE.endswith("load"):
            workers = [multiprocessing.get_context("fork").Process(target=spin, daemon=True) for _ in range(os.cpu_count())]
            for worker in workers: worker.start()
        load = os.getloadavg()
        try:
            if SUITE.startswith("faults"): faults(SUITE.split("-")[1], self)
            else: compare(*{"small": ("small", 80), "large": ("100 MB", 60)}[SUITE.split("-")[0]])
        except Exception:
            problems.append(traceback.format_exc()[-3000:]); traceback.print_exc()
        finally:
            for worker in workers: worker.terminate()
            facts["run"] = {"cpus": os.cpu_count(), "busy workers": len(workers), "load before": load, "load after": os.getloadavg(), "seconds": round(time.monotonic() - STARTED)}
            (OUT / f"{SUITE}.json").write_text(json.dumps({"suite": SUITE, "facts": facts, "problems": problems, "build": json.loads((BUILT / "build.json").read_text()), "rows": rows}) + "\n")
            text = summary(); (OUT / f"{SUITE}.md").write_text(text); print(text)


supervisor = Supervisor(sdk=sdk_root(), output_dir=OUT / "emulator", port=5554)
try:
    supervisor.start()
    supervisor.run_checks()
finally:
    supervisor.stop()
if problems:
    raise SystemExit("see the recorded problems")
