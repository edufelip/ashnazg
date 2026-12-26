"""Split every UI action into phases and compare prototypes on one CI emulator. Records samples; asserts nothing.

usage: run.py SUITE   (native-idle | native-load | compose-idle | compose-load | rn-idle | rn-load | debuggable | flow)
Environment: SOURCE_ROOT, APK_DIR, OUT_DIR, ASHNAZG_BIN.
"""
import json, multiprocessing, os, re, statistics, subprocess, sys, time, traceback
from pathlib import Path

ROOT = Path(os.environ["SOURCE_ROOT"]).resolve()
APKS = Path(os.environ["APK_DIR"]).resolve()
OUT = Path(os.environ["OUT_DIR"]).resolve()
sys.path.insert(0, str(ROOT))
from scripts.benchmark import McpProcess
from scripts.ci_emulator import EmulatorSupervisor, sdk_root
from scripts.harness import DeviceHarness
from scripts.integration import RpcClient, RpcFailure

SUITE = sys.argv[1]
AGENT = "dev.ashnazg.agentx"
BUDGET = float(os.environ.get("BUDGET_SECONDS", "1560"))
STARTED = time.monotonic()
APPS = {"native": ("dev.ashnazg.actprobe", "dev.ashnazg.actprobe.ProbeActivity", "actnative", "probe"),
        "compose": ("com.ashnazg.fixture.compose", "com.ashnazg.fixture.compose.MainActivity", "actcompose", "compose"),
        "rn": ("com.ashnazg.fixture.reactnative", "com.ashnazg.fixture.reactnative.MainActivity", "actrn", "reactnative")}
PACE, UPQUIET, PRECISE, SWIPE_PACE, SWIPE_STOP, SCROLL_QUIET, ASYNC_DOWN, ASYNC_UP, POLL, FRESH = (1 << i for i in range(10))
SAFE = PACE | PRECISE | SWIPE_STOP | SCROLL_QUIET
ARMS = {  # flags, tap hold, long hold
    "base": (0, 80, 800), "pace": (PACE, 80, 800), "precise": (PRECISE, 80, 800), "pace+precise": (PACE | PRECISE, 80, 800),
    "quiet from up": (UPQUIET, 80, 800), "async down": (ASYNC_DOWN, 80, 800), "async up": (ASYNC_UP, 80, 800),
    "hold 40": (PACE | PRECISE, 40, 800), "hold 0": (PACE | PRECISE, 0, 800),
    "swipe pace": (SWIPE_PACE, 80, 800), "swipe pace+stop": (SWIPE_STOP, 80, 800), "scroll quiet": (SCROLL_QUIET, 80, 800),
    "poll": (POLL, 80, 800), "fresh": (FRESH, 80, 800), "all safe": (SAFE, 80, 800), "long 650": (0, 80, 650), "long 500": (0, 80, 500)}
rows, problems, sections = [], [], []
STATUS = re.compile(r"p=(-?\d+) s=(-?\d+) d=(-?\d+) l=(-?\d+) row=(-?\d+) depth=(-?\d+)")
NAMES = ("plain", "single", "double", "long", "row", "depth")


def status(value):
    m = STATUS.search(json.dumps(value))
    return dict(zip(NAMES, map(int, m.groups()))) if m else None


class Harness(DeviceHarness):
    def shell(self, *args, check=True):
        return self.adb_cmd("shell", *args, timeout=90, check=check).stdout

    def connect(self):
        self.open_forward()
        self.instrumentation = subprocess.Popen(
            [self.adb, "-s", self.serial, "shell", "am", "instrument", "-w", "-e", "token", self.token,
             f"{AGENT}/dev.ashnazg.agent.AgentInstrumentation"],
            stdin=subprocess.DEVNULL, stdout=self.instrument_log, stderr=subprocess.STDOUT)
        deadline, error = time.monotonic() + 60, None
        while time.monotonic() < deadline:
            try:
                client = RpcClient(self.token, timeout=30, local_port=self.local_port)
                client.call("ping"); client.call("ui_snapshot", {})
                return client
            except Exception as exc:
                error = exc; time.sleep(0.3)
        raise RuntimeError(f"agent not ready: {error}")

    def stop(self):
        self.adb_cmd("shell", "am", "force-stop", AGENT, check=False)
        self.cleanup()


class Lab:
    def __init__(self, harness, client, app, env):
        self.h, self.c, self.app, self.env = harness, client, app, env
        self.package, self.activity, self.scheme, _ = APPS[app]

    def link(self, query):
        return f"{self.scheme}://home?{query}"

    def open(self, query="reset=1"):
        self.h.shell("am", "force-stop", self.package)
        self.h.shell("am", "start", "-W", "-n", f"{self.package}/{self.activity}", "-a", "android.intent.action.VIEW", "-d", f"'{self.link(query)}'")
        end = time.monotonic() + 40
        while time.monotonic() < end:
            try:
                if status(self.look()): break
            except RpcFailure: pass
            time.sleep(0.3)
        else: raise RuntimeError("test screen did not appear")
        time.sleep(1.5)
        self.go("base", "warm up", {"action": "tap", "target": {"testId": "plain"}}, keep=False)
        time.sleep(0.4)

    def look(self):
        return self.c.call("ui_snapshot", {})

    def state(self):
        return status(self.look())

    def row(self, n):
        return {"text": f"Row {n}"} if self.app == "native" else {"testId": f"row-{n}"}

    def set(self, arm):
        flags, hold, long_hold = ARMS[arm]
        return self.c.call("bench", {"flags": flags, "hold": hold, "longHold": long_hold})

    def go(self, arm, case, params, method="ui_act", keep=True):
        self.set(arm)
        began = time.perf_counter()
        try: result, error = self.c.call(method, params), None
        except RpcFailure as exc: result, error = {}, str(exc)[:200]
        took = (time.perf_counter() - began) * 1000
        row = {"env": self.env, "app": self.app, "case": case, "arm": arm, "ms": round(took, 2), "settled": result.get("settled", result.get("matched")),
               "error": error, "seen": status(result), "marks": self.c.call("bench", {})["marks"]}
        if keep: rows.append(row)
        return row

    def expect(self, row, before, change, wait):
        """Compare the app's counters after a pause with the one change that this action should cause."""
        time.sleep(wait)
        after = self.state()
        want = dict(before, **change)
        row["before"], row["after"], row["want"] = before, after, want
        row["ok"] = after == want
        row["stale"] = row["seen"] is not None and row["ok"] and row["seen"] != want
        return after or before


def turn(arms, i):
    order = arms[i % len(arms):] + arms[:i % len(arms)]
    return order[::-1] if (i // len(arms)) % 2 else order


def section(name, seconds=0):
    def wrap(function):
        def run(lab, *args, **kw):
            if BUDGET - (time.monotonic() - STARTED) < 40:
                problems.append(f"time budget: skipped {lab.env} {lab.app} {name}"); return
            began = time.monotonic()
            try: function(lab, *args, **kw)
            except Exception as exc:
                problems.append(f"{lab.env} {lab.app} {name}: {type(exc).__name__}: {str(exc)[:300]}"); traceback.print_exc()
            sections.append((lab.env, lab.app, name, round(time.monotonic() - began), os.getloadavg()[0]))
        return run
    return wrap


@section("plain taps")
def plain_taps(lab, arms, n, slow=0):
    lab.open(f"reset=1&slow={slow}")
    now = lab.state()
    case = "tap a button" if not slow else f"tap, click handler busy {slow} ms"
    for i in range(n):
        for arm in turn(arms, i):
            row = lab.go(arm, case, {"action": "tap", "target": {"testId": "plain"}})
            now = lab.expect(row, now, {"plain": now["plain"] + 1}, 0.1 + slow / 1000)


@section("multi taps")
def multi_taps(lab, arms, n):
    """A target that also listens for double tap and long press."""
    lab.open(); now = lab.state()
    for i in range(n):
        for arm in turn(arms, i):
            row = lab.go(arm, "tap a double-tap/long-press target", {"action": "tap", "target": {"testId": "multi"}})
            now = lab.expect(row, now, {"single": now["single"] + 1}, 0.5)


@section("row taps")
def row_taps(lab, arms, n):
    lab.open(); now = lab.state()
    for i in range(n):
        for k, arm in enumerate(turn(arms, i)):
            r = (now["row"] + 1) % 3
            row = lab.go(arm, "tap a row in a scrolling list", {"action": "tap", "target": lab.row(r)})
            now = lab.expect(row, now, {"row": r}, 0.1)


@section("pairs")
def pairs(lab, arms, n):
    """Two taps in a row on a double-tap target: does the app see two single taps or one double tap?"""
    lab.open(); now = lab.state()
    for i in range(n):
        for arm in turn(arms, i):
            for turn_ in ("first", "second"):
                row = lab.go(arm, f"two quick taps: {turn_}", {"action": "tap", "target": {"testId": "multi"}})
            now = lab.expect(row, now, {"single": now["single"] + 2}, 0.6)


@section("long presses")
def long_presses(lab, arms, n):
    lab.open(); now = lab.state()
    for i in range(n):
        for arm in turn(arms, i):
            row = lab.go(arm, "long press", {"action": "long_press", "target": {"testId": "multi"}})
            now = lab.expect(row, now, {"long": now["long"] + 1}, 0.4)


@section("navigation")
def navigation(lab, arms, n):
    lab.open(); now = lab.state()
    for i in range(n):
        for arm in turn(arms, i):
            depth = 3 + 2 * (i % 5) + (arm == arms[0])
            if now["depth"] == depth: depth += 1
            here = now["depth"]
            row = lab.go(arm, "deep link", {"action": "deep_link", "text": lab.link(f"depth={depth}")})
            now = lab.expect(row, now, {"depth": depth}, 0.3)
            row = lab.go(arm, "back", {"action": "back"})
            now = lab.expect(row, now, {"depth": here if lab.app == "native" else depth - 1}, 0.3)


@section("opening taps")
def opening(lab, arms, n):
    lab.open(); now = lab.state()
    for i in range(n):
        for arm in turn(arms, i):
            row = lab.go(arm, "tap that opens a screen", {"action": "tap", "target": {"testId": "next"}})
            now = lab.expect(row, now, {"depth": now["depth"] + 1}, 0.8)
            lab.go("base", "", {"action": "back"}, keep=False); time.sleep(0.4); now = lab.state()
            # Tapping the button from this window again makes it the ready window.
            lab.go("base", "", {"action": "tap", "target": {"testId": "plain"}}, keep=False); time.sleep(0.2); now = lab.state()


@section("typing")
def typing(lab, arms, n):
    lab.open()
    for i in range(n):
        for arm in turn(arms, i):
            for case, params in (("type", {"action": "type", "text": "hello"}), ("clear", {"action": "clear"})):
                row = lab.go(arm, case, dict(params, target={"testId": "input"}))
                time.sleep(0.1)
                text = next((x.get("text") for x in lab.look()["nodes"] if str(x.get("testId", "")).endswith("input")), None)
                row["ok"] = (text == "hello") if case == "type" else text != "hello"


@section("scrolling")
def scrolling(lab, arms, n):
    lab.open(); now = lab.state()
    for i in range(n):
        for arm in turn(arms, i):
            for direction, target in (("down", 45), ("up", 1)):
                row = lab.go(arm, f"scroll_to {direction}", {"action": "scroll_to", "direction": direction, "target": lab.row(target)})
                row["ok"] = row["error"] is None
                row["swipes"] = sum(m[0] == "swipe.down" for m in row["marks"])
                tap = lab.go(arm, "tap right after scroll_to", {"action": "tap", "target": lab.row(target)})
                now = lab.expect(tap, now, {"row": target}, 0.15)


@section("waiting")
def waiting(lab, n):
    lab.open("reset=1&late=700"); time.sleep(0.5)
    for i in range(n):
        lab.go("base", "", {"action": "tap", "target": {"testId": "late"}}, keep=False)
        lab.go("base", "ui_wait for text that appears later", {"condition": "visible", "target": {"text": "arrived"}, "timeoutMs": 3000}, method="ui_wait")
        time.sleep(0.3)
        lab.go("base", "tap with expect, text appears later", {"action": "tap", "target": {"testId": "late"},
               "expect": {"visible": {"text": "arrived"}, "timeoutMs": 3000}})
        time.sleep(0.3)


def text_of(value, key):
    return next((x.get("text") for x in value["nodes"] if str(x.get("testId", "")).endswith(key)), None)


@section("waiting arms")
def waiting_arms(lab, arms, n):
    """Text appears at a varying time after a tap. Correct: it is reported, soon after it appears."""
    for i in range(n):
        late = 500 + 137 * (i % 8)
        lab.go("base", "", {"action": "deep_link", "text": lab.link(f"depth={i % 2 + 1}&late={late}")}, keep=False)
        for arm in turn(arms, i):
            lab.go("base", "", {"action": "tap", "target": {"testId": "late"}}, keep=False)
            lab.go(arm, "ui_wait, text appears later", {"condition": "visible", "target": {"text": "arrived"}, "timeoutMs": 3000}, method="ui_wait")
            time.sleep(0.2)
            row = lab.go(arm, "tap with expect, text appears later", {"action": "tap", "target": {"testId": "late"},
                         "expect": {"visible": {"text": "arrived"}, "timeoutMs": 3000}})
            rows[-1]["late"] = late; time.sleep(0.2)
        for arm in arms:
            lab.go(arm, "ui_wait, text never appears", {"condition": "visible", "target": {"text": "never"}, "timeoutMs": 1000}, method="ui_wait")


@section("snapshot freshness")
def freshness(lab, arms, n):
    """The screen changes by itself between two snapshots. Does the second one show it?"""
    lab.open("reset=1&late=600")
    for i in range(n):
        for arm in turn(arms, i):
            lab.go("base", "", {"action": "tap", "target": {"testId": "late"}}, keep=False)
            lab.set(arm); first = text_of(lab.look(), "lateText"); time.sleep(1.6)
            for name in ("second", "third"):
                began = time.perf_counter(); value = lab.look(); took = (time.perf_counter() - began) * 1000
                rows.append({"env": lab.env, "app": lab.app, "case": f"{name} snapshot, 1 s after a change", "arm": arm, "ms": round(took, 2), "settled": None,
                             "error": None, "first": first, "text": text_of(value, "lateText"), "ok": text_of(value, "lateText") == "arrived", "marks": []})


def flow_steps(lab):
    return [("deep_link", {"action": "deep_link", "text": lab.link("depth=4")}),
            ("tap", {"action": "tap", "target": {"testId": "plain"}}),
            ("type", {"action": "type", "text": "hello", "target": {"testId": "input"}}),
            ("tap again", {"action": "tap", "target": {"testId": "plain"}}),
            ("scroll_to", {"action": "scroll_to", "direction": "down", "target": lab.row(30)}),
            ("tap row", {"action": "tap", "target": lab.row(30)}),
            ("tap opens screen", {"action": "tap", "target": {"testId": "next"}}),
            ("back", {"action": "back"}),
            ("long_press", {"action": "long_press", "target": {"testId": "multi"}}),
            ("clear", {"action": "clear", "target": {"testId": "input"}})]


@section("flow")
def flow(lab, arms, n):
    host = McpProcess(os.environ["ASHNAZG_BIN"], lab.h)
    try:
        for i in range(n):
            for arm in turn(arms, i):
                lab.set("base"); lab.open(); start = lab.state(); lab.set(arm)
                steps, began = {}, time.perf_counter()
                error = None
                for name, params in flow_steps(lab):
                    t = time.perf_counter()
                    try: host.call_tool("ui_act", params)
                    except Exception as exc: error = f"{name}: {str(exc)[:200]}"; break
                    steps[name] = round((time.perf_counter() - t) * 1000, 2)
                total = (time.perf_counter() - began) * 1000
                marks = lab.set("base")["marks"]
                time.sleep(0.5); after = lab.state()
                want = {"plain": start["plain"] + 2, "single": 0, "double": 0, "long": 1, "row": 30, "depth": 4}
                rows.append({"env": lab.env, "app": lab.app, "case": "10-step flow through the MCP host", "arm": arm, "ms": round(total, 2), "settled": None,
                             "error": error, "steps": steps, "after": after, "want": want, "ok": after == want, "marks": marks})
    finally: host.close()


def app_log(harness):
    text = harness.adb_cmd("logcat", "-d", "-v", "raw", "-s", "ACT:I", timeout=90).stdout
    return [(float(m[1]), m[2]) for m in re.finditer(r"^t=([\d.]+) (.*)$", text, re.M)]


def join_log(log, first):
    """Attach what the app logged during each action."""
    for row in rows[first:]:
        times = [m[1] for m in row["marks"]]
        if times and "steps" not in row:
            row["app_log"] = [(t, what) for t, what in log if times[0] - 5 <= t <= times[-1] + 900]


def spin():
    while True: pass


class Supervisor(EmulatorSupervisor):
    def scales(self, value):
        for key in ("window_animation_scale", "transition_animation_scale", "animator_duration_scale"):
            self._run("shell", "settings", "put", "global", key, value)

    def lab(self, app, env, work):
        first = len(rows)
        harness = Harness(60, local_port=0, serial=self.serial)
        try:
            harness.adb_cmd("logcat", "-G", "8M", check=False); harness.adb_cmd("logcat", "-c", check=False)
            client = harness.connect()
            try: work(Lab(harness, client, app, env))
            finally: client.close()
            join_log(app_log(harness), first)
        except Exception as exc:
            problems.append(f"{env} {app}: {type(exc).__name__}: {str(exc)[:300]}"); traceback.print_exc()
        finally: harness.stop()

    def run_checks(self):
        self.tests_started = True
        os.environ["ANDROID_SERIAL"] = self.serial
        app, _, kind = SUITE.partition("-")
        apps = list(APPS) if SUITE == "flow" else ["native"] if SUITE == "debuggable" else [kind] if app == "second" else [app]
        for name in ["agent-debuggable" if SUITE == "debuggable" else "agent"] + [APPS[a][3] for a in apps]:
            self._run("install", "-r", str(APKS / f"{name}.apk"), timeout=240)
        workers = []
        def load():
            for _ in range(os.cpu_count()):
                workers.append(multiprocessing.get_context("fork").Process(target=spin, daemon=True)); workers[-1].start()
        try:
            if SUITE.startswith("second"):
                app = SUITE.split("-")[1]
                def work(lab):
                    if app == "native": navigation(lab, ["base", "precise"], 12)
                    freshness(lab, ["base", "fresh"], 10)
                    waiting_arms(lab, ["base", "poll"], 16)
                    pairs(lab, ["base", "pace+precise", "hold 40", "hold 0"], 15)
                    plain_taps(lab, ["base", "fresh"], 20)
                    scrolling(lab, ["base", "all safe"], 5)
                self.lab(app, "idle", work)
                self.lab(app, "idle", lambda lab: flow(lab, ["base", "all safe"], 7))
                load(); self.lab(app, "load", work)
            elif SUITE == "flow":
                for a in apps: self.lab(a, "idle", lambda lab: flow(lab, ["base", "all safe"], 8))
                load()
                for a in apps: self.lab(a, "load", lambda lab: flow(lab, ["base", "all safe"], 5))
            elif SUITE == "debuggable":
                self.lab("native", "idle", self.short)
            elif kind == "load":
                load(); self.lab(app, "load", self.loaded)
            else:
                self.lab(app, "idle", self.full)
                self.scales("1"); self.lab(app, "animations on", self.short); self.scales("0")
        finally:
            for w in workers: w.terminate()
            anr = self._run("shell", "dumpsys", "activity", "lastanr", check=False).stdout
            OUT.mkdir(parents=True, exist_ok=True)
            data = {"suite": SUITE, "cpus": os.cpu_count(), "anr_recorded": "ANR time" in anr, "problems": problems, "sections": sections,
                    "build": json.loads((APKS / "build.json").read_text()), "rows": rows}
            (OUT / f"{SUITE}.json").write_text(json.dumps(data) + "\n")
            text = report(); (OUT / f"{SUITE}.md").write_text(text); print(text)

    @staticmethod
    def full(lab):
        plain_taps(lab, ["base", "pace", "precise", "pace+precise", "quiet from up", "async down", "async up", "hold 40", "hold 0"], 24)
        navigation(lab, ["base", "precise"], 20)
        scrolling(lab, ["base", "swipe pace", "swipe pace+stop", "scroll quiet", "all safe"], 6)
        plain_taps(lab, ["base", "pace+precise", "quiet from up"], 12, slow=150)
        plain_taps(lab, ["base", "pace+precise", "quiet from up"], 12, slow=300)
        multi_taps(lab, ["base", "pace+precise", "hold 40", "hold 0"], 20)
        row_taps(lab, ["base", "pace+precise", "hold 40", "hold 0"], 20)
        pairs(lab, ["base", "pace+precise"], 15)
        long_presses(lab, ["base", "long 650", "long 500"], 20)
        opening(lab, ["base", "pace+precise"], 12)
        typing(lab, ["base"], 20)
        waiting(lab, 10)

    @staticmethod
    def loaded(lab):
        plain_taps(lab, ["base", "pace", "precise", "pace+precise", "quiet from up", "hold 40"], 24)
        navigation(lab, ["base", "precise"], 20)
        scrolling(lab, ["base", "swipe pace", "swipe pace+stop", "all safe"], 6)
        plain_taps(lab, ["base", "pace+precise", "quiet from up"], 12, slow=150)
        multi_taps(lab, ["base", "pace+precise", "hold 40"], 20)
        row_taps(lab, ["base", "pace+precise", "hold 40"], 20)
        pairs(lab, ["base", "pace+precise"], 15)
        long_presses(lab, ["base", "long 650", "long 500"], 15)
        opening(lab, ["base", "pace+precise"], 12)
        typing(lab, ["base"], 20)
        waiting(lab, 8)

    @staticmethod
    def short(lab):
        plain_taps(lab, ["base", "pace+precise"], 24)
        navigation(lab, ["base", "precise"], 12)
        scrolling(lab, ["base", "all safe"], 5)
        opening(lab, ["base", "pace+precise"], 10)


def quantile(values, part):
    values = sorted(values)
    return values[min(len(values) - 1, round(part * (len(values) - 1)))]


def report():
    out = [f"### {SUITE}", "", "| Env | App | Case | Arm | n | p50 | p90 | errors | unsettled | counters wrong | stale reply | swipes |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for key in dict.fromkeys((r["env"], r["app"], r["case"], r["arm"]) for r in rows):
        f = [r for r in rows if (r["env"], r["app"], r["case"], r["arm"]) == key]
        ms = [r["ms"] for r in f]; swipes = [r["swipes"] for r in f if "swipes" in r]
        out.append("| " + " | ".join(key) + f" | {len(f)} | {statistics.median(ms):.0f} | {quantile(ms, .9):.0f} | {sum(bool(r['error']) for r in f)} | "
                   f"{sum(r['settled'] is False for r in f)} | {sum(r.get('ok') is False for r in f)}/{sum('ok' in r for r in f)} | {sum(bool(r.get('stale')) for r in f)} | "
                   + (f"{statistics.mean(swipes):.1f}" if swipes else "") + " |")
    out += [f"\n- problem: {p}" for p in problems]
    out.append(f"\nsections: {sections}")
    return "\n".join(out) + "\n"


supervisor = Supervisor(sdk=sdk_root(), output_dir=OUT / "emulator", port=5554)
try:
    supervisor.start(); supervisor.run_checks()
finally:
    supervisor.stop()
if not rows: raise SystemExit("no samples were recorded")
