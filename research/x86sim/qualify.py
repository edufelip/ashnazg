#!/usr/bin/env python3
"""Qualify a serial x86Sim batch from its log and per-trial receipts.

Usage:
  python3 qualify.py BATCH.log --count N [--guest] [--extended-guest] [--expect-meer-sha256 HEX] [--expect-hermes-sha256 HEX]

  python3 qualify.py BATCH.log --count N --profile NAME --expect-app-sha256 HEX --expect-hermes-sha256 HEX

Profile qualification checks the registered app and its complete visibility and tap journey.
Both hashes are required, and the trial must have no network or screenshot commands.

Read-only and stdlib-only. Every trial block in BATCH.log is checked in run order, including
failed, incomplete and retried attempts. The batch qualifies only when it lists exactly N trials
and each one is a clean, distinct pass. Prints JSON. The output never contains receipt contents,
raw command lines, run paths or device names; violations are named by check only.

With --guest, each trial must also be a passing run of research/x86sim/flows/ci-guest-smoke.json:
the flow must finish (flow_done) before the device is stopped; its journey must be exactly the
twelve steps of that flow, all passing; result.json and journey-evidence.json must agree; the
targets, DNS and stream evidence and the three screenshots must be positive; and the device
commands must match the journey. Flow durations are reported only for a qualified batch.
Add --require-dev-ready to reject legacy journeys without both the host health probe
and the app's own successful configuration GET. When present, both are always checked.

With --extended-guest (implies --guest --require-dev-ready), each trial must instead be a passing run of
flows/ci-guest-extended.json, the 55-step ios-linux-sim-guest-smoke flow. Its steps, targets, five
screenshots, DNS and stream evidence are checked as --guest checks them, and its tap and screenshot
commands must also occur in the flow's exact order.
Exit status: 0 qualified, 1 not qualified or log unreadable, 2 usage error.
"""

import argparse
import hashlib
import json
import math
import re
import sys
from statistics import median
from collections import Counter, namedtuple
from pathlib import Path

STAGES = ("preflight", "created", "booted", "services_ready", "install_requested",
          "installed", "launch_requested", "launch_returned", "foreground", "test_ready",
          "stopped", "cleaned")
RECEIPTS = ("result.json", "commands.jsonl", "metrics.jsonl", "app-state.json",
            "install.log", "launch.log")
HASH_KEYS = ("Meer", "main.jsbundle")
BUNDLE = "com.edufelip.meer.dev"
LOGIN = "login-guest-cta"

# --guest: ci-guest-smoke.json runs between test_ready and stopped, and writes its own receipts.
GUEST_FLOW = "ci-guest-smoke"
GUEST_STAGES = STAGES[:STAGES.index("stopped")] + ("flow_done",) + STAGES[STAGES.index("stopped"):]
GUEST_RECEIPTS = ("journey-evidence.json", "01-login.png", "02-guest-feed.png", "03-categories.png")
# The contract is the flow file itself: (action, evidence name, expected target). Tests pin it to the file.
GUEST_JOURNEY = (
    ("assert_visible", "assert_visible:login-guest-cta", ("login-guest-cta",)),
    ("screenshot", "01-login", None),
    ("tap_id", "tap_id:login-guest-cta", ("login-guest-cta",)),
    ("wait_dns", "wait_dns:storage.googleapis.com", ("storage.googleapis.com",)),
    ("assert_visible", "assert_visible:home-location-place", ("home-location-place",)),
    ("assert_visible", "assert_visible:tab-categories", ("tab-categories",)),
    ("screenshot", "02-guest-feed", None),
    ("tap_id", "tap_id:tab-categories", ("tab-categories",)),
    ("assert_visible", "assert_visible:categories-list", ("categories-list",)),
    ("screenshot", "03-categories", None),
    ("assert_dns", "assert_dns:api.dev.guiabrecho.com.br,storage.googleapis.com",
     ("api.dev.guiabrecho.com.br", "storage.googleapis.com")),
    ("assert_stream", "assert_stream", None),
)
# --extended-guest: flows/ci-guest-extended.json, a copy of the 55-step ios-linux-sim-guest-smoke flow.
# The tests pin this contract, and the file's SHA-256, to that file.
EXTENDED_FLOW = "ci-guest-extended"
EXTENDED_RECEIPTS = GUEST_RECEIPTS + ("04-favorites.png", "05-profile.png")
GUEST_EXTENDED_JOURNEY = (
    ("assert_visible", "assert_visible:login-guest-cta", ("login-guest-cta",)),
    ("screenshot", "01-login", None),
    ("tap_id", "tap_id:login-guest-cta", ("login-guest-cta",)),
    ("wait_dns", "wait_dns:storage.googleapis.com", ("storage.googleapis.com",)),
    ("assert_visible", "assert_visible:home-location-place", ("home-location-place",)),
    ("assert_visible", "assert_visible:tab-categories", ("tab-categories",)),
    ("screenshot", "02-guest-feed", None),
    ("tap_id", "tap_id:tab-categories", ("tab-categories",)),
    ("assert_visible", "assert_visible:categories-list", ("categories-list",)),
    ("screenshot", "03-categories", None),
    ("tap_id", "tap_id:tab-favorites", ("tab-favorites",)),
    ("assert_visible", "assert_visible:favorites-guest-state", ("favorites-guest-state",)),
    ("screenshot", "04-favorites", None),
    ("tap_id", "tap_id:tab-profile", ("tab-profile",)),
    ("assert_visible", "assert_visible:profile-guest-login-cta", ("profile-guest-login-cta",)),
    ("tap_id", "tap_id:tab-categories", ("tab-categories",)),
    ("tap_id", "tap_id:tab-home", ("tab-home",)),
    ("tap_id", "tap_id:tab-favorites", ("tab-favorites",)),
    ("tap_id", "tap_id:tab-profile", ("tab-profile",)),
    ("tap_id", "tap_id:tab-categories", ("tab-categories",)),
    ("tap_id", "tap_id:tab-home", ("tab-home",)),
    ("tap_id", "tap_id:tab-favorites", ("tab-favorites",)),
    ("tap_id", "tap_id:tab-profile", ("tab-profile",)),
    ("tap_id", "tap_id:tab-categories", ("tab-categories",)),
    ("tap_id", "tap_id:tab-home", ("tab-home",)),
    ("tap_id", "tap_id:tab-favorites", ("tab-favorites",)),
    ("tap_id", "tap_id:tab-profile", ("tab-profile",)),
    ("tap_id", "tap_id:tab-categories", ("tab-categories",)),
    ("tap_id", "tap_id:tab-home", ("tab-home",)),
    ("tap_id", "tap_id:tab-favorites", ("tab-favorites",)),
    ("tap_id", "tap_id:tab-profile", ("tab-profile",)),
    ("tap_id", "tap_id:tab-categories", ("tab-categories",)),
    ("tap_id", "tap_id:tab-home", ("tab-home",)),
    ("tap_id", "tap_id:tab-favorites", ("tab-favorites",)),
    ("tap_id", "tap_id:tab-profile", ("tab-profile",)),
    ("tap_id", "tap_id:tab-categories", ("tab-categories",)),
    ("tap_id", "tap_id:tab-home", ("tab-home",)),
    ("tap_id", "tap_id:tab-favorites", ("tab-favorites",)),
    ("tap_id", "tap_id:tab-profile", ("tab-profile",)),
    ("tap_id", "tap_id:tab-categories", ("tab-categories",)),
    ("tap_id", "tap_id:tab-home", ("tab-home",)),
    ("tap_id", "tap_id:tab-favorites", ("tab-favorites",)),
    ("tap_id", "tap_id:tab-profile", ("tab-profile",)),
    ("tap_id", "tap_id:tab-categories", ("tab-categories",)),
    ("tap_id", "tap_id:tab-home", ("tab-home",)),
    ("tap_id", "tap_id:tab-favorites", ("tab-favorites",)),
    ("tap_id", "tap_id:tab-profile", ("tab-profile",)),
    ("assert_visible", "assert_visible:profile-header", ("profile-header",)),
    ("assert_visible", "assert_visible:profile-scroll", ("profile-scroll",)),
    ("assert_visible", "assert_visible:profile-guest-login-cta", ("profile-guest-login-cta",)),
    ("screenshot", "05-profile", None),
    ("tap_id", "tap_id:tab-home", ("tab-home",)),
    ("assert_visible", "assert_visible:home-location-place", ("home-location-place",)),
    ("assert_dns", "assert_dns:api.dev.guiabrecho.com.br,storage.googleapis.com",
     ("api.dev.guiabrecho.com.br", "storage.googleapis.com")),
    ("assert_stream", "assert_stream", None),
)
# A profile names the flow a trial must be a passing run of. --guest and --extended-guest share one
# checker. ordered_calls adds the exact tap and screenshot command order, which only the extended
# profile enforces, so --guest verdicts stay as they were.
Profile = namedtuple("Profile", "label journey receipts ordered_calls")
GUEST_PROFILE = Profile(GUEST_FLOW, GUEST_JOURNEY, GUEST_RECEIPTS, False)
EXTENDED_PROFILE = Profile(EXTENDED_FLOW, GUEST_EXTENDED_JOURNEY, EXTENDED_RECEIPTS, True)
GUEST_STEP_KEYS = frozenset({"index", "action", "name", "status", "elapsed_s", "details"})
GUEST_MIN_HTTP_200 = 5
API_HOST = "api.dev.guiabrecho.com.br"
GUEST_DNS_LIMITATION = ("The launcher DNS log does not say where a positive answer came from, "
                        "so an /etc/hosts answer reads the same as a DNS answer.")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JOURNEY_SLACK_S = 0.05  # step timers and the flow timer are read at different moments
# trial.py writes these only on an error path; any of them disqualifies a trial.
ERROR_KEYS = ("error", "failure", "install_error", "capture_error", "diagnostic_errors")
# Verbs trial.py issues against one device. Anything else is reported as "other".
VERBS = ("check", "start", "stop", "device create", "device delete", "device list", "wait",
         "gpu", "listapps", "install", "launch", "app-state", "snapshot", "net", "terminate",
         "screenshot")
# Each of these must run exactly once, in this order, before the post-cleanup device list.
ORDER = ("device create", "start", "install", "launch", "stop", "device delete")
RUN_NAME = re.compile(r"ax[0-9a-f]{4}")
SHA256 = re.compile(r"[0-9a-f]{64}")
STAGE_LINE = re.compile(r"([a-z_]+) ([0-9]+(?:\.[0-9]+)?)")


class Unreadable(Exception):
    """A receipt that is missing, unreadable or not valid JSON."""


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Unreadable(f"{path.name} is unreadable") from None


def read_jsonl(path):
    try:
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    except (OSError, ValueError):
        raise Unreadable(f"{path.name} is unreadable") from None


def is_plain_file(path):
    return path.is_file() and not path.is_symlink()


def verb(args):
    """The verb trial.py issued, e.g. 'install' for --phone commands or 'device delete'."""
    if args[:1] == ["--phone"]:
        return args[2] if len(args) > 2 else ""
    if args[:1] == ["device"]:
        return "device " + args[1] if len(args) > 1 else "device"
    return args[0] if args else ""


def label(name):
    return name if name in VERBS else "other"


def parse_log(text):
    """Split the batch log into trial blocks, in run order. Lines outside a block are kept."""
    blocks, stray = [], []
    for line in text.splitlines():
        if line.startswith("/"):
            blocks.append({"path": line, "stages": [], "extra": []})
        elif not blocks:
            stray.append(line)
        else:
            match = STAGE_LINE.fullmatch(line)
            if match:
                blocks[-1]["stages"].append(match.groups())
            else:
                blocks[-1]["extra"].append(line)
    return blocks, stray


def check_result(result, name, logged, problems, order=STAGES, app_profile=None):
    """Check the result receipt against the log. Returns (Meer, Hermes) hashes, or None."""
    if result.get("result") != "pass":
        problems.append("trial did not pass")
    for key in ERROR_KEYS:
        if key in result:
            problems.append(f"receipt records {key}")
    if result.get("device") != name:
        problems.append("receipt names a different device than its run directory")
    stages = result.get("stages")
    numeric = isinstance(stages, dict) and all(
        isinstance(t, (int, float)) and not isinstance(t, bool) for t in stages.values())
    if app_profile and numeric and not all(_seconds(t) for t in stages.values()):
        numeric = False
    if not numeric or tuple(stages) != order:
        problems.append("receipt stages are not one clean trial")
    else:
        times = [stages[s] for s in order]
        if times != sorted(times):
            problems.append("receipt timestamps out of order")
        if dict(logged) != {s: float(stages[s]) for s in order}:
            problems.append("log timestamps disagree with receipt")
    hash_keys = HASH_KEYS
    target = LOGIN
    if app_profile:
        target = app_profile["target"]
        executable = result.get("executable")
        if result.get("profile") != app_profile["name"] or result.get("bundle") != app_profile["bundle"]:
            problems.append("receipt profile or bundle does not match")
        if (not isinstance(executable, str) or not executable or executable in (".", "..", "main.jsbundle")
                or "/" in executable or "\x00" in executable):
            problems.append("receipt executable filename is invalid")
            return None
        hash_keys = (executable, "main.jsbundle")
    hashes = result.get("sha256")
    if not isinstance(hashes, dict) or set(hashes) != set(hash_keys) or not all(
            isinstance(h, str) and SHA256.fullmatch(h) for h in hashes.values()):
        problems.append("binary hashes missing or malformed")
        hashes = None
    seen = result.get("last_visible_ids")
    if result.get("visible_targets") != [target] or not isinstance(seen, list) or target not in seen:
        problems.append("profile target was not verified" if app_profile else
                        "no login evidence: guest login button was not the verified target")
    return tuple(hashes[k] for k in hash_keys) if hashes else None


def foreground(doc, name, bundle=BUNDLE):
    if not isinstance(doc, dict) or doc.get("phone") != name or doc.get("locked") is True:
        return False
    apps = doc.get("apps")
    for app in apps if isinstance(apps, list) else []:
        procs = app.get("processes") if isinstance(app, dict) else None
        if (isinstance(app, dict) and app.get("bundle_id") == bundle and app.get("installed") is True
                and app.get("running") is True and isinstance(procs, list)
                and any(isinstance(p, dict) and p.get("state") == "foreground" for p in procs)):
            return True
    return False


def check_commands(rows, name, problems, bundle=BUNDLE):
    """Check exit statuses, single lifecycle, cleanup order and that one device was targeted."""
    verbs, failed, targets = [], set(), set()
    for row in rows:
        args = row.get("args") if isinstance(row, dict) else None
        if (not isinstance(args, list) or not args or not all(isinstance(a, str) for a in args)
                or type(row.get("rc")) is not int):
            problems.append("command receipt is malformed")
            return
        verbs.append(verb(args))
        if row["rc"] != 0:
            failed.add(label(verb(args)))
        if args[0] in ("--phone", "start", "stop"):
            targets.add(args[1] if len(args) > 1 else None)
        elif verb(args) == "device create":
            targets.add(args[-1])
            if args != ["device", "create", "--model", "iPhone 17 Pro", name]:
                problems.append("unexpected device model or creation options")
        elif verb(args) == "device delete":
            targets.add(args[2] if len(args) > 2 else None)
        if verb(args) == "launch" and args != ["--phone", name, "launch", "--oslog", bundle]:
            problems.append("unexpected launch target")
    if verbs[:1] != ["check"] or verbs.count("check") != 1:
        problems.append("expected one initial host check")
    if failed:
        problems.append("command exit status not 0: " + ", ".join(sorted(failed)))
    if targets != {name}:
        problems.append("commands target another device")
    counts = Counter(verbs)
    for v in ORDER:
        if counts[v] != 1:
            problems.append(f"{label(v)} ran {counts[v]} times, expected once")
    if all(counts[v] == 1 for v in ORDER):
        positions = [verbs.index(v) for v in ORDER]
        if positions != sorted(positions):
            problems.append("lifecycle commands out of order")
        if "listapps" not in verbs[positions[1]:positions[2]] or "listapps" not in verbs[positions[2]:positions[3]]:
            problems.append("missing pre-install or post-install registration check")
        observed = verbs[positions[3]:positions[4]]
        if "app-state" not in observed or "snapshot" not in observed:
            problems.append("missing foreground or login observation")
    if not verbs or verbs[-1] != "device list":
        problems.append("no device list after cleanup")


def check_metrics(rows, problems):
    times = [r.get("t") if isinstance(r, dict) else None for r in rows]
    if not times or not all(type(t) in (int, float) and math.isfinite(t) and t >= 0 for t in times) \
            or times != sorted(times):
        problems.append("metrics samples missing or out of order")
        return
    scoped = [r for r in rows if r.get("scope")]
    if not scoped or any(r.get("memory.max") != str(12 << 30) or r.get("memory.swap.max") != "0"
                         or r.get("memory.swap.current") != "0" for r in scoped):
        problems.append("missing or inconsistent device memory and swap limits")
    if any(type(r.get("available")) is not int or r["available"] < 6 << 30 for r in rows):
        problems.append("missing or insufficient host reserve")


def _seconds(value):
    return type(value) in (int, float) and 0 <= value <= sys.float_info.max


def _count(value, least):
    return type(value) is int and value >= least


def _zero(value):
    return type(value) is int and value == 0


def _screenshot_fault(run, name, details, shots):
    """Name what a screenshot step fails to prove, or None. shots collects earlier digests."""
    if set(details) != {"file", "sha256", "changed"} or details["file"] != name + ".png":
        return "screenshot is not the expected file"
    try:
        data = (run / (name + ".png")).read_bytes()
    except OSError:
        return "screenshot is unreadable"
    if not data.startswith(PNG_MAGIC):  # an empty file fails here too
        return "screenshot is empty or not a PNG"
    digest = hashlib.sha256(data).hexdigest()
    if details["sha256"] != digest:
        return "screenshot hash differs from its file"
    # The first screenshot has nothing to compare with; each later one must differ from the one before.
    if details["changed"] is not (None if not shots else True):
        return "screenshot change flag is wrong"
    if digest in shots:
        return "screenshot repeats an earlier one"
    shots.append(digest)
    return None


def _dns_fault(target, details):
    if set(details) != {"hosts", "launcher_dns_log_present", "limitations"}:
        return "DNS evidence is not positive"
    hosts = details["hosts"]
    if not isinstance(hosts, list) or [h.get("host") if isinstance(h, dict) else None
                                       for h in hosts] != list(target):
        return "DNS hosts are not the expected ones"
    if details["launcher_dns_log_present"] is not True or details["limitations"] != [GUEST_DNS_LIMITATION]:
        return "DNS evidence is not positive"
    for host in hosts:
        if (set(host) != {"host", "http_2xx", "reachable", "dns_queries", "dns_answers"}
                or host["reachable"] is not True or not _count(host["http_2xx"], 1)
                or not _count(host["dns_queries"], 1) or not _count(host["dns_answers"], 1)):
            return "DNS evidence is not positive"
    return None


def _probe_fault(health):
    if not isinstance(health, list) or not health or any(
            not isinstance(p, dict) or p.get("ready") is not False for p in health[:-1]):
        return "DEV health attempts are missing or inconsistent"
    last = health[-1]
    if not (isinstance(last, dict) and set(last) == {"ready", "rc", "status", "dns_s", "total_s"}
            and last["ready"] is True and _zero(last["rc"]) and last["status"] == 200
            and _seconds(last["dns_s"]) and _seconds(last["total_s"])
            and last["dns_s"] <= last["total_s"] < 2):
        return "DEV health probe did not meet the readiness budget"
    return None


def _dev_fault(health, stream, run):
    """Independently check the host readiness and the app's own response budget."""
    fault = _probe_fault(health)
    if fault:
        return fault
    config = stream.get("dev_config")
    if not (isinstance(config, dict) and set(config) == {"requests", "verified"}
            and config["verified"] is True and isinstance(config["requests"], list)
            and 0 < len(config["requests"]) <= stream["api_host"]["http_200"]
            and all(isinstance(q, dict) and set(q) == {"http_200", "duration_ms"}
                    and q["http_200"] is True and _seconds(q["duration_ms"])
                    and q["duration_ms"] < 5000 for q in config["requests"])):
        return "Meer configuration GET missing, failed or late"
    try:
        logs = 0
        for path in run.glob("oslog.Meer.*.log"):
            if is_plain_file(path) and path.stat().st_size:
                logs += 1
                with path.open("rb") as lines:
                    if any(b"Code=-1001" in line or re.search(rb"CAMetalLayer.*nil", line)
                           for line in lines):
                        return "retained app log contradicts the clean stream"
    except OSError:
        return "app log unreadable"
    if logs < stream["app_log_files"]:
        return "non-empty app log missing from receipts"
    return None


def _stream_fault(details):
    keys = {"records", "http_200", "api_host", "timeouts_1001", "mock_excluded",
            "app_log_files", "metal_nil", "app_timeouts_1001", "checks"}
    if set(details) - {"dev_config"} != keys:
        return "stream evidence is incomplete"
    if details["checks"] != {"min_http_200": "pass", "max_timeout_1001": "pass", "max_metal_nil": "pass"}:
        return "stream checks did not all pass"
    if not _count(details["http_200"], GUEST_MIN_HTTP_200):
        return "fewer than five real HTTP 200 responses"
    if not _count(details["records"], details["http_200"]):
        return "stream counts are contradictory"
    api = details["api_host"]
    if not (isinstance(api, dict) and set(api) == {"host", "http_200"} and api["host"] == API_HOST
            and _count(api["http_200"], 1)):
        return "API host has no real HTTP 200 response"
    if api["http_200"] > details["http_200"] or not _zero(details["mock_excluded"]):
        return "contradictory API count or mocked traffic"
    if not (_zero(details["timeouts_1001"]) and _zero(details["app_timeouts_1001"])):
        return "Code=-1001 seen in the stream"
    if not _count(details["app_log_files"], 1):
        return "no non-empty app log evidence"
    if not _zero(details["metal_nil"]):
        return "CAMetalLayer nil seen or not checked"
    return None


def check_guest_flow(result, evidence, run, problems, profile, require_dev_ready=False):
    """Check the journey against the profile's flow. Returns its steps, or None when they are not that flow."""
    steps = result.get("journey")
    if not isinstance(steps, list):
        problems.append("result receipt has no journey")
        return None
    if not isinstance(evidence, dict) or set(evidence) != {"steps"} or evidence["steps"] != steps:
        problems.append("journey evidence differs from the result receipt")
    journey = profile.journey
    in_order = len(steps) == len(journey) and all(
        isinstance(s, dict) and set(s) - {"error"} == GUEST_STEP_KEYS
        and type(s["index"]) is int and s["index"] == i and s["action"] == action and s["name"] == name
        for i, (s, (action, name, _)) in enumerate(zip(steps, journey)))
    if not in_order:
        problems.append(f"journey does not match {profile.label}")
        return None
    shots = []
    for index, (step, (action, name, target)) in enumerate(zip(steps, journey)):
        if step["status"] != "pass" or "error" in step:
            problems.append(f"journey step {index} did not pass")
            continue
        details = step["details"]
        if not isinstance(details, dict):
            problems.append("journey details are malformed")
            continue
        if action == "assert_visible":
            proves = set(details) <= {"matched", "source"} and details.get("matched") == list(target)
            if profile.ordered_calls and details.get("source") == "visible guest content":
                # Check the rendered alternative independently of the live adapter.
                variants = {
                    "favorites-guest-state": ("favorites-login-cta", [
                        ["Favorites", "Sign in to see your favorites"],
                        ["Favoritos", "Inicia sesión para ver tus favoritos"],
                        ["Favoritos", "Entre para ver seus favoritos"]]),
                    "profile-header": ("profile-guest-login-cta", [
                        ["Profile", "Guest"], ["Perfil", "Visitante"]]),
                }
                cta, titles = variants.get(target[0], (None, []))
                proves = (set(details) == {"source", "matched", "titles"} and
                          details["matched"] == [cta] and details["titles"] in titles)
            fault = None if proves else "visible target is not the expected one"
        elif action == "tap_id":
            ref = details.get("ref")
            proves = set(details) == {"id", "ref"} and details["id"] == target[0] and isinstance(ref, str) and ref
            fault = None if proves else "tapped target is not the expected one"
        elif action == "screenshot":
            fault = _screenshot_fault(run, name, details, shots)
        elif action in ("wait_dns", "assert_dns"):
            fault = _dns_fault(target, details)
        else:
            fault = _stream_fault(details)
            if not fault and (require_dev_ready or "dev_health" in result or "dev_config" in details):
                fault = _dev_fault(result.get("dev_health"), details, run)
                if not fault and "dev_config_preflight" in result and _probe_fault(result["dev_config_preflight"]):
                    fault = "DEV configuration probe did not meet the readiness budget"
        if fault:
            problems.append(fault)
    stages = result.get("stages")
    elapsed = [s["elapsed_s"] for s in steps]
    if not all(_seconds(v) for v in elapsed) or not isinstance(stages, dict) or not all(
            _seconds(stages.get(k)) for k in ("test_ready", "flow_done")):
        problems.append("journey timing is missing")
    elif sum(elapsed) > stages["flow_done"] - stages["test_ready"] + JOURNEY_SLACK_S:
        problems.append("journey step times exceed the flow interval")
    return steps


def _arg(args, index):
    value = args[index] if len(args) > index else None
    return value if isinstance(value, str) else None


def check_taps(calls, name, steps, problems):
    taps = [a for a in calls if verb(a) == "tap"]
    indices = [i for i, step in enumerate(steps) if step["action"] == "tap_id"]

    def matches_tap(args, i):
        details = steps[i]["details"]
        ref = details.get("ref") if isinstance(details, dict) else None
        expected = ["--phone", name, "tap", ref]
        return args == expected or (
            i + 1 < len(steps) and steps[i + 1]["action"] == "assert_visible"
            and args == expected + ["--after", "none"])

    if len(taps) != len(indices) or not all(matches_tap(a, i) for a, i in zip(taps, indices)):
        problems.append("tap commands do not match the journey")


def check_guest_commands(rows, name, steps, problems, profile):
    """The device commands must show the journey's taps, screenshots and network reads, between launch and stop."""
    if not all(isinstance(r, dict) and isinstance(r.get("args"), list) for r in rows):
        return  # already reported by check_commands
    calls = [r["args"] for r in rows]
    check_taps(calls, name, steps, problems)
    shots = sum(1 for g in profile.journey if g[0] == "screenshot")
    if sum(1 for a in calls if verb(a) == "screenshot") != shots:
        problems.append("screenshot commands do not match the journey")
    if profile.ordered_calls:
        planned = []
        for step, (action, step_name, _) in zip(steps, profile.journey):
            details = step["details"] if isinstance(step["details"], dict) else {}
            if action == "tap_id":
                planned.append(("tap", details.get("ref")))
            elif action == "screenshot":
                planned.append(("screenshot", step_name + ".png"))
        issued = []
        for args in calls:
            if verb(args) == "tap":
                issued.append(("tap", _arg(args, 3)))
            elif verb(args) == "screenshot":
                path = _arg(args, 3)
                issued.append(("screenshot", None if path is None else Path(path).name))
        if issued != planned:
            problems.append("device calls do not match the journey order")
    reads = ["--phone", name, "net", "log", "--json"]
    if reads not in calls:
        problems.append("no net log read for the stream evidence")
    names = [verb(a) for a in calls]
    capture = ["--phone", name, "net", "capture", BUNDLE, "on", "--limit", "0"]
    if ([a for a in calls if a[2:4] == ["net", "capture"]] != [capture]
            or "install" not in names or "launch" not in names
            or not names.index("install") < calls.index(capture) < names.index("launch")):
        problems.append("missing or misplaced Meer network capture")
    if "launch" in names and "stop" in names:
        start, end = names.index("launch"), names.index("stop")
        inside = [i for i, a in enumerate(calls)
                  if verb(a) in ("tap", "screenshot") or a == reads]
        if any(not start < i < end for i in inside):
            problems.append("flow commands run outside the launched session")


def check_profile_commands(rows, name, bundle, steps, problems):
    """Require launch and cleanup evidence and a fresh snapshot for each journey step."""
    if not all(isinstance(r, dict) and isinstance(r.get("args"), list) and r["args"]
               and all(isinstance(a, str) for a in r["args"]) for r in rows):
        return  # already reported by check_commands
    calls = [r["args"] for r in rows]
    names = [verb(a) for a in calls]
    phone = ["--phone", name]
    snapshot = phone + ["snapshot", "--json"]
    state = phone + ["app-state", bundle, "--json"]
    delete = ["device", "delete", name, "--stop"]
    listing = ["device", "list", "--json"]
    if calls[-3:] != [["stop", name], delete, listing]:
        problems.append("profile cleanup commands are incomplete or out of order")
    if any(v in ("net", "screenshot") for v in names):
        problems.append("profile runs network or screenshot commands")
    allowed = set(VERBS) - {"terminate"} | {"tap", "ax-inspect"}
    if set(names) - allowed:
        problems.append("profile runs unexpected commands")
    if not all(_seconds(r.get("seconds")) for r in rows):
        problems.append("profile command timing is missing or invalid")
    fixed = {
        "check": ["check", "--json"],
        "start": ["start", name],
        "device list": listing,
        "wait": phone + ["wait", "home", "300"],
        "gpu": phone + ["gpu", "--json"],
        "listapps": phone + ["listapps", "--json"],
    }
    if any(args != fixed[v] for args, v in zip(calls, names) if v in fixed) or any(
            len(args) != 4 or args[:3] != phone + ["install"] or not args[3]
            for args, v in zip(calls, names) if v == "install"):
        problems.append("profile lifecycle command arguments are invalid")
    if steps is None:
        return
    check_taps(calls, name, steps, problems)
    if "launch" not in names or "stop" not in names:
        return  # already reported by check_commands
    start, end = names.index("launch"), names.index("stop")
    if any(v in ("app-state", "snapshot", "tap", "ax-inspect") and not start < i < end
           for i, v in enumerate(names)):
        problems.append("flow commands run outside the launched session")
    session = calls[start + 1:end]
    if (not session or session[0] != state
            or any(verb(a) not in ("app-state", "snapshot", "tap", "ax-inspect") for a in session)
            or any(verb(a) == "app-state" and a != state for a in calls)
            or any(verb(a) == "snapshot" and a != snapshot for a in calls)):
        problems.append("profile foreground or snapshot commands are invalid")

    # Each assertion and tap starts with a snapshot. Polling can add snapshots, so check
    # the minimum in each interval bounded by taps, including the initial readiness check.
    needed, observed = 1, 0
    required = []
    for step in steps:
        needed += 1
        if step["action"] == "tap_id":
            required.append(needed)
            needed = 0
    required.append(needed)
    actual = []
    for args in session:
        if args == snapshot:
            observed += 1
        elif verb(args) == "tap":
            actual.append(observed)
            observed = 0
    actual.append(observed)
    if len(actual) != len(required) or any(a < r for a, r in zip(actual, required)):
        problems.append("snapshot commands do not support the complete journey")


def measure(stages, commands, samples, journey=None, health=None):
    """Use the command time for stop, which excludes device deletion."""
    values = {
        "home_s": stages["booted"] - stages["created"],
        "install_s": stages["installed"] - stages["install_requested"],
        "launch_to_login_s": stages["test_ready"] - stages["launch_requested"],
        "created_to_login_s": stages["test_ready"] - stages["created"],
        "stop_s": next(c.get("seconds") for c in commands if verb(c["args"]) == "stop"),
        "min_host_available_gib": min(row["available"] for row in samples) / 2**30,
    }
    for key, field, scale in (("peak_scope_gib", "memory.peak", 2**30),
                              ("peak_pss_gib", "pss_kb", 2**20),
                              ("cpu_s", "cpu_usec", 1e6)):
        obs = [int(str(row[field])) for row in samples if str(row.get(field)).isdecimal()]
        if obs:
            values[key] = max(obs) / scale
    if journey is not None:
        # Step timers run inside the flow interval, so their sum cannot exceed it.
        steps = [step["elapsed_s"] for step in journey]
        values["flow_s"] = stages["flow_done"] - stages["test_ready"]
        values["flow_steps_s"] = sum(steps)
        values["flow_max_step_s"] = max(steps)
        values["created_to_flow_s"] = stages["flow_done"] - stages["created"]
        if health:
            values["health_s"] = health[-1]["total_s"]
            requests = journey[-1]["details"]["dev_config"]["requests"]
            values["config_ms"] = max(q["duration_ms"] for q in requests)
    return {k: v for k, v in values.items() if type(v) in (int, float) and math.isfinite(v) and v >= 0}


def describe(rows):
    """Per-trial statistics, with nearest-rank p95. Missing observations never become zero."""
    out = {}
    for key in sorted(set().union(*rows)):
        obs = sorted(r[key] for r in rows if key in r)
        n = len(obs)
        out[key] = dict(n=n, min=round(obs[0], 3), median=round(median(obs), 3),
                        p95=round(obs[math.ceil(.95 * n) - 1], 3), max=round(obs[-1], 3))
    return out


def check_trial(block, profile=None, require_dev_ready=False, app_profile=None):
    """Return device name, hashes, violations and measurements for a single attempt."""
    run = Path(block["path"])
    name = run.name
    order = GUEST_STAGES if profile else STAGES
    receipts = RECEIPTS + profile.receipts if profile else RECEIPTS
    problems = []
    if run.parent.name != "runs" or not RUN_NAME.fullmatch(name):
        problems.append("log header is not a trial run directory")
    if block["extra"]:
        problems.append("unexpected output inside the trial")
    logged = [(stage, float(value)) for stage, value in block["stages"]]
    if [stage for stage, _ in logged] != list(order):
        problems.append("logged stages are not one clean trial")
    if [t for _, t in logged] != sorted(t for _, t in logged):
        problems.append("logged timestamps out of order")
    if run.is_symlink():
        problems.append("run directory is a link")
        return name, None, problems, None
    missing = [f for f in receipts if not is_plain_file(run / f)]
    if missing:
        problems.append("receipts missing or not plain files: " + ", ".join(missing))
        return name, None, problems, None
    try:
        result = read_json(run / "result.json")
        rows = read_jsonl(run / "commands.jsonl")
        metrics = read_jsonl(run / "metrics.jsonl")
        app_state = read_json(run / "app-state.json")
        evidence = read_json(run / "journey-evidence.json") if profile else None
    except Unreadable as exc:
        problems.append(str(exc))
        return name, None, problems, None
    if not isinstance(result, dict):
        problems.append("result receipt is not an object")
        return name, None, problems, None
    bundle = app_profile["bundle"] if app_profile else BUNDLE
    pair = check_result(result, name, logged, problems, order, app_profile)
    if pair and app_profile:
        pair += (result["executable"],)
    if not foreground(app_state, name, bundle):
        problems.append("profile app was not foreground at launch for this device" if app_profile else
                        "Meer was not foreground at launch for this device")
    check_commands(rows, name, problems, bundle)
    check_metrics(metrics, problems)
    journey = None
    if profile:
        journey = check_guest_flow(result, evidence, run, problems, profile, require_dev_ready)
        if app_profile:
            check_profile_commands(rows, name, bundle, journey, problems)
        elif journey is not None:
            check_guest_commands(rows, name, journey, problems, profile)
    health = None if app_profile else result.get("dev_health")
    values = None if problems else measure(result["stages"], rows, metrics, journey, health)
    if values and app_profile:
        values["launch_to_target_s"] = values.pop("launch_to_login_s")
        values["created_to_target_s"] = values.pop("created_to_login_s")
    return name, pair, problems, values


def qualify(text, count, expected=None, guest=False, require_dev_ready=False, extended=False, *, app_profile=None):
    """Qualify a batch log. expected is an optional (Meer, Hermes) SHA-256 pair.

    guest requires every trial to be a passing ci-guest-smoke run; extended requires a passing
    ci-guest-extended run and implies guest and require_dev_ready.
    app_profile is a registered profile and requires an explicit (app, Hermes) SHA-256 pair.
    """
    if extended:
        guest = require_dev_ready = True
    guest = guest or require_dev_ready
    profile = EXTENDED_PROFILE if extended else GUEST_PROFILE if guest else None
    hash_labels = HASH_KEYS
    executable = None
    if app_profile:
        if guest or not expected or len(expected) != 2 or not all(
                isinstance(h, str) and SHA256.fullmatch(h) for h in expected):
            raise ValueError("profile qualification requires two hashes and excludes Meer options")
        journey = tuple((step["action"], f"{step['action']}:{step['id']}", (step["id"],))
                        for step in app_profile["steps"])
        if (not journey or journey[0] != ("assert_visible", f"assert_visible:{app_profile['target']}",
                                          (app_profile["target"],))
                or any(action not in ("assert_visible", "tap_id") for action, _, _ in journey)):
            raise ValueError("invalid profile journey")
        profile = Profile(app_profile["name"], journey, ("journey-evidence.json",), False)
        hash_labels = ("app", "main.jsbundle")
    blocks, stray = parse_log(text)
    batch = []
    if stray:
        batch.append("output before the first trial")
    if len(blocks) != count:
        batch.append(f"log lists {len(blocks)} trial(s), expected {count}")
    reference = list(expected or (None, None))
    trials, first_attempt, passing = [], {}, set()
    measured = []
    for number, block in enumerate(blocks, 1):
        name, pair, problems, values = check_trial(block, profile, require_dev_ready, app_profile)
        if name in first_attempt:
            problems.append(f"device repeated from attempt {first_attempt[name]}")
        else:
            first_attempt[name] = number
        if pair:
            if app_profile:
                if executable is None:
                    executable = pair[2]
                elif pair[2] != executable:
                    problems.append("executable filename differs from the batch reference")
            for index, value in enumerate(pair[:2]):
                if reference[index] is None:
                    reference[index] = value
                elif value != reference[index]:
                    problems.append(f"{hash_labels[index]} hash differs from the batch reference")
        if not problems:
            passing.add(name)
            measured.append(values)
        trials.append({"attempt": number, "passed": not problems, "violations": problems})
    passed = sum(t["passed"] for t in trials)
    qualified = not batch and len(blocks) == passed == len(passing) == count and count > 0
    return {
        "schema": 1,
        "required_passes": count,
        "listed_trials": len(blocks),
        "passed_trials": passed,
        "distinct_passing_devices": len(passing),
        "reference_sha256": dict(zip(hash_labels, reference)) if all(reference) else None,
        "qualified": qualified,
        "measurements": describe(measured) if qualified else None,
        "batch_violations": batch,
        "trials": trials,
        **({"flow": profile.label} if profile else {}),
        **({"profile": app_profile["name"]} if app_profile else {}),
        **({"require_dev_ready": True} if require_dev_ready else {}),
    }


def sha256_arg(text):
    if not SHA256.fullmatch(text):
        raise argparse.ArgumentTypeError("expected 64 lowercase hex digits")
    return text


def main(argv=None):
    parser = argparse.ArgumentParser(description="Qualify an x86Sim batch from its log and receipts.")
    parser.add_argument("log", type=Path, help="batch log written by trial.py")
    parser.add_argument("--count", type=int, required=True, choices=range(1, 301), metavar="N",
                        help="required number of distinct passing trials (1-300)")
    parser.add_argument("--profile", metavar="NAME", help="require each trial to pass the named app profile")
    parser.add_argument("--expect-app-sha256", type=sha256_arg, help="required profile executable SHA-256")
    parser.add_argument("--expect-meer-sha256", type=sha256_arg,
                        help="required Meer executable SHA-256 (default: first trial's)")
    parser.add_argument("--expect-hermes-sha256", type=sha256_arg,
                        help="required main.jsbundle SHA-256 (default: first trial's)")
    parser.add_argument("--guest", action="store_true",
                        help="require each trial to be a passing flows/ci-guest-smoke.json run")
    parser.add_argument("--require-dev-ready", action="store_true",
                        help="require host readiness and app configuration evidence (implies --guest)")
    parser.add_argument("--extended-guest", action="store_true",
                        help="require each trial to be a passing flows/ci-guest-extended.json run, "
                             "with ordered device commands (implies --guest --require-dev-ready)")
    args = parser.parse_args(argv)
    app_profile = None
    if args.profile is not None:
        if args.guest or args.extended_guest or args.require_dev_ready or args.expect_meer_sha256:
            parser.error("--profile cannot be combined with Meer options")
        if not args.expect_app_sha256 or not args.expect_hermes_sha256:
            parser.error("--profile requires --expect-app-sha256 and --expect-hermes-sha256")
        from app_profiles import get_profile

        try:
            app_profile = get_profile(args.profile)
        except ValueError:
            parser.error("unknown app profile")
    elif args.expect_app_sha256:
        parser.error("--expect-app-sha256 requires --profile")
    try:
        text = args.log.read_bytes().decode("utf-8", errors="replace")
    except OSError as exc:
        report = {"schema": 1, "log": args.log.name, "required_passes": args.count,
                  "listed_trials": 0, "passed_trials": 0, "distinct_passing_devices": 0,
                  "reference_sha256": None, "qualified": False,
                  "batch_violations": [f"log unreadable: {exc.strerror or 'read failed'}"],
                  "trials": []}
    else:
        report = qualify(text, args.count,
                         (args.expect_app_sha256 or args.expect_meer_sha256, args.expect_hermes_sha256), guest=args.guest,
                         require_dev_ready=args.require_dev_ready, extended=args.extended_guest,
                         app_profile=app_profile)
        report["log"] = args.log.name
    print(json.dumps(report, indent=2))
    return 0 if report["qualified"] else 1


if __name__ == "__main__":
    sys.exit(main())
