"""Compare whole agent builds (base, fresh, scroll, both) on one CI emulator. Records samples; asserts nothing.

usage: run2.py cost-(native|compose|mixed|rn)-(idle|load) | scroll-(native|compose|rn)-(idle|anim|load)
             | taps-(native|compose|rn)-(idle|load) | proof
Environment: SOURCE_ROOT, APK_DIR, OUT_DIR.
"""
import json, multiprocessing, os, re, statistics, subprocess, sys, threading, time, traceback
from pathlib import Path

ROOT, APKS, OUT = (Path(os.environ[k]).resolve() for k in ("SOURCE_ROOT", "APK_DIR", "OUT_DIR"))
sys.path.insert(0, str(ROOT))
from scripts.ci_emulator import EmulatorSupervisor, sdk_root
from scripts.harness import DeviceHarness
from scripts.integration import RpcClient, RpcFailure

SUITE = sys.argv[1]
KIND, _, REST = SUITE.partition("-")
APP, _, ENV = REST.partition("-")
BUDGET, STARTED = 1860.0, time.monotonic()
FIXTURES = {"native": ("dev.ashnazg.actprobe", "dev.ashnazg.actprobe.ProbeActivity", "actnative", "probe"),
            "compose": ("com.ashnazg.fixture.compose", "com.ashnazg.fixture.compose.MainActivity", "actcompose", "compose"),
            "rn": ("com.ashnazg.fixture.reactnative", "com.ashnazg.fixture.reactnative.MainActivity", "actrn", "reactnative")}
FIXTURES["mixed"] = FIXTURES["compose"]
if KIND == "late":
    FIXTURES[APP] = ("com.ashnazg.fixture.reactnative", "com.ashnazg.fixture.reactnative.MainActivity", "", "reactnative") if APP == "rn" else (
        "dev.ashnazg.lateapp", "dev.ashnazg.lateapp.MainActivity", "", f"late-{APP}")
STATUS = re.compile(r"p=(-?\d+) s=(-?\d+) d=(-?\d+) l=(-?\d+) row=(-?\d+) rt=(-?\d+) depth=(-?\d+)")
NAMES = ("plain", "single", "double", "long", "row", "taps", "depth")
rows, problems, sections = [], [], []


def status(value):
    m = STATUS.search(json.dumps(value))
    return dict(zip(NAMES, map(int, m.groups()))) if m else None


def text_of(value, key):
    return next((x.get("text") for x in value["nodes"] if str(x.get("testId", "")).endswith(key)), None)


def left():
    return BUDGET - (time.monotonic() - STARTED)


class Lab:
    """Keeps one agent build connected at a time: Android allows a single UiAutomation."""

    def __init__(self, serial):
        self.h = DeviceHarness(60, local_port=0, serial=serial)
        self.h.open_forward()
        self.arm = self.c = self.agent = None
        self.package, self.activity, self.scheme, _ = FIXTURES[APP]

    def shell(self, *args, check=True):
        return self.h.adb_cmd("shell", *args, timeout=90, check=check).stdout

    def use(self, arm):
        if self.arm == arm: return
        self.drop()
        self.agent = subprocess.Popen(
            [self.h.adb, "-s", self.h.serial, "shell", "am", "instrument", "-w", "-e", "token", self.h.token,
             f"dev.ashnazg.agentx.{arm}/dev.ashnazg.agent.AgentInstrumentation"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        end, error = time.monotonic() + 60, None
        while time.monotonic() < end:
            try:
                self.c = RpcClient(self.h.token, timeout=40, local_port=self.h.local_port)
                self.c.call("ping"); self.c.call("ui_snapshot", {})
                self.arm = arm; return
            except Exception as exc:
                error = exc; time.sleep(0.3)
        raise RuntimeError(f"agent {arm} not ready: {error}")

    def drop(self):
        if self.c: self.c.close()
        if self.arm: self.shell("am", "force-stop", f"dev.ashnazg.agentx.{self.arm}", check=False)
        if self.agent:
            self.agent.terminate()
            try: self.agent.wait(10)
            except subprocess.TimeoutExpired: self.agent.kill()
        self.arm = self.c = self.agent = None

    def link(self, query):
        return f"{self.scheme}://home?{query}"

    def open(self, query):
        self.shell("am", "force-stop", self.package)
        self.shell("am", "start", "-W", "-n", f"{self.package}/{self.activity}", "-a", "android.intent.action.VIEW", "-d", f"'{self.link(query)}'")
        end = time.monotonic() + 60
        while time.monotonic() < end:
            try:
                if status(self.look()): break
            except RpcFailure: pass
            time.sleep(0.3)
        else: raise RuntimeError("test screen did not appear")
        time.sleep(1.5); self.warm()

    def warm(self):
        """The first tap in a window waits 500 ms instead of 120. Do it outside the samples."""
        self.c.call("ui_act", {"action": "tap", "target": {"testId": "plain"}}); time.sleep(0.4)
        self.look(); self.look()

    def look(self, **params):
        return self.c.call("ui_snapshot", params)

    def fresh(self):
        # The scoped read clears the cache in every build, so it is correct in the base build as well.
        try: return self.c.call("scoped_ui_snapshot", {"package": self.package, "params": {}})
        except RpcFailure:
            try: self.c.call("scope_foreground", {})  # clears the cache in every build
            except RpcFailure: pass
            return self.look()

    def row(self, n):
        return {"text": f"Row {n}"} if APP in ("native", "mixed") else {"testId": f"row-{n}"}

    def call(self, case, method, params, keep=True, **more):
        began = time.perf_counter()
        try: result, error = self.c.call(method, params), None
        except RpcFailure as exc: result, error = {}, str(exc)[:200]
        row = {"env": ENV, "app": APP, "case": case, "arm": self.arm, "ms": round((time.perf_counter() - began) * 1000, 2), "error": error,
               "settled": result.get("settled"), **more}
        phases = result.get("trace", {}).get("phases") or result.get("trace", {}).get("events")
        if phases: row["trace"] = phases
        if keep: rows.append(row)
        return row, result


def turn(arms, i):
    order = arms[i % len(arms):] + arms[:i % len(arms)]
    return order[::-1] if (i // len(arms)) % 2 else order


def rounds(name, lab, arms, n, block, query):
    began, times = time.monotonic(), 0
    for i in range(n):
        for arm in turn(arms, i):
            if left() < 60:
                problems.append(f"time budget: {name} stopped in round {i} of {n}"); return
            try:
                lab.use(arm); lab.open(query) if i == 0 and arm == turn(arms, 0)[0] else lab.warm()
                block(lab, i); times += 1
            except Exception as exc:
                problems.append(f"{name} {arm} round {i}: {type(exc).__name__}: {str(exc)[:300]}"); traceback.print_exc()
                try: lab.use(arm); lab.open(query)
                except Exception as again: problems.append(f"{name} recovery: {str(again)[:200]}")
    sections.append((name, round(time.monotonic() - began), times, os.getloadavg()[0]))


# ---- compose-fresh -------------------------------------------------------------------------------------------------

def cpu(lab, package):
    pids = lab.shell("pidof", package, check=False).split()
    total = 0
    for pid in pids:
        f = lab.shell("cat", f"/proc/{pid}/stat", check=False).rsplit(")", 1)[-1].split()
        if len(f) > 12: total += int(f[11]) + int(f[12])
    return total * 10  # jiffies to ms


def late(lab, ms=None):
    return lab.call("", "ui_act", {"action": "tap", "target": {"testId": "late"}}, keep=False)[1]


def cost(size):
    def block(lab, i):
        for _ in range(4):
            lab.look(); time.sleep(0.15)
            row, value = lab.call(f"{size}: ui_snapshot, nothing changed", "ui_snapshot", {})
            row["nodes"] = len(value.get("nodes", []))
            lab.call(f"{size}: ui_snapshot with since and maxBytes", "ui_snapshot", {"sinceSnapshotId": value["snapshotId"], "maxBytes": 7500000})
            row, value = lab.call(f"{size}: tap", "ui_act", {"action": "tap", "target": {"testId": "plain"}})
            lab.call(f"{size}: screenshot with marks", "ui_screenshot", {"format": "webp", "somOverlay": True})
        for _ in range(2):
            first = late(lab); time.sleep(1.2)
            row, value = lab.call(f"{size}: delta since the reply, 0.5 s after a change", "ui_snapshot", {"sinceSnapshotId": first["snapshot"]["snapshotId"]})
            row["ok"] = "arrived" in json.dumps(value)
            late(lab); time.sleep(1.2)
            row, value = lab.call(f"{size}: ui_snapshot, 0.5 s after a change", "ui_snapshot", {})
            row["ok"] = "arrived" in json.dumps(value)
            late(lab); time.sleep(1.2)
            row, value = lab.call(f"{size}: tap by text that appeared", "ui_act", {"action": "tap", "target": {"text": "arrived"}})
            row["ok"] = row["error"] is None
            late(lab)
            row, value = lab.call(f"{size}: ui_wait visible", "ui_wait", {"condition": "visible", "target": {"text": "arrived"}, "timeoutMs": 3000})
            row["ok"] = value.get("matched")
            late(lab)
            row, value = lab.call(f"{size}: ui_wait disappeared", "ui_wait", {"condition": "disappeared", "target": {"text": "waiting"}, "timeoutMs": 3000})
            row["ok"] = value.get("matched")
            row, value = lab.call(f"{size}: tap with expect", "ui_act", {"action": "tap", "target": {"testId": "late"}, "expect": {"visible": {"text": "arrived"}, "timeoutMs": 3000}})
            row["ok"] = value.get("postcondition", {}).get("matched")
        me, app = cpu(lab, f"dev.ashnazg.agentx.{lab.arm}"), cpu(lab, lab.package)
        row, _ = lab.call(f"{size}: ui_wait never, 4000 ms", "ui_wait", {"condition": "visible", "target": {"text": "never"}, "timeoutMs": 4000})
        row["agent_cpu"], row["app_cpu"] = cpu(lab, f"dev.ashnazg.agentx.{lab.arm}") - me, cpu(lab, lab.package) - app
        if size == "small":  # a wait that is running while another screen opens
            for k in range(3):
                depth = 10 + (status(lab.fresh()) or {}).get("depth", 0) % 7 + 1
                starter = threading.Timer(0.4, lambda: lab.shell("am", "start", "-n", f"{lab.package}/{lab.activity}", "-a", "android.intent.action.VIEW", "-d", f"'{lab.link(f'depth={depth}&late=700')}'", check=False))
                starter.start()
                row, value = lab.call("ui_wait while a screen opens", "ui_wait", {"condition": "visible", "target": {"text": "never"}, "timeoutMs": 2500})
                row["ok"] = row["error"] is None
                starter.join(); lab.warm()
    return block


def cheap(size):
    def block(lab, i):
        for _ in range(5):
            lab.look(); time.sleep(0.15)
            lab.call(f"{size}: ui_snapshot, nothing changed", "ui_snapshot", {})
            lab.call(f"{size}: tap", "ui_act", {"action": "tap", "target": {"testId": "plain"}})
    return block


def run_cost(lab):
    more = "&mixed=1" if APP == "mixed" else ""
    for size, query in (("small", f"reset=1&late=700&rows=5&eager=1{more}"), ("500 nodes", f"reset=1&late=700&rows=500&eager=1{more}")):
        rounds(f"cost {size}", lab, ["base", "limited"] if ENV == "load" else ["base", "fresh", "limited"], 6, cost(size), query)
        rounds(f"debuggable {size}", lab, ["base.dbg", "limited.dbg"], 4, cheap(size), query)


# ---- scroll-to -----------------------------------------------------------------------------------------------------

def checked(lab, case, params, before, change, wait=0.15, **more):
    row, result = lab.call(case, "ui_act", params, **more)
    seen = status(result)
    time.sleep(wait)
    after, want = status(lab.fresh()), dict(before, **change)
    end = time.monotonic() + 3  # an overloaded app may draw the new count late
    while after != want and time.monotonic() < end: time.sleep(0.2); after = status(lab.fresh())
    row["late_draw"] = round(time.monotonic() - end + 3, 1)
    row.update(before=before, after=after, want=want, ok=after == want, stale=bool(seen and after == want and seen != want))
    return row, after


def scroll(kind, steps, trace=True):
    def block(lab, i):
        for direction, target in steps:
            goal = lab.row(target) if isinstance(target, int) else target
            absent = target == 999
            row, value = lab.call(f"{kind}: scroll_to {direction}{' absent target' if absent else ''}", "ui_act",
                                  {"action": "scroll_to", "direction": direction, "target": goal, "trace": trace})
            row["ok"] = (row["error"] is not None) if absent else (row["error"] is None and row["settled"] is True)
            if absent: continue
            now = status(lab.fresh())
            # From the reply straight to the next tap would read the status in between, so tap at once in every other round.
            if i % 2: checked(lab, f"{kind}: next tap", {"action": "tap", "target": goal, "trace": trace}, now, {"row": target, "taps": now["taps"] + 1})
            else:
                lab.call("", "ui_act", {"action": "scroll_to", "direction": direction, "target": goal}, keep=False)
                checked(lab, f"{kind}: tap after a scroll_to that did not move", {"action": "tap", "target": goal, "trace": trace}, now, {"row": target, "taps": now["taps"] + 1})
    return block


def at_once(lab, i):
    """No read between scroll_to and the tap, as an agent would do it."""
    for direction, target in (("down", 45), ("up", 1)):
        before = status(lab.fresh())
        row, _ = lab.call("long list: scroll_to then tap at once, scroll part", "ui_act", {"action": "scroll_to", "direction": direction, "target": lab.row(target), "trace": True})
        row["ok"] = row["error"] is None and row["settled"] is True
        checked(lab, "long list: scroll_to then tap at once, tap part", {"action": "tap", "target": lab.row(target), "trace": True}, before, {"row": target, "taps": before["taps"] + 1})


def run_scroll(lab):
    arms = ["base", "scroll"]
    rounds("at once", lab, ["base", "scroll", "both"], 10, at_once, "reset=1&rows=60")
    rounds("short list", lab, arms, 10, scroll("short list", [("down", 17), ("up", 0), ("down", 1)]), "reset=1&rows=18")
    if APP != "compose":  # that screen crashes the test app on every build; see run_nested
        rounds("nested list", lab, arms, 8, scroll("nested list", [("down", 22), ("up", 1)]), "reset=1&rows=26&nested=1")
    rounds("absent", lab, arms, 4, scroll("long list", [("down", 999), ("up", 999)]), "reset=1&rows=60")


def run_race(lab):
    """React Native ignores a touch that its JavaScript handles right after the end of a scroll."""
    rounds("race", lab, ["base", "scroll", "old"], 30, at_once, "reset=1&rows=60")


def run_nested(lab):
    lab.shell("settings", "put", "global", "hide_error_dialogs", "1")
    for kind, name in ((2, "list with sideways lists"), (3, "list with an inner vertical list"), (1, "list with both")):
        rounds(name, lab, ["base", "scroll"], 8 if kind != 1 else 2, scroll(name, [("down", 22), ("up", 1)]), f"reset=1&rows=26&nested={kind}")
        crash = lab.h.adb_cmd("logcat", "-b", "crash", "-d", "-v", "raw", check=False).stdout
        if crash.strip(): problems.append(f"app crash log after {name}: {crash[:3000]}"); lab.h.adb_cmd("logcat", "-b", "crash", "-c", check=False)


def run_pause(lab):
    """How long does the reply of a tap take when the tap comes some time after the scroll?"""
    def block(lab, i):
        for direction, target in (("down", 45), ("up", 1)):
            for pause in turn([0, 150, 300, 600, 1200], i):
                other = 1 if target == 45 else 45
                lab.call("", "ui_act", {"action": "scroll_to", "direction": "up" if other == 1 else "down", "target": lab.row(other)}, keep=False)
                lab.call("", "ui_act", {"action": "scroll_to", "direction": direction, "target": lab.row(target)}, keep=False)
                time.sleep(pause / 1000)
                row, _ = lab.call(f"tap {pause} ms after scroll_to", "ui_act", {"action": "tap", "target": lab.row(target), "trace": True})
                row["ok"] = row["error"] is None
    rounds("pause", lab, ["base", "scroll"], 5, block, "reset=1&rows=60")


def run_tick(lab):
    """Waits on a screen that changes all the time."""
    def block(size):
        def run(lab, i):
            for _ in range(2):
                agent = f"dev.ashnazg.agentx.{lab.arm}"
                me, app = cpu(lab, agent), cpu(lab, lab.package)
                row, _ = lab.call(f"{size}, text changes every 50 ms: ui_wait never, 4000 ms", "ui_wait", {"condition": "visible", "target": {"text": "never"}, "timeoutMs": 4000})
                row["agent_cpu"], row["app_cpu"] = cpu(lab, agent) - me, cpu(lab, lab.package) - app
                row, value = lab.call(f"{size}, text changes every 50 ms: tap with expect", "ui_act", {"action": "tap", "target": {"testId": "late"}, "expect": {"visible": {"text": "arrived"}, "timeoutMs": 3000}})
                row["ok"] = value.get("postcondition", {}).get("matched")
        return run
    for size, n in (("small", 5), ("500 nodes", 500)): rounds(f"tick {size}", lab, ["base", "limited"], 6, block(size), f"reset=1&late=700&rows={n}&tick=50")


def run_taps(lab):
    arms = ["base", "edge"]
    def plain(lab, i):
        now = status(lab.fresh())
        for _ in range(5): _, now = checked(lab, "tap a button", {"action": "tap", "target": {"testId": "plain"}}, now, {"plain": now["plain"] + 1})
        for r in (0, 1, 2): _, now = checked(lab, "tap a row in a list", {"action": "tap", "target": lab.row(r)}, now, {"row": r, "taps": now["taps"] + 1})
        for _ in range(3): _, now = checked(lab, "tap a double-tap/long-press target", {"action": "tap", "target": {"testId": "multi"}}, now, {"single": now["single"] + 1}, 0.6)
        for _ in range(4):
            lab.call("two quick taps, first", "ui_act", {"action": "tap", "target": {"testId": "multi"}})
            _, now = checked(lab, "two quick taps, second", {"action": "tap", "target": {"testId": "multi"}}, now, {"single": now["single"] + 2}, 0.7)
        _, now = checked(lab, "long press", {"action": "long_press", "target": {"testId": "multi"}}, now, {"long": now["long"] + 1}, 0.5)
        for name, params in (("type", {"action": "type", "text": "hello"}), ("clear", {"action": "clear"})): lab.call(name, "ui_act", dict(params, target={"testId": "input"}))
    rounds("taps", lab, arms, 9, plain, "reset=1&rows=60")
    def navigate(lab, i):
        for k in range(3):
            now = status(lab.fresh())
            depth = 3 + 2 * k + i % 2
            if depth == now["depth"]: depth += 1
            _, after = checked(lab, "deep_link", {"action": "deep_link", "text": lab.link(f"depth={depth}")}, now, {"depth": depth}, 0.4)
            _, after = checked(lab, "back", {"action": "back"}, after, {"depth": now["depth"] if APP == "native" else depth - 1}, 0.4)
            lab.warm(); now = status(lab.fresh())
            _, after = checked(lab, "tap that opens a screen", {"action": "tap", "target": {"testId": "next"}}, now, {"depth": now["depth"] + 1}, 0.9)
            lab.call("", "ui_act", {"action": "back"}, keep=False); time.sleep(0.4)
    rounds("navigation", lab, arms, 6, navigate, "reset=1&rows=60")


# ---- the device test of the pull request, against both builds --------------------------------------------------------

def run_proof(lab):
    import importlib.util
    spec = importlib.util.spec_from_file_location("pr_integration", APKS / "integration.py")
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    for i in range(4):
        for arm in turn(["base", "limited"], i):
            lab.use(arm)
            lab.shell("am", "force-stop", lab.package)
            lab.shell("am", "start", "-W", "-n", f"{lab.package}/{lab.activity}"); time.sleep(3)
            began, error = time.perf_counter(), None
            try: passed = module.verify_compose_late_changes(lab.c)
            except Exception as exc: passed, error = [], f"{type(exc).__name__}: {exc}"
            rows.append({"env": "idle", "app": "compose", "case": "device test of the pull request", "arm": arm, "ms": round((time.perf_counter() - began) * 1000), "error": error, "settled": None, "ok": error is None, "passed": passed})
            began, error = time.perf_counter(), None
            lab.shell("am", "force-stop", lab.package)
            try: module.verify_compose_in_native_screen(lab.c, lab.h)
            except Exception as exc: error = f"{type(exc).__name__}: {exc}"
            rows.append({"env": "idle", "app": "compose", "case": "device test: Compose in a native screen", "arm": arm, "ms": round((time.perf_counter() - began) * 1000), "error": error, "settled": None, "ok": error is None})
            if not hasattr(module, "verify_change_during_snapshot"): continue
            began, error, seen = time.perf_counter(), None, None
            lab.shell("am", "force-stop", "dev.ashnazg.fixture")
            try: seen = module.verify_change_during_snapshot(lab.c, lab.h)
            except Exception as exc: error = f"{type(exc).__name__}: {exc}"
            rows.append({"env": "idle", "app": "native", "case": "device test of #95", "arm": arm, "ms": round((time.perf_counter() - began) * 1000), "error": error, "settled": None, "ok": error is None, "seen": seen})


CASES = ["control", "empty", "emptybare", "wrap", "added", "gone", "swap", "list", "listscroll", "dialog", "popup", "composedialog", "replace", "interop", "custom", "webview"]
signals = {}


def run_late(lab):
    """Compose (or another silent provider) that turns up on a plain screen: "first" 1.5 s after a tap, "second" after 3 s."""
    def words(value): return [n.get("text") for n in value["nodes"]]
    def start(case):
        lab.shell("am", "force-stop", lab.package)
        lab.shell("am", "start", "-W", "-n", f"{lab.package}/{lab.activity}", "--es", "case", case)
        end = time.monotonic() + 40
        while "Go" not in words(lab.look()):
            if time.monotonic() > end: raise RuntimeError("test screen did not appear")
            time.sleep(0.3)
        time.sleep(2.5 if APP == "rn" else 0.7); lab.look(); lab.look()
        reply = lab.c.call("ui_act", {"action": "tap", "target": {"text": "Go"}})
        return time.monotonic(), "first" in words(reply["snapshot"])
    def waits(case):
        _, early = start(case)
        for word in ("first", "second"):
            row, value = lab.call(f"{case}: ui_wait {word}", "ui_wait", {"condition": "visible", "target": {"text": word}, "timeoutMs": 4000})
            row.update(ok=bool(value.get("matched")), early=early)
    def reads(case):
        at, early = start(case)
        lab.look()
        for word, when in (("first", 2.2), ("second", 3.7)):
            time.sleep(max(0, at + when - time.monotonic()))
            row, value = lab.call(f"{case}: ui_snapshot {word}", "ui_snapshot", {})
            seen = words(value) if value else []
            row.update(ok=word in seen and not (word == "second" and "first" in seen), early=early, seen=[w for w in seen if w in ("first", "second")])
    lab.shell("settings", "put", "global", "hide_error_dialogs", "1")
    for i in range(3):
        for case in CASES:
            for arm in turn(["base", "limited"], i):
                if left() < 90: problems.append(f"time budget: stopped in round {i} at {case}"); return
                for mode in (waits, reads):
                    try: lab.use(arm); mode(case)
                    except Exception as exc: problems.append(f"{case} {arm} {mode.__name__}: {type(exc).__name__}: {str(exc)[:200]}")
        if i: continue
        lab.use("sig")
        for case in CASES:
            try:
                lab.h.adb_cmd("logcat", "-c"); start(case); time.sleep(1.2); lab.look(); time.sleep(1.5); lab.look()
                seen = {}
                for line in lab.h.adb_cmd("logcat", "-d", "-v", "raw", "-s", "SILENT:I").stdout.splitlines():
                    if "|" in line: seen[line] = seen.get(line, 0) + 1
                signals[case] = seen
            except Exception as exc: problems.append(f"signals {case}: {type(exc).__name__}: {str(exc)[:200]}")
        crash = lab.h.adb_cmd("logcat", "-b", "crash", "-d", "-v", "raw", check=False).stdout
        if crash.strip(): problems.append(f"crash log: {crash[:2500]}")


def run_edge(lab):
    """scroll_to stops as soon as a part of the target shows. Does the next tap hit it, for many stop positions?"""
    lab.shell("settings", "put", "global", "hide_error_dialogs", "1")
    bars = re.findall(r"type=navigationBars[^\n]*?frame=\[(\d+),(\d+)\]\[(\d+),(\d+)\]", lab.shell("dumpsys", "window", "displays", check=False))
    signals["navigation bar"] = bars[:2]; signals["size"] = lab.shell("wm", "size").strip(); signals["mode"] = lab.shell("settings", "get", "secure", "navigation_mode").strip()
    if ENV == "gesture":
        lab.shell("cmd", "overlay", "enable-exclusive", "--category", "com.android.internal.systemui.navbar.gestural"); time.sleep(6)
        signals["mode"] = lab.shell("settings", "get", "secure", "navigation_mode").strip()
    layouts = [("clear of the bars", "edge=0"), ("under the bars", "edge=1")] + ([("sideways lists", "edge=0&nested=2")] if APP == "compose" else [])
    for name, query in layouts:
        for target in range(10, 36):
            for arm in turn(ARMS, target):
                if left() < 60: problems.append(f"time budget: {name} stopped at {target}"); return
                try:
                    lab.use(arm)
                    lab.shell("am", "force-stop", lab.package)
                    lab.shell("am", "start", "-W", "-n", f"{lab.package}/{lab.activity}", "-a", "android.intent.action.VIEW", "-d", f"'{lab.link('reset=1&rows=40&' + query)}'")
                    end = time.monotonic() + 40
                    while not status(lab.fresh()):
                        if time.monotonic() > end: raise RuntimeError("test screen did not appear")
                        time.sleep(0.3)
                    if APP == "rn": time.sleep(1)
                    row, value = lab.call(f"{name}: scroll_to", "ui_act", {"action": "scroll_to", "direction": "down", "target": lab.row(target)})
                    nodes = (value.get("snapshot") or {}).get("nodes", [])
                    rect = lambda key: next((n["rect"] for n in nodes if n.get("text") == key or str(n.get("testId", "")).endswith(key)), None)
                    row, _ = lab.call(f"{name}: tap", "ui_act", {"action": "tap", "target": lab.row(target)})
                    time.sleep(0.3)
                    try: after = status(lab.look()) and status(lab.fresh())
                    except RpcFailure: after = None
                    row.update(target=target, rect=rect(f"Row {target}") if APP == "native" else rect(f"row-{target}"), list=rect("list"), after=after, left_app=after is None, ok=bool(after and after["row"] == target and after["taps"] == 1))
                except Exception as exc: problems.append(f"{name} {arm} {target}: {type(exc).__name__}: {str(exc)[:200]}")


ARMS = ["base", "edge"]


def spin():
    while True: pass


class Supervisor(EmulatorSupervisor):
    def run_checks(self):
        global APP, ENV
        self.tests_started = True
        os.environ["ANDROID_SERIAL"] = self.serial
        if KIND == "proof": APP, ENV = "compose", "idle"
        arms = {"cost": ["base", "fresh", "limited", "base.dbg", "limited.dbg"], "late": ["base", "limited", "sig"], "edge": ARMS, "scroll": ["base", "scroll", "both"], "taps": ["base", "edge"], "proof": ["base", "limited"], "nested": ["base", "scroll"], "race": ["base", "scroll", "old"], "pause": ["base", "scroll"], "tick": ["base", "limited"]}[KIND]
        for name in [f"agent.{a}" for a in arms] + (["compose-pr", "fixture"] if KIND == "proof" else [FIXTURES[APP][3]]):
            self._run("install", "-r", str(APKS / f"{name}.apk"), timeout=240)
        for key in ("window_animation_scale", "transition_animation_scale", "animator_duration_scale"):
            self._run("shell", "settings", "put", "global", key, "1" if ENV == "anim" else "0")
        workers = [multiprocessing.get_context("fork").Process(target=spin, daemon=True) for _ in range(os.cpu_count() if ENV == "load" else 0)]
        lab = Lab(self.serial)
        try:
            for w in workers: w.start()
            {"cost": run_cost, "late": run_late, "edge": run_edge, "scroll": run_scroll, "taps": run_taps, "proof": run_proof, "nested": run_nested, "race": run_race, "pause": run_pause, "tick": run_tick}[KIND](lab)
        finally:
            for w in workers: w.terminate()
            lab.drop(); lab.h.cleanup()
            anr = self._run("shell", "dumpsys", "activity", "lastanr", check=False).stdout
            OUT.mkdir(parents=True, exist_ok=True)
            (OUT / f"{SUITE}.json").write_text(json.dumps({"suite": SUITE, "cpus": os.cpu_count(), "anr_recorded": "ANR time" in anr, "problems": problems, "sections": sections, "signals": signals,
                                                           "build": json.loads((APKS / "build.json").read_text()), "rows": rows}) + "\n")
            text = report(); (OUT / f"{SUITE}.md").write_text(text); print(text)


def quantile(values, part):
    values = sorted(values)
    return values[min(len(values) - 1, round(part * (len(values) - 1)))]


def report():
    out = [f"### {SUITE}", "", "| Case | Arm | n | p50 | p90 | errors | unsettled | wrong | stale reply | cpu agent/app |", "|---|---|---|---|---|---|---|---|---|---|"]
    for case, arm in dict.fromkeys((r["case"], r["arm"]) for r in rows):
        f = [r for r in rows if (r["case"], r["arm"]) == (case, arm)]; ms = [r["ms"] for r in f]
        used = [(r["agent_cpu"], r["app_cpu"]) for r in f if "agent_cpu" in r]
        out.append(f"| {case} | {arm} | {len(f)} | {statistics.median(ms):.0f} | {quantile(ms, .9):.0f} | {sum(bool(r['error']) for r in f)} | {sum(r['settled'] is False for r in f)} | "
                   f"{sum(not r['ok'] for r in f if 'ok' in r)}/{sum('ok' in r for r in f)} | {sum(bool(r.get('stale')) for r in f)} | "
                   + (f"{statistics.median(a for a, _ in used):.0f}/{statistics.median(b for _, b in used):.0f}" if used else "") + " |")
    out += [""] + [f"- problem: {p}" for p in problems]
    return "\n".join(out + [f"\nsections: {sections}"]) + "\n"


supervisor = Supervisor(sdk=sdk_root(), output_dir=OUT / "emulator", port=5554)
try: supervisor.start(); supervisor.run_checks()
finally: supervisor.stop()
if not rows: raise SystemExit("no samples were recorded")
