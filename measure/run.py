"""Compare two agent builds on one CI emulator. Records samples only; it never asserts a timing.

usage: run.py SUITE     (aimed | aimed-load | natural-1.. | natural-1-load.. | busy)
Environment: SOURCE_ROOT (repository with scripts/), APK_DIR, OUT_DIR, ASHNAZG_BIN.
"""
import json, multiprocessing, os, re, statistics, subprocess, sys, time
from pathlib import Path

ROOT = Path(os.environ["SOURCE_ROOT"]).resolve()
APKS = Path(os.environ["APK_DIR"]).resolve()
OUT = Path(os.environ["OUT_DIR"]).resolve()
sys.path.insert(0, str(ROOT))
from scripts.ci_emulator import EmulatorSupervisor, sdk_root
from scripts.harness import DeviceHarness
from scripts.integration import IntegrationFailure, RpcClient, RpcFailure, verify_change_during_snapshot

SUITE = sys.argv[1]
PROBE = "dev.ashnazg.waitprobe"
# "fresh" is the fix plus a cache clear before each repeated snapshot: a diagnostic, not part of the pull request.
ARMS = ("base", "fix", "fresh") if SUITE.startswith("cause") else ("base", "fix")
PACKAGE = {"base": "dev.ashnazg.wtb", "fix": "dev.ashnazg.wtf", "fresh": "dev.ashnazg.wtc"}
BUDGET = float(os.environ.get("BUDGET_SECONDS", "1500"))
STARTED = time.monotonic()
rows, blocks, problems = [], [], []
run_number = 0
ROWS = {"small": 10, "large": 400, "medium": 60}
SIZES = ("small", "large")


class Harness(DeviceHarness):
    def shell(self, *args):
        return self.adb_cmd("shell", *args, timeout=60).stdout

    def connect(self, arm):
        self.package = PACKAGE[arm]
        for _ in range(60):
            if not self.shell("ps -A -o NAME | grep dev.ashnazg.wt[bfc]$ || true").strip():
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
        """The probe's own log for one screen: {round: {what: uptime ms}}."""
        text = self.adb_cmd("logcat", "-d", "-v", "raw", "-s", "WAITPROBE:I", timeout=60).stdout
        found = {}
        for m in re.finditer(rf"^run={run} round=(\d+) t=(\d+) (\w+)$", text, re.M):
            found.setdefault(int(m[1]), {})[m[3]] = int(m[2])
        return found

    def clock_offset(self):
        """Host monotonic ms minus device uptime ms, from the fastest of eight reads. Good to about 10 ms."""
        best = None
        for _ in range(8):
            a = time.monotonic() * 1000
            up = float(self.shell("cat", "/proc/uptime").split()[0]) * 1000
            b = time.monotonic() * 1000
            if best is None or b - a < best[0]:
                best = (b - a, (a + b) / 2 - up)
        return best[1]


def new_run():
    global run_number
    run_number += 1
    return run_number


def link(query):
    return "waitprobe://home?" + query


def rounds(harness, client, arm, case, size, query, count, seed, wait=False, timeout=2000):
    """Tap Start and wait for the result, count times on one screen."""
    run = new_run()
    offset = harness.clock_offset()
    harness.open(f"run={run}&rows={ROWS[size]}&seed={seed}&{query}")
    client.call("ui_snapshot", {}); time.sleep(0.5)
    made = []
    for n in range(1, count + 1):
        row = {"arm": arm, "case": case, "size": size, "run": run, "round": n, "timeout": timeout, "error": None}
        target = {"text": f"Ready {n}"}
        try:
            if wait:
                client.call("ui_act", {"action": "tap", "target": {"text": "Start"}})
                if "arm=" in query:
                    time.sleep(0.8)  # the probe arms itself 600 ms after the tap
                began = time.monotonic()
                got = client.call("ui_wait", {"condition": "visible", "target": target, "timeoutMs": timeout})
                row["matched"], row["reported_ms"] = got["matched"], got["elapsedMs"]
            else:
                began = time.monotonic()
                got = client.call("ui_act", {"action": "tap", "target": {"text": "Start"},
                                             "expect": {"visible": target, "timeoutMs": timeout}})["postcondition"]
                row["matched"], row["reported_ms"] = got["matched"], got.get("elapsedMs", timeout)
        except RpcFailure as exc:
            row["error"] = str(exc)[:200]
        replied = time.monotonic()
        row["call_ms"], row["replied"] = round((replied - began) * 1000, 1), replied * 1000 - offset
        made.append(row)
        if "hold" in query:
            time.sleep(0.2)
    notes = harness.notes(run)
    for row in made:
        seen = notes.get(row["round"], {})
        row["app"] = seen
        if "change" in seen:
            row["after_change_ms"] = round(row["replied"] - seen["change"], 1)
        # The wait ran to its deadline although the app had changed at least 200 ms before that.
        late = row.get("reported_ms") is not None and row["reported_ms"] >= row["timeout"] - 5
        row["ran_to_deadline"] = bool(late and row.get("after_change_ms", 0) > 200)
    rows.extend(made)


def aimed_block(harness, client, arm, seed):
    for size in SIZES:
        rounds(harness, client, arm, "aimed, expect after a tap", size, "read=1", 6, seed)
        rounds(harness, client, arm, "aimed, ui_wait", size, "read=1&arm=600", 6, seed, wait=True)
        rounds(harness, client, arm, "aimed, message shown for 800 ms, expect", size, "read=1&hold=800", 6, seed)


def natural_block(harness, client, arm, seed):
    for size in SIZES:
        rounds(harness, client, arm, "unaimed, one change", size, "steps=1", 10, seed)
        rounds(harness, client, arm, "unaimed, two changes 0 to 200 ms apart", size, "steps=2", 10, seed)


def cause_block(harness, client, arm, seed):
    """Separates a missed event from a stale cache: the result is in the batch being read (row 0) or read long before (row 200)."""
    for at in (0, 200):
        rounds(harness, client, arm, f"change while row {at} is read, expect", "large", f"read=1&at={at}", 8, seed)
        rounds(harness, client, arm, f"change while row {at} is read, message shown for 2500 ms", "large",
               f"read=1&hold=2500&at={at}", 5, seed)


def screens_block(harness, client, arm, seed):
    """Unaimed changes again, through ui_wait, and on a screen of ordinary length."""
    for size in ("medium", "large"):
        rounds(harness, client, arm, "unaimed, two changes, ui_wait", size, "steps=2", 10, seed, wait=True)
    for steps in (1, 2):
        rounds(harness, client, arm, f"unaimed, {steps} change(s), expect", "medium", f"steps={steps}", 10, seed)


def events_block(harness, client, arm):
    """Snapshots taken against events actually sent, while a condition never holds."""
    for kind, query in {"text change every 16 ms": "tick=16", "an event every 5 ms": "tick=5&raw=1"}.items():
        for _ in range(4):
            run = new_run()
            harness.adb_cmd("logcat", "-c", check=False)
            harness.open(f"run={run}&rows=10&{query}")
            first = client.call("ui_snapshot", {})["snapshotId"]
            offset = harness.clock_offset()
            before = ticks(harness, harness.package)
            began = time.monotonic() * 1000
            got = client.call("ui_wait", {"condition": "visible", "target": {"text": "Never"}, "timeoutMs": 3000})
            ended = time.monotonic() * 1000
            used = ticks(harness, harness.package) - before
            time.sleep(1.5)  # shows whether events come back by themselves
            text = harness.adb_cmd("logcat", "-d", "-v", "raw", "-s", "WAITPROBE:I", timeout=60).stdout
            log = harness.adb_cmd("logcat", "-d", "-v", "raw", "-s", "WAITDIAG:I", timeout=60).stdout.splitlines()
            received = [int(m[1]) for m in re.finditer(r"^event t=(\d+)", "\n".join(log), re.M)]
            start, end = began - offset, ended - offset
            sent = sum(began - offset <= int(m[1]) <= ended - offset
                       for m in re.finditer(rf"^run={run} round=\d+ t=(\d+) event$", text, re.M))
            rows.append({"arm": arm, "case": "never holds: " + kind, "size": "small", "error": None, "events_sent": sent,
                         "snapshots": got["snapshot"]["snapshotId"] - first, "agent_cpu_ms": used,
                         "events_received": sum(start <= t <= end for t in received),
                         "received_at": [round(t - start) for t in received][-400:] if got["snapshot"]["snapshotId"] - first < 20 else None,
                         "log": [line for line in log if not line.startswith("event")][:60],
                         "over_timeout_ms": round(ended - began - 3000, 1)})


def regression_block(harness, client, arm):
    """The pull request's own integration check, unchanged, against either agent."""
    for _ in range(3):
        harness.shell("am", "force-stop", "dev.ashnazg.fixture")
        began, error = time.monotonic(), None
        try:
            seen = verify_change_during_snapshot(client, harness)
        except IntegrationFailure as exc:
            seen, error = str(exc)[:300], type(exc).__name__
        rows.append({"arm": arm, "case": "regression check", "size": "large", "error": error, "seen": seen,
                     "check_seconds": round(time.monotonic() - began, 1)})


def ticks(harness, package):
    fields = harness.shell(f"cat /proc/$(pidof {package})/stat").rsplit(")", 1)[1].split()
    return (int(fields[11]) + int(fields[12])) * 10


def busy_block(harness, client, arm):
    """A condition that never holds, while events arrive at different rates."""
    kinds = {"no events": "x=1", "text change every 100 ms": "tick=100", "text change every 16 ms": "tick=16",
             "an event every 5 ms": "tick=5&raw=1"}
    for size in SIZES:
        for kind, query in kinds.items():
            harness.open(f"run={new_run()}&rows={ROWS[size]}&{query}")
            first = client.call("ui_snapshot", {})["snapshotId"]
            time.sleep(0.5)
            before = [ticks(harness, p) for p in (harness.package, PROBE)]
            began = time.monotonic()
            got = client.call("ui_wait", {"condition": "visible", "target": {"text": "Never"}, "timeoutMs": 3000})
            wall = (time.monotonic() - began) * 1000
            after = [ticks(harness, p) for p in (harness.package, PROBE)]
            rows.append({"arm": arm, "case": "busy: " + kind, "size": size, "matched": got["matched"], "error": None,
                         "snapshots_per_s": round((got["snapshot"]["snapshotId"] - first) / wall * 1000, 1),
                         "agent_cpu_percent": round((after[0] - before[0]) / wall * 100),
                         "app_cpu_percent": round((after[1] - before[1]) / wall * 100),
                         "over_timeout_ms": round(wall - 3000, 1)})
    # The caller goes away during a wait: how long until the next caller is served, and until the agent can be stopped?
    for kind in ("no events", "an event every 5 ms"):
        harness.open(f"run={new_run()}&rows=10&{kinds[kind]}")
        time.sleep(0.5)
        other = RpcClient(harness.token, timeout=20, local_port=harness.local_port)
        gone = RpcClient(harness.token, timeout=20, local_port=harness.local_port)
        other.call("ping")
        gone.call("ping")
        began = time.monotonic()
        gone.send("ui_wait", {"condition": "visible", "target": {"text": "Never"}, "timeoutMs": 3000})
        time.sleep(0.3)
        gone.close()
        other.call("ui_snapshot", {})
        rows.append({"arm": arm, "case": "caller gone after 0.3 s of a 3 s wait: " + kind, "size": "small", "error": None,
                     "next_served_ms": round((time.monotonic() - began) * 1000, 1)})
        other.close()


def one_block(serial, arm, index):
    harness = Harness(40, local_port=0, serial=serial)
    load, began = os.getloadavg(), time.monotonic()
    digits = re.sub(r"\D", "", SUITE)
    seed = 1000 * int(digits or 0) + index  # both arms of a pair get the same moments
    try:
        harness.adb_cmd("logcat", "-c", check=False)
        harness.open("rows=10")
        client = harness.connect(arm)
        try:
            if SUITE.startswith("regression"):
                regression_block(harness, client, arm)
            elif SUITE.startswith("cause"):
                cause_block(harness, client, arm, seed)
            elif SUITE.startswith("screens"):
                screens_block(harness, client, arm, seed)
            elif SUITE.startswith("events"):
                events_block(harness, client, arm)
            elif SUITE.startswith("aimed"):
                aimed_block(harness, client, arm, seed)
            elif SUITE.startswith("natural"):
                natural_block(harness, client, arm, seed)
            else:
                busy_block(harness, client, arm)
        finally:
            client.close()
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
    out = [f"### {SUITE}", ""]
    timed = [r for r in rows if "timeout" in r]
    if timed:
        out += ["| Case | Screen | Arm | n | reply after the change, p50 / p90 / p99 / max ms | ran to the deadline | not matched | errors | no change logged |",
                "|---|---|---|---|---|---|---|---|---|"]
    for case, size in dict.fromkeys((r["case"], r["size"]) for r in timed):
        for arm in ARMS:
            found = [r for r in timed if (r["case"], r["size"], r["arm"]) == (case, size, arm)]
            if found:
                ms = [r["after_change_ms"] for r in found if "after_change_ms" in r] or [0]
                out.append(f"| {case} | {size} | {arm} | {len(found)} | " + " / ".join(f"{quantile(ms, q):.0f}" for q in (.5, .9, .99, 1))
                           + f" | {sum(r['ran_to_deadline'] for r in found)} | {sum(r.get('matched') is False for r in found)}"
                           + f" | {sum(bool(r['error']) for r in found)} | {sum('change' not in r['app'] for r in found)} |")
    for name in ("check_seconds", "events_received", "events_sent", "snapshots", "agent_cpu_ms", "snapshots_per_s", "agent_cpu_percent", "app_cpu_percent", "over_timeout_ms", "next_served_ms"):
        for case, size in dict.fromkeys((r["case"], r["size"]) for r in rows if name in r):
            line = {arm: [r[name] for r in rows if (r["case"], r["size"], r["arm"]) == (case, size, arm) and name in r] for arm in ARMS}
            out.append(f"\n{name}, {case}, {size}: " + ", ".join(
                f"{arm} p50 {statistics.median(v)} max {max(v)} (n {len(v)})" for arm, v in line.items() if v))
    out += [f"\n- error {r['arm']} / {r['case']}: {r['error']} {r.get('seen', '')}" for r in rows if r["error"]][:40]
    out += [f"\n- block problem: {p}" for p in problems]
    out.append(f"\nblocks: {[(b['arm'], b['seconds'], round(b['load_before'][0], 1)) for b in blocks]}")
    return "\n".join(out) + "\n"


class Supervisor(EmulatorSupervisor):
    def run_checks(self):
        self.tests_started = True
        os.environ["ANDROID_SERIAL"] = self.serial
        for name in ARMS + ("probe", "fixture"):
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
