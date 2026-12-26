"""Compare two agent builds on one CI emulator. Records samples only; it never asserts a timing.

usage: run.py SUITE     (timing | timing-load | moving | moving-load | silent | silent-close | opening | cost | race-1 to race-4)
Environment: SOURCE_ROOT (repository with scripts/), APK_DIR, OUT_DIR, ASHNAZG_BIN.
"""
import json, multiprocessing, os, random, re, statistics, subprocess, sys, time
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
PROBE = "dev.ashnazg.swtprobe"
# "watch" is a prototype that keeps sampling after a navigation. It is not part of the pull request.
ARMS = ("base", "fix", "watch") if SUITE == "cost" else ("base", "fix")
PACKAGE = {"base": "dev.ashnazg.swtb", "fix": "dev.ashnazg.swtf", "watch": "dev.ashnazg.swtw"}
BUDGET = float(os.environ.get("BUDGET_SECONDS", "1500"))
STARTED = time.monotonic()
rows, blocks, problems = [], [], []
run_number = 0


class Harness(DeviceHarness):
    def shell(self, *args):
        return self.adb_cmd("shell", *args, timeout=60).stdout

    def connect(self, arm):
        self.package = PACKAGE[arm]
        for _ in range(60):
            if not self.shell("ps -A -o NAME | grep dev.ashnazg.swt[bfw]$ || true").strip():
                break
            time.sleep(0.3)
        else:
            raise RuntimeError("another agent is still running")
        self.open_forward()
        self.instrumentation = subprocess.Popen(
            [self.adb, "-s", self.serial, "shell", "am", "instrument", "-w", "-e", "token", self.token,
             f"{self.package}/dev.ashnazg.agent.AgentInstrumentation"],
            stdin=subprocess.DEVNULL, stdout=self.instrument_log, stderr=subprocess.STDOUT)
        deadline, error = time.monotonic() + 40, None
        while time.monotonic() < deadline:
            try:
                client = RpcClient(self.token, timeout=20, local_port=self.local_port)
                client.call("ping")
                client.call("ui_snapshot", {})
                return client
            except Exception as exc:
                error = exc
                time.sleep(0.2)
        raise RuntimeError(f"agent not ready: {error}; {self.instrumentation_output()[-200:]}")

    def stop(self):
        self.adb_cmd("shell", "am", "force-stop", self.package, check=False)
        self.cleanup()

    def open(self, query):
        self.shell("am", "force-stop", PROBE)
        self.shell("am", "start", "-W", "-n", PROBE + "/.ProbeActivity", "-a", "android.intent.action.VIEW",
                   "-d", "'" + link(query) + "'")

    def notes(self, run):
        """The probe's own log for one screen: [(uptime ms, what)]."""
        text = self.adb_cmd("logcat", "-d", "-v", "raw", "-s", "SWT:I", timeout=60).stdout
        return [(int(m[1]), m[2]) for m in re.finditer(rf"^run={run} t=(\d+) (.*)$", text, re.M)]


def link(query):
    return "swtprobe://home?" + query


def new_run():
    global run_number
    run_number += 1
    return run_number


def score(value):
    match = re.search(r"Hits (\d+) Misses (\d+)", json.dumps(value))
    return [int(match[1]), int(match[2])] if match else None


def act(client, arm, case, keep=True, **params):
    began = time.perf_counter()
    try:
        result, error = client.call("ui_act", dict(params, trace=True)), None
    except RpcFailure as exc:
        result, error = {}, str(exc)
    row = {"arm": arm, "case": case, "ms": round((time.perf_counter() - began) * 1000, 2),
           "settled": result.get("settled"), "error": error,
           "phases": {p["name"]: p["durationMs"] for p in result.get("trace", {}).get("phases", [])}}
    if keep:
        rows.append(row)
    return row


def tap(client, arm, case, before, text="Go"):
    """Tap, then read the app's own counters: exactly one more hit and no touch off target."""
    row = act(client, arm, case, action="tap", target={"text": text})
    time.sleep(0.05)
    row["before"], row["after"] = before, score(client.call("ui_snapshot", {}))
    after = row["after"]
    row["off_target"] = after[1] - before[1] if after else None
    row["one_hit"] = after == [before[0] + 1, before[1]] if after else None
    return after or before


def timing_block(harness, client, arm, cycles):
    for _ in range(cycles):
        harness.open("reset=1")
        client.call("ui_snapshot", {}); time.sleep(0.7)
        count = [0, 0]
        count = tap(client, arm, "first tap after an ordinary snapshot", count)
        count = tap(client, arm, "same-window tap (control)", count)
        act(client, arm, "deep_link", action="deep_link", text=link("depth=5"))
        count = tap(client, arm, "tap after deep_link", count)
        back = act(client, arm, "back", action="back")
        count = tap(client, arm, "tap after back", count)
        # Both calls are contiguous, so their sum is the wall time of the pair.
        rows.append({"arm": arm, "case": "back + tap, end to end", "ms": round(back["ms"] + rows[-1]["ms"], 2),
                     "settled": back["settled"], "error": back["error"] or rows[-1]["error"], "phases": {}})
        act(client, arm, "tap that opens a screen", action="tap", target={"text": "Open next"})
        time.sleep(1.5)
        count = tap(client, arm, "tap on an opened screen, 1.5 s later", count)
        act(client, arm, "back", action="back"); time.sleep(1.5)
        count = tap(client, arm, "tap 1.5 s after back", count)
        act(client, arm, "deep_link", action="deep_link", text=link("depth=6")); time.sleep(1.5)
        count = tap(client, arm, "tap 1.5 s after deep_link", count)


def mcp_block(harness, arm, cycles):
    """The same back + tap through the real host process over MCP stdio."""
    harness.open("reset=1")
    host = McpProcess(os.environ["ASHNAZG_BIN"], harness)
    try:
        for i in range(cycles):
            host.call_tool("ui_act", {"action": "deep_link", "text": link("depth=7")})
            before = score(host.call_tool("ui_snapshot", {}))
            began = time.perf_counter()
            host.call_tool("ui_act", {"action": "back"})
            host.call_tool("ui_act", {"action": "tap", "target": {"text": "Go"}})
            took = (time.perf_counter() - began) * 1000
            time.sleep(0.05)
            after = score(host.call_tool("ui_snapshot", {}))
            rows.append({"arm": arm, "case": "back + tap through the MCP host", "ms": round(took, 2), "settled": None,
                         "error": None, "phases": {}, "before": before, "after": after,
                         "off_target": after[1] - before[1], "one_hit": after == [before[0] + 1, before[1]]})
    finally:
        host.close()


def scenario(harness, client, arm, case, query, tap_at, middle=None, by_snapshot=False):
    """Open a screen whose target moves on its own timer, tap tap_at seconds later, then read the app's log."""
    run = new_run()
    began = time.monotonic()
    where = {}
    look = lambda: next((n["rect"][1] for n in client.call("ui_snapshot", {})["nodes"] if n["text"] == "Go"), None)
    if by_snapshot:
        harness.open(f"run={run}&reset=1&{query}")
        began = time.monotonic()
        where["first_y"] = look()
    else:
        act(client, arm, "", keep=False, action="deep_link", text=link(f"run={run}&reset=1&{query}"))
    where["ready_s"] = round(time.monotonic() - began, 3)
    if middle:
        time.sleep(max(0, began + middle - time.monotonic()))
        where["middle_y"] = look()
    time.sleep(max(0, began + tap_at - time.monotonic()))
    tap(client, arm, case, [0, 0])
    notes = harness.notes(run)
    down = [t for t, what in notes if what.startswith("down")]
    end = down[0] if down else None
    at = {name: next((t for t, what in notes if what == name), None) for name in ("away", "returned", "slide", "ime")}
    if at["away"] and end:
        where["app_events_from_move_to_touch"] = sum(
            what.startswith("event") and at["away"] <= t <= end for t, what in notes)
        where["returned_ms_before_touch"] = end - at["returned"] if at["returned"] else None
    if at["slide"] and end:
        where["slide_ms_before_touch"] = end - at["slide"]
    rows[-1].update(where, query=query, notes=notes)


def moving_block(harness, client, arm, cycles, rng):
    for _ in range(cycles):
        at = rng.randint(1300, 2700)
        scenario(harness, client, arm, "slides near a tap after deep_link (view animation)", f"slide={at}", 2.0)
        scenario(harness, client, arm, "slides near a tap after deep_link (per frame)", f"slide={at}&how=frame", 2.0)
        scenario(harness, client, arm, "slides near a tap after a snapshot", f"slide={rng.randint(900, 2300)}", 1.4,
                 by_snapshot=True)
        scenario(harness, client, arm, "keyboard opens over the target", f"ime={rng.randint(1300, 2700)}&bottom=1", 2.0)


def silent_block(harness, client, arm, cycles, rng):
    gone = "away=2500&ret=3500"
    for _ in range(cycles):
        scenario(harness, client, arm, "never moves (control)", "x=1", 4.3)
        scenario(harness, client, arm, "away and back after deep_link", gone, 4.3)
        scenario(harness, client, arm, "away and back, ordinary snapshot while away", gone, 4.3, middle=3.1)
        scenario(harness, client, arm, "away and back, only ordinary snapshots before", gone, 4.3, middle=3.1,
                 by_snapshot=True)
        scenario(harness, client, arm, "away and back, then slides near the tap", gone + f"&slide={rng.randint(4100, 4900)}", 4.3)


def close_block(harness, client, arm, cycles, rng):
    """The hardest silent case: the target comes back only just before the tap is asked for."""
    for _ in range(cycles):
        scenario(harness, client, arm, "away and back just before the tap", f"away=2500&ret={rng.randint(3800, 4350)}", 4.3)
        # Here the navigation check itself is still watching, so its samples can earn exposure.
        away = rng.randint(100, 900)
        scenario(harness, client, arm, "away and back during deep_link, tap at once",
                 f"away={away}&ret={away + rng.randint(150, 400)}", 0)
        scenario(harness, client, arm, "away for 20 to 90 ms during deep_link, tap at once",
                 f"away={away}&ret={away + rng.randint(20, 90)}", 0)


def race_block(harness, client, arm, cycles, rng):
    """The target jumps at a random moment within 75 ms of the expected touch, too late for any check to see."""
    for _ in range(cycles):
        scenario(harness, client, arm, "target jumps within 75 ms of the touch", f"slide={rng.randint(2915, 3065)}", 2.5)


def ticks(harness, package):
    """CPU time of a process in 10 ms ticks."""
    fields = harness.shell(f"cat /proc/$(pidof {package})/stat").rsplit(")", 1)[1].split()
    return int(fields[11]) + int(fields[12])


def cost_block(harness, client, arm, cycles):
    """What sampling after a navigation costs: CPU in the agent and app, and the wait of the next request."""
    for size in (30, 400):
        for _ in range(cycles):
            harness.open(f"reset=1&rows={size}")
            act(client, arm, "", keep=False, action="deep_link", text=link("depth=5"))
            act(client, arm, "", keep=False, action="back")
            before = [ticks(harness, p) for p in (harness.package, PROBE)]
            time.sleep(2.2)
            after = [ticks(harness, p) for p in (harness.package, PROBE)]
            for name, a, b in zip(("agent", "app"), before, after):
                rows.append({"arm": arm, "case": f"CPU ms in the {name}, 2.2 s idle after back, {size} rows",
                             "ms": (b - a) * 10, "settled": None, "error": None, "phases": {}})
            for wait in (0.3, 0.5):
                act(client, arm, "", keep=False, action="deep_link", text=link("depth=5"))
                act(client, arm, "", keep=False, action="back")
                time.sleep(wait)
                began = time.perf_counter()
                client.call("ui_snapshot", {})
                rows.append({"arm": arm, "case": f"snapshot soon after back, {size} rows", "settled": None, "error": None,
                             "ms": round((time.perf_counter() - began) * 1000, 2), "phases": {}})
            act(client, arm, "", keep=False, action="deep_link", text=link("depth=5"))
            act(client, arm, "", keep=False, action="back")
            time.sleep(3)
            act(client, arm, f"tap 3 s after back, {size} rows", action="tap", target={"text": "Go"})


def opening_block(harness, client, arm, cycles):
    """The same opening tap from an idle app, and straight after back + tap."""
    for _ in range(cycles):
        harness.open("reset=1")
        client.call("ui_snapshot", {}); time.sleep(0.7)
        count = tap(client, arm, "first tap after an ordinary snapshot", [0, 0]); time.sleep(1.5)
        act(client, arm, "opening tap, app idle for 1.5 s", action="tap", target={"text": "Open next"}); time.sleep(1.5)
        began = time.perf_counter()
        act(client, arm, "back", action="back")
        tap(client, arm, "tap after back", count)
        last = act(client, arm, "opening tap straight after back + tap", action="tap", target={"text": "Open next"})
        rows.append({"arm": arm, "case": "back + tap + opening tap, end to end", "settled": last["settled"], "error": last["error"],
                     "ms": round((time.perf_counter() - began) * 1000, 2), "phases": {}})


def one_block(harness_args, arm, index):
    harness = Harness(40, local_port=0, serial=harness_args)
    rng = random.Random(7900 + index + (100 * int(SUITE[-1]) if SUITE.startswith("race") else 0))  # both arms of a pair get the same moments
    load = os.getloadavg()
    began = time.monotonic()
    try:
        harness.adb_cmd("logcat", "-c", check=False)
        harness.open("reset=1")
        client = harness.connect(arm)
        try:
            if SUITE.startswith("timing"):
                timing_block(harness, client, arm, 4)
            elif SUITE.startswith("moving"):
                moving_block(harness, client, arm, 4, rng)
            elif SUITE == "silent-close":
                close_block(harness, client, arm, 8, rng)
            elif SUITE.startswith("race"):
                race_block(harness, client, arm, 8, rng)
            elif SUITE == "cost":
                cost_block(harness, client, arm, 2)
            elif SUITE == "opening":
                opening_block(harness, client, arm, 8)
            else:
                silent_block(harness, client, arm, 4, rng)
        finally:
            client.close()
        if SUITE == "timing":
            mcp_block(harness, arm, 4)
    except Exception as exc:
        problems.append({"arm": arm, "block": index, "error": f"{type(exc).__name__}: {str(exc)[:300]}"})
    finally:
        harness.stop()
    blocks.append({"arm": arm, "block": index, "load_before": load, "load_after": os.getloadavg(),
                   "seconds": round(time.monotonic() - began, 1)})


def spin():
    while True:
        pass


def quantile(values, part):
    values = sorted(values)
    return values[min(len(values) - 1, int(round(part * (len(values) - 1))))]


def report():
    out = [f"### {SUITE}", "", "| Case | Arm | n | p50 ms | p90 ms | min to max | geometry p50 / p90 ms | errors | unsettled | off target | exactly one hit |",
           "|---|---|---|---|---|---|---|---|---|---|---|"]
    for case in dict.fromkeys(r["case"] for r in rows):
        for arm in ARMS:
            found = [r for r in rows if r["case"] == case and r["arm"] == arm]
            if not found:
                continue
            ms = [r["ms"] for r in found]
            geometry = [r["phases"]["target.geometry"] for r in found if "target.geometry" in r["phases"]]
            checked = [r for r in found if r.get("off_target") is not None]
            out.append(f"| {case} | {arm} | {len(ms)} | {statistics.median(ms):.0f} | {quantile(ms, .9):.0f} | "
                       f"{min(ms):.0f} to {max(ms):.0f} | "
                       + (f"{statistics.median(geometry):.0f} / {quantile(geometry, .9):.0f}" if geometry else "-")
                       + f" | {sum(bool(r['error']) for r in found)} | {sum(r['settled'] is False for r in found)} | "
                       + (f"{sum(r['off_target'] for r in checked)} | {sum(bool(r['one_hit']) for r in checked)}/{len(checked)} |"
                          if checked else "- | - |"))
    for name in ("app_events_from_move_to_touch", "returned_ms_before_touch"):
        for case in dict.fromkeys(r["case"] for r in rows if name in r):
            for arm in ARMS:
                values = [r[name] for r in rows if r["case"] == case and r["arm"] == arm and r.get(name) is not None]
                if values:
                    out.append(f"\n{case}, {arm}: {name} min {min(values)}, p50 {statistics.median(values):.0f}, max {max(values)}")
    errors = {}
    for r in rows:
        if r["error"]:
            errors[(r["arm"], r["case"], r["error"][:160])] = errors.get((r["arm"], r["case"], r["error"][:160]), 0) + 1
    out += [f"\n- {n} x {arm} / {case}: {error}" for (arm, case, error), n in errors.items()]
    out += [f"\n- block problem: {p}" for p in problems]
    out.append(f"\nblocks: {[(b['arm'], b['seconds'], round(b['load_before'][0], 1)) for b in blocks]}")
    return "\n".join(out) + "\n"


class Supervisor(EmulatorSupervisor):
    def run_checks(self):
        self.tests_started = True
        os.environ["ANDROID_SERIAL"] = self.serial
        for name in ARMS + ("probe",):
            self._run("install", "-r", str(APKS / f"{name}.apk"), timeout=180)
        scales = {k: self._run("shell", "settings", "get", "global", k).stdout.strip() for k in
                  ("window_animation_scale", "transition_animation_scale", "animator_duration_scale")}
        workers = []
        if SUITE.endswith("load"):
            workers = [multiprocessing.get_context("fork").Process(target=spin, daemon=True) for _ in range(os.cpu_count())]
            for worker in workers:
                worker.start()
        try:
            longest = 0
            for index in range(5):  # base fix, fix base, base fix, ...
                pair_began = time.monotonic()
                if pair_began - STARTED + longest > BUDGET:
                    problems.append({"error": f"time budget: stopped before pair {index}"})
                    break
                turn = index // 2 % len(ARMS)  # rotate and reverse, so no arm keeps one place in the order
                for arm in (ARMS[turn:] + ARMS[:turn])[::1 if index % 2 == 0 else -1]:
                    one_block(self.serial, arm, index)
                if not rows:
                    break  # neither arm produced a sample, so more pairs would not either
                longest = max(longest, time.monotonic() - pair_began)
        finally:
            for worker in workers:
                worker.terminate()
            anr = self._run("shell", "dumpsys", "activity", "lastanr", check=False).stdout
            data = {"suite": SUITE, "animation_scales": scales, "busy_workers": len(workers), "cpus": os.cpu_count(),
                    "anr_recorded": "ANR time" in anr, "blocks": blocks, "problems": problems, "rows": rows,
                    "build": json.loads((APKS / "build.json").read_text())}
            OUT.mkdir(parents=True, exist_ok=True)
            (OUT / f"{SUITE}.json").write_text(json.dumps(data, indent=1) + "\n")
            text = report() + f"\nscales {scales}, busy workers {len(workers)} on {os.cpu_count()} CPUs, ANR recorded: {data['anr_recorded']}\n"
            (OUT / f"{SUITE}.md").write_text(text)
            print(text)


supervisor = Supervisor(sdk=sdk_root(), output_dir=OUT / "emulator", port=5554)
try:
    supervisor.start()
    supervisor.run_checks()
finally:
    supervisor.stop()
if not rows:
    raise SystemExit("no samples were recorded")
