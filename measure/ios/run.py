"""Throwaway iOS measurement driver (macOS runner). Modes: startup | fixture | app."""
import argparse, base64, hashlib, json, os, pathlib, plistlib, queue, random, shutil, subprocess, sys, threading, time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
ARM_FILE = "/tmp/ashnazg-m-arm"


def sh(*a, **k):
    return subprocess.run(a, check=True, capture_output=True, text=True, **k).stdout


def host_state():
    return {"load": os.getloadavg(), "t": time.time()}


class Session:
    def __init__(self, binary, args, env):
        self.t0 = time.time()
        self.events = [("spawn", self.t0)]
        self.ops, self.err, self.udid, self.work = queue.Queue(), [], None, None
        self.p = subprocess.Popen([binary, "mcp", *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env={**os.environ, "RUST_LOG": "info", "NO_COLOR": "1",
                                                              "TEST_RUNNER_ASHNAZG_M_ARM_FILE": ARM_FILE, **env})
        self.out = queue.Queue()
        self.done = False
        self.id = 0
        threading.Thread(target=self._out, daemon=True).start()
        threading.Thread(target=self._err, daemon=True).start()

    def _out(self):
        for line in self.p.stdout:
            self.out.put(json.loads(line))
        self.out.put(None)

    def _err(self):
        for raw in self.p.stderr:
            line = raw.decode("utf-8", "replace").rstrip()
            if line.startswith("M-OP "):
                self.ops.put(json.loads(line[5:]))
            elif line.startswith("M-MARK "):
                _, name, at = line.split()
                self.events.append((name, float(at)))
            else:
                self.err.append(line)
                if "-session {" in line:
                    d = json.loads(line[line.index("-session {") + 9:])
                    self.udid, self.work = d["simulator"]["udid"], d["workDir"]
                    self.events.append(("xcodebuild-spawned", time.time()))
                    threading.Thread(target=self._tail, daemon=True).start()
                    threading.Thread(target=self._boot, daemon=True).start()

    def _boot(self):
        plist = pathlib.Path.home() / f"Library/Developer/CoreSimulator/Devices/{self.udid}/device.plist"
        last = None
        while not self.done:
            try:
                state = plistlib.loads(plist.read_bytes()).get("state")
                if state != last:
                    self.events.append((f"device-state-{state}", time.time()))
                    last = state
            except Exception:
                pass
            time.sleep(0.5)

    def _tail(self):
        self.log = []
        with open(self.work + "/xcodebuild.log", errors="replace") as f:
            while not self.done:
                line = f.readline()
                if not line:
                    time.sleep(0.05)
                    continue
                self.log.append((round(time.time() - self.t0, 2), line.rstrip()[:600]))

    def request(self, method, params, timeout=900):
        self.id += 1
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.id, "method": method, "params": params}).encode() + b"\n")
        self.p.stdin.flush()
        while True:
            m = self.out.get(timeout=timeout)
            if m is None:
                time.sleep(1)
                print("SERVER STDERR", "\n".join(self.err)[-6000:], flush=True)
                raise RuntimeError("server closed stdout")
            if m.get("id") == self.id:
                return m

    def start(self):
        r = self.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                        "clientInfo": {"name": "measure", "version": "1"}})
        assert "result" in r, r
        self.events.append(("initialized", time.time()))
        self.p.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        self.p.stdin.flush()

    def call(self, name, args, arm=""):
        pathlib.Path(ARM_FILE).write_text(arm)
        while not self.ops.empty():
            self.ops.get()
        t = time.perf_counter()
        r = self.request("tools/call", {"name": name, "arguments": args}, 300)
        ms = (time.perf_counter() - t) * 1e3
        try:
            op = self.ops.get(timeout=0 if os.environ.get("NO_PROBES") else 2)
        except queue.Empty:
            op = {}
        ok = "result" in r and not r["result"].get("isError")
        return {"tool": name, "args": args, "arm": arm, "ms": ms, "ok": ok, "op": op, "error": None if ok else str(r)[:400]}, r.get("result")

    def close(self):
        self.events.append(("close", time.time()))
        self.p.stdin.close()
        code = self.p.wait(timeout=400)
        self.events.append(("exited", time.time()))
        self.done = True
        return code

    def record(self):
        return {"events": [(n, round(t - self.t0, 2)) for n, t in sorted(self.events, key=lambda e: e[1])],
                "log": [l for l in getattr(self, "log", []) if keep(l[1])], "stderr": self.err[-12:]}


def keep(line):
    return any(k in line for k in ("t = ", "Test ", "** ", "Testing", "error", "Error", "Failed", "Restarting", "CompileSwift ", "SwiftDriver ", "Ld ", "Command line"))


def nodes_of(result):
    c = result["structuredContent"]
    return (c.get("snapshot") or c)["nodes"]


def digest(nodes):
    return hashlib.sha256(json.dumps(nodes, sort_keys=True).encode()).hexdigest()[:16]


def prebuild(out, env=None):
    """What a cached runner build costs once, and the session products it yields."""
    work = pathlib.Path(os.environ["RUNNER_TEMP"]) / "prebuilt"
    shutil.copytree(ROOT / "platform/ios", work / "src")
    sh("xcodegen", "generate", cwd=work / "src")
    t = time.time()
    with open(out / "prebuild.log", "w") as log:
        subprocess.run(["xcodebuild", "build-for-testing", "-project", "AshnazgSimulatorProbe.xcodeproj", "-scheme",
                        "AshnazgSimulatorProbe", "-destination", "generic/platform=iOS Simulator", "ONLY_ACTIVE_ARCH=YES",
                        "ARCHS=arm64", "-derivedDataPath", str(work / "dd")], cwd=work / "src", check=True, stdout=log, stderr=log)
    seconds = time.time() - t
    run = next((work / "dd/Build/Products").glob("*.xctestrun"))
    plist = plistlib.loads(run.read_bytes())
    (out / "xctestrun.json").write_text(json.dumps(plist, indent=1, default=str))
    # Same run without the automatic screen recording.
    for config in plist.get("TestConfigurations", []):
        for target in config["TestTargets"]:
            target["SystemAttachmentLifetime"] = "keepNever"
            target["PreferredScreenCaptureFormat"] = "screenshots"
    for key, value in plist.items():
        if isinstance(value, dict) and "TestBundlePath" in value:
            value["SystemAttachmentLifetime"] = "keepNever"
            value["PreferredScreenCaptureFormat"] = "screenshots"
    quiet = run.with_name("quiet.xctestrun")
    quiet.write_bytes(plistlib.dumps(plist))
    return seconds, str(run), str(quiet)


def template(out):
    """A device that has finished its first boot once, then is shut down."""
    runtimes = [r for r in json.loads(sh("xcrun", "simctl", "list", "-j", "runtimes"))["runtimes"] if r["platform"] == "iOS" and r["isAvailable"]]
    runtime = max(runtimes, key=lambda r: [int(x) for x in r["version"].split(".")])["identifier"]
    t = time.time()
    udid = sh("xcrun", "simctl", "create", "measure-template", "com.apple.CoreSimulator.SimDeviceType.iPhone-17-Pro", runtime).strip()
    sh("xcrun", "simctl", "boot", udid)
    sh("xcrun", "simctl", "bootstatus", udid, "-b")
    booted = time.time() - t
    time.sleep(120)  # let first-boot background work finish
    sh("xcrun", "simctl", "shutdown", udid)
    info = {"booted_s": booted, "total_s": time.time() - t, "disk_kb": int(sh("du", "-sk", str(pathlib.Path.home() / f"Library/Developer/CoreSimulator/Devices/{udid}")).split()[0])}
    print("template", info, flush=True)
    (out / "template.json").write_text(json.dumps(info))
    return udid


def startup(binary, out, arms, rounds):
    seconds, run, quiet = prebuild(out)
    print(f"prebuild {seconds:.1f}s", flush=True)
    (out / "prebuild.json").write_text(json.dumps({"seconds": seconds}))
    envs = {"base": {}, "bootfirst": {"ASHNAZG_M_BOOT_FIRST": "1"},
            "prebuilt": {"ASHNAZG_M_XCTESTRUN": run},
            "prebuilt-boot": {"ASHNAZG_M_XCTESTRUN": run, "ASHNAZG_M_BOOT_FIRST": "1"},
            "prebuilt-boot-quiet": {"ASHNAZG_M_XCTESTRUN": quiet, "ASHNAZG_M_BOOT_FIRST": "1"}}
    clone = template(out)
    envs["clone"] = {"ASHNAZG_M_CLONE": clone}
    envs["prebuilt-clone"] = {"ASHNAZG_M_CLONE": clone, "ASHNAZG_M_XCTESTRUN": run}
    rows = []
    for r in range(rounds):
        order = arms[r % len(arms):] + arms[:r % len(arms)]
        if r == 0:
            order = ["base"] + order  # warm-up, first row, excluded from the comparison
        for arm in order:
            before = host_state()
            row = {"arm": arm, "round": r, "before": before, "calls": []}
            s = Session(binary, ["--ios-fixture"], envs[arm])
            try:
                s.start()
                for name, args in (("ui_snapshot", {}), ("ui_screenshot", {"format": "png"}),
                                   ("ui_act", {"action": "tap", "target": {"testId": "fixture-increment"}}),
                                   ("ui_act", {"action": "type", "target": {"testId": "fixture-input"}, "text": "abc"}),
                                   ("ui_snapshot", {})):
                    c, result = s.call(name, args)
                    if c["ok"] and name != "ui_screenshot":
                        c["digest"] = digest(nodes_of(result))
                    row["calls"].append(c)
                row["result_kb"] = int(sh("du", "-sk", s.work).split()[0])
                row["code"] = s.close()
            except Exception as e:  # keep the failure, it is data
                row["failure"] = repr(e)[:500]
                try:
                    s.p.wait(timeout=400)
                except Exception:
                    s.p.kill()
                s.done = True
                if s.work and os.path.exists(s.work + "/xcodebuild.log"):
                    shutil.copy(s.work + "/xcodebuild.log", out / f"failed-{arm}-{r}.log")
            row.update(s.record())
            row["after"] = host_state()
            rows.append(row)
            ev = dict(reversed(row["events"]))
            print(arm, r, "init", ev.get("initialized"), "exit", ev.get("exited"), row.get("failure"),
                  [round(c["ms"]) for c in row["calls"]], flush=True)
            (out / "startup.json").write_text(json.dumps(rows, indent=1))


def tool_loop(s, out, name, plan, rounds, budget=1e9):
    """plan: (label, tool, args, arms, check). Arms alternate, order flips each round."""
    rows = []
    started = time.time()
    for r in range(rounds):
        if time.time() - started > budget:
            break  # the bridge test ends every session after 900 s
        for label, reset, tool, args, arms in plan:
            for arm in (arms if r % 2 == 0 else arms[::-1]):
                if reset:
                    x, _ = s.call(*reset, arm="poll")
                    if not x["ok"]:
                        print("reset failed", x["error"], flush=True)
                    time.sleep(0.6)
                row, result = s.call(tool, args(r, arm) if callable(args) else args, arm)
                row.update(label=label, round=r)
                if row["ok"] and tool != "ui_screenshot":
                    nodes = nodes_of(result)
                    row["nodes"] = len(nodes)
                    row["digest"] = digest(nodes)
                    if tool == "ui_act":
                        # What a caller sees once everything has finished.
                        time.sleep(1.5)
                        _, later = s.call("ui_snapshot", {})
                        row["final_digest"] = digest(nodes_of(later))
                elif row["ok"]:
                    png = base64.b64decode(result["content"][0]["data"])
                    row["png_bytes"] = len(png)
                    row["png_sha"] = hashlib.sha256(png).hexdigest()[:16]
                rows.append(row)
        (out / f"{name}.json").write_text(json.dumps(rows, indent=1))
        print(name, "round", r, f"{time.time() - s.t0:.0f}s load {os.getloadavg()[0]:.1f}", flush=True)
    return rows


def fixture(binary, out, rounds):
    s = Session(binary, ["--ios-fixture"], {})
    s.start()
    tap = {"action": "tap", "target": {"testId": "fixture-increment"}}
    typ = {"action": "type", "target": {"testId": "fixture-input"}, "text": "abc"}
    try:
        tool_loop(s, out, "fixture", [
            ("snapshot", None, "ui_snapshot", {}, [""]),
            ("screenshot", None, "ui_screenshot", {"format": "png"}, [""]),
            ("tap", None, "ui_act", tap, ["", "poll"]),
        ], rounds)
        # Separate loop: only consecutive types to one field may append.
        tool_loop(s, out, "fixture-type", [("type-append", None, "ui_act", typ, ["", "poll"])], max(3, rounds // 2))
    finally:
        code = s.close()
        (out / "fixture-session.json").write_text(json.dumps({"code": code, **s.record()}, indent=1))


def app(binary, out, rounds):
    from scripts.ios_session_benchmark import app_tree_sha256
    built = sorted((pathlib.Path(os.environ["RUNNER_TEMP"]) / "measure-dd").glob("Build/Products/*/MeasureApp.app"))[0]
    sha = app_tree_sha256(built)
    sha = sha[0] if isinstance(sha, tuple) else sha
    runtimes = [r for r in json.loads(sh("xcrun", "simctl", "list", "-j", "runtimes"))["runtimes"] if r["platform"] == "iOS" and r["isAvailable"]]
    runtime = max(runtimes, key=lambda r: [int(x) for x in r["version"].split(".")])
    device = "com.apple.CoreSimulator.SimDeviceType.iPhone-17-Pro"
    sizes = [20, 200, 1000]
    links = [f"ashmeasure://n/{n}" for n in sizes]
    manifest = out / "manifest.json"
    manifest.write_text(json.dumps({"appPath": str(built), "appSha256": sha, "bundleId": "dev.ashnazg.measure",
                                    "runtime": runtime["identifier"], "deviceType": device,
                                    "readySelector": {"testId": "inc"}, "deepLinks": links}))
    s = Session(binary, ["--ios-app", str(manifest)], {})
    s.start()
    print("session events", [(n, round(t - s.t0)) for n, t in s.events], flush=True)
    try:
        link = lambda n: ("ui_act", {"action": "deep_link", "text": f"ashmeasure://n/{n}"})
        t = lambda i: {"action": "tap", "target": {"testId": i}}
        fast = "poll,prompts,stable"
        both = "poll,prompts"
        n = int(os.environ["SIZE"])
        x, _ = s.call(*link(n))
        print("size", n, x["ok"], x["error"], flush=True)
        plan = [("snapshot", link(n), "ui_snapshot", {}, ["", "prompts"]),
                ("tap", link(n), "ui_act", t("inc"), ["", "poll", fast]),
                ("tap-late", link(n), "ui_act", t("inc-later"), ["", "poll", fast])]
        if n != 20:
            plan += [("type", link(n), "ui_act", {"action": "type", "target": {"testId": "field"}, "text": "hello"}, ["", both]),
                     ("scroll", link(n), "ui_act", {"action": "scroll_to", "direction": "down", "target": {"testId": "below"}}, ["", both])]
        if n == 1000:
            plan = [row for row in plan if row[0] != "tap-late"]
        tool_loop(s, out, f"app-{n}", plan, rounds, 660)
        # A real Springboard alert: both arms must report the same nodes.
        s.call(*link(n))
        asked, _ = s.call("ui_act", t("ask"))
        time.sleep(3)
        seen = []
        for arm in ["", "prompts"] * 3:
            row, result = s.call("ui_snapshot", {}, arm)
            if row["ok"]:
                nodes = nodes_of(result)
                row.update(digest=digest(nodes), nodes=len(nodes), alert=[x["text"] for x in nodes if "Allow" in x["text"]])
            seen.append(row)
        dismissed, _ = s.call("ui_act", {"action": "tap", "target": {"text": "Don\u2019t Allow"}})
        (out / "alert.json").write_text(json.dumps({"asked": asked, "snapshots": seen, "dismissed": dismissed}, indent=1))
    finally:
        code = s.close()
        (out / "app-session.json").write_text(json.dumps({"code": code, **s.record()}, indent=1))


def final(out, kind, rounds):
    """Unmodified commits. One host binary; only the bridge sources differ. Order A B B A."""
    binary = os.environ["HOST"]
    rows, sessions = [], []
    t = lambda i: {"action": "tap", "target": {"testId": i}}
    link = {"action": "deep_link", "text": "ashmeasure://n/200"}
    order = os.environ["ORDER"].split(",")
    for number, arm in enumerate(order):
        env = {"ASHNAZG_IOS_FIXTURE_SOURCE": os.environ[arm.upper() + "_SRC"]}
        s = Session(binary, ["--ios-app", str(app_manifest(out))] if kind == "app" else ["--ios-fixture"], env)
        info = {"arm": arm, "number": number}
        sessions.append(info)
        try:
            s.start()
            began = time.time()
            if kind == "app":
                plan = [("type", {"action": "type", "target": {"testId": "field"}, "text": "hello"}),
                        ("scroll", {"action": "scroll_to", "direction": "down", "target": {"testId": "below"}}),
                        ("tap-control", t("inc")), ("tap-late-control", t("inc-later")), ("deep-link-control", link)]
            else:
                plan = [("tap", t("fixture-increment"))]
            def one(label, act, reset):
                if reset:
                    x, _ = s.call("ui_act", link)
                    if not x["ok"]:
                        rows.append({**x, "label": "reset", "arm": arm, "session": number})
                    time.sleep(0.6)
                row, result = s.call("ui_act", act)
                row.update(label=label, arm=arm, session=number)
                if row["ok"]:
                    row["digest"] = digest(nodes_of(result))
                    time.sleep(1.5)
                    _, later = s.call("ui_snapshot", {})
                    row["final_digest"] = digest(nodes_of(later))
                rows.append(row)
            for r in range(rounds):
                if time.time() - began > 660:
                    break
                for label, act in plan:
                    one(label, act, kind == "app")
            if kind != "app":
                one("type-secure", {"action": "type", "target": {"testId": "fixture-secret"}, "text": "synthetic"}, False)
                for r in range(rounds):
                    if time.time() - began > 720:
                        break
                    one("type-first" if r == 0 else "type-append", {"action": "type", "target": {"testId": "fixture-input"}, "text": "abc"}, False)
        except Exception as e:
            info["failure"] = repr(e)[:300]
        try:
            info["exit"] = s.close()
        except Exception as e:
            info["close_failure"] = repr(e)[:300]
            s.p.kill()
        s.done = True
        info.update(s.record())
        (out / "final.json").write_text(json.dumps({"kind": kind, "rows": rows, "sessions": sessions}, indent=1))
        print(number, arm, info.get("failure"), "exit", info.get("exit"), dict(info["events"]).get("initialized"), len(rows), flush=True)


def app_manifest(out):
    from scripts.ios_session_benchmark import app_tree_sha256
    built = sorted((pathlib.Path(os.environ["RUNNER_TEMP"]) / "measure-dd").glob("Build/Products/*/MeasureApp.app"))[0]
    runtimes = [r for r in json.loads(sh("xcrun", "simctl", "list", "-j", "runtimes"))["runtimes"] if r["platform"] == "iOS" and r["isAvailable"]]
    runtime = max(runtimes, key=lambda r: [int(x) for x in r["version"].split(".")])
    path = out / "manifest.json"
    path.write_text(json.dumps({"appPath": str(built), "appSha256": app_tree_sha256(built), "bundleId": "dev.ashnazg.measure",
                                "runtime": runtime["identifier"], "deviceType": "com.apple.CoreSimulator.SimDeviceType.iPhone-17-Pro",
                                "readySelector": {"testId": "inc"}, "deepLinks": ["ashmeasure://n/200"]}))
    return path


def hold(out, rounds):
    """Text that changes just after typing. Arms alternate per call in one session."""
    env = {"ASHNAZG_IOS_FIXTURE_SOURCE": str(ROOT / "platform/ios")}
    s = Session(os.environ["HOST"], ["--ios-app", str(app_manifest(out))], env)
    link = {"action": "deep_link", "text": "ashmeasure://n/200"}
    holds = os.environ["HOLDS"].split(",")
    late = ["base", "exists"] + [f"snap,hold={h}" for h in holds]
    plan = [("field", ["base", "exists", "snap"] + late[2:])] + [
        (f, late) for f in ["fmt-100", "fmt-300", "fmt-800", "caps-100", "echo-100", "echo-300", "echo-800"]]
    rows = []
    s.start()
    began = time.time()
    try:
        for r in range(rounds):
            for field, arms in plan:
                shift = r % len(arms)
                for arm in arms[shift:] + arms[:shift]:
                    if time.time() - began > 75 * 60:
                        return
                    x, _ = s.call("ui_act", link, "exists")
                    time.sleep(0.6)
                    row, result = s.call("ui_act", {"action": "type", "target": {"testId": field}, "text": "hello"}, arm)
                    time.sleep(1.5)
                    _, later = s.call("ui_snapshot", {}, "exists")
                    seen = lambda q: [n.get("value") or n.get("text") for n in nodes_of(q) if n.get("testId") in (field, "echo")]
                    row.update(label=field, round=r, reset=x["ok"], final=seen(later), final_digest=digest(nodes_of(later)))
                    if row["ok"]:
                        row.update(reply=seen(result), digest=digest(nodes_of(result)))
                    rows.append(row)
                    print(r, field, arm, round(row["ms"]), row.get("reply"), row["final"], (row["error"] or "")[-90:], flush=True)
                    (out / "hold.json").write_text(json.dumps(rows, indent=1))
    finally:
        s.close()


def opens(out):
    """Open and close a real --ios-app session with unmodified base and fix binaries."""
    rows = []
    for number, arm in enumerate(os.environ["ORDER"].split(",")):
        env = {"ASHNAZG_IOS_FIXTURE_SOURCE": os.environ[arm.upper() + "_SRC"]}
        s = Session(os.environ[arm.upper() + "_BIN"], ["--ios-app", str(app_manifest(out))], env)
        row = {"arm": arm, "number": number}
        rows.append(row)
        try:
            s.start()
            x, _ = s.call("ui_snapshot", {})
            row.update(opened=True, snapshot=x["ok"])
        except BaseException as e:
            row.update(opened=False, failure=repr(e)[:500], err=s.err[-12:])
        try:
            row["exit"] = s.close()
        except Exception as e:
            row["close_failure"] = repr(e)[:200]
            s.p.kill()
        s.done = True
        row["left_booted"] = sh("xcrun", "simctl", "list", "devices").count("(Booted)")
        try:
            row.update(s.record())
        except Exception as e:
            row["record"] = repr(e)
        (out / "opens.json").write_text(json.dumps(rows, indent=1))
        print({k: v for k, v in row.items() if k not in ("log", "stderr")}, flush=True)


def idle(out, kind):
    """In use for 17 minutes, then left alone for 16.5. Unmodified base and fix binaries."""
    result = {}
    for arm in os.environ["ORDER"].split(","):
        env = {"ASHNAZG_IOS_FIXTURE_SOURCE": os.environ[arm.upper() + "_SRC"]}
        s = Session(os.environ[arm.upper() + "_BIN"], ["--ios-fixture"], env)
        log = result[arm] = {"calls": []}
        exists = lambda: s.udid in sh("xcrun", "simctl", "list", "devices")
        try:
            s.start()
            began = time.time()
            while time.time() - began < 17 * 60:
                row, _ = s.call("ui_snapshot", {})
                log["calls"].append((round(time.time() - began), row["ok"], row["error"]))
                if not row["ok"]:
                    break
                time.sleep(60)
            log["simulator_after_use"] = exists()
            if row["ok"]:
                last = time.time()
                time.sleep(14 * 60)
                log["simulator_14_min_idle"] = exists()
                while exists() and time.time() - last < 17.5 * 60:
                    time.sleep(5)
                log["released_after_s"] = None if exists() else round(time.time() - last)
                late, _ = s.call("ui_snapshot", {})
                log["late_request"] = (late["ok"], late["error"], round(late["ms"]))
            log["exit"] = s.close()
            log["simulator_at_end"] = exists()
        except Exception as e:
            log["failure"] = repr(e)[:400]
            s.p.kill()
        s.done = True
        log.update(s.record())
        (out / "idle.json").write_text(json.dumps(result, indent=1))
        print(arm, {k: v for k, v in log.items() if k not in ("log", "stderr", "events")}, flush=True)


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("mode"); a.add_argument("--binary", default=""); a.add_argument("--out", required=True)
    a.add_argument("--rounds", type=int, default=3); a.add_argument("--arms", default="")
    a = a.parse_args()
    out = pathlib.Path(a.out); out.mkdir(parents=True, exist_ok=True)
    if a.mode == "final":
        final(out, os.environ["KIND"], a.rounds)
    elif a.mode == "hold":
        hold(out, a.rounds)
    elif a.mode == "opens":
        opens(out)
    elif a.mode == "idle":
        idle(out, "")
    elif a.mode == "startup":
        startup(a.binary, out, a.arms.split(","), a.rounds)
    else:
        {"fixture": fixture, "app": app}[a.mode](a.binary, out, a.rounds)
