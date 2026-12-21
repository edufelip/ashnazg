"""Exercise the real Android lifecycle and an app-local ACTION_VIEW route.

The probe owns one disposable Native fixture worker.  It performs one cold
launch, one Home/foreground warm cycle, one OS-resolved ``ashnazg://fixture``
intent, and one back navigation.  Mutation commands are issued once; a lost
or ambiguous result stops the trial instead of retrying the action.  Screens,
logs, and crash buffers are observed in memory and the receipt retains only
semantic summaries and hashes.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Iterable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.agent_session_benchmark import COUNTER, MARKER, PACKAGE, frame_count
from scripts.benchmark import NoActiveWindow, mcp_snapshot_payload
from scripts.suite_android import AndroidWorker
from scripts.suite_io import MIB, persist, read, sha


LOG_TAG = "AshnazgFixture"
API = 35
ABI = "x86_64"
ACTIVITY = ".MainActivity"
DEEP_LINK = "ashnazg://fixture"
TITLE = f"{PACKAGE}:id/fixture_title"
ROUTE = f"{PACKAGE}:id/deep_link_route"
NATIVE_SIGNALS = frozenset({"SIGSEGV", "SIGABRT", "SIGBUS", "SIGILL", "SIGFPE", "SIGTRAP"})
SIGNAL_NUMBER = {
    "4": "SIGILL",
    "6": "SIGABRT",
    "7": "SIGBUS",
    "8": "SIGFPE",
    "11": "SIGSEGV",
    "5": "SIGTRAP",
}
MAX_WAIT_SECONDS = 12.0


class LifecycleProbeError(RuntimeError):
    """The live trial cannot make a lifecycle or link claim."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise LifecycleProbeError(message)


def check_current(worker: AndroidWorker) -> None:
    """Recheck both lease authority and the selected guest boot identity."""

    worker._check()
    require(worker.boot_id == worker._boot_id(), "device boot identity changed during the trial")


def _log_fields(line: str) -> dict[str, Any] | None:
    """Parse the bounded ``logcat -v epoch`` shape without retaining the line."""

    fields = str(line).strip().split(None, 5)
    if len(fields) < 5:
        return None
    try:
        timestamp_ms = int(float(fields[0]) * 1000.0)
        pid = int(fields[1])
    except (TypeError, ValueError, OverflowError):
        return None
    # Logcat variants may put I/AshnazgFixture in the priority field.  The
    # agent's own LogLine parser accepts both forms, so mirror that contract.
    if "/" in fields[3]:
        tag = fields[3].split("/", 1)[1].rstrip(":")
        message = " ".join(fields[4:])
    else:
        if len(fields) < 6:
            return None
        tag = fields[4].rstrip(":")
        message = fields[5]
    return {"timestamp_ms": timestamp_ms, "pid": pid, "tag": tag, "message": message}


def lifecycle_events(lines: Iterable[str], *, tag: str = LOG_TAG) -> list[dict[str, Any]]:
    """Return only fixed, app-owned lifecycle markers from sanitized log lines."""

    events: list[dict[str, Any]] = []
    for line in lines:
        parsed = _log_fields(line)
        if parsed is None:
            # The app_logs API can contain unrelated lines; malformed input
            # carrying our literal tag is not safe to interpret as evidence.
            if tag in str(line):
                raise LifecycleProbeError("malformed fixture lifecycle log line")
            continue
        if parsed["tag"] != tag:
            continue
        match = re.search(r"\blifecycle=(onCreate|onStart|onRestart|onResume|onPause|onStop|onDestroy|onNewIntent)\b",
                          parsed["message"])
        if match:
            events.append({"timestamp_ms": parsed["timestamp_ms"], "pid": parsed["pid"],
                           "event": match.group(1)})
    return events


def append_only_delta(before: list[str], after: list[str]) -> list[str]:
    """Return new log lines, refusing a rotated or rewritten ring buffer."""

    require(len(after) >= len(before) and after[:len(before)] == before,
            "fixture log ring changed while observing a lifecycle phase")
    return after[len(before):]


def ordered_events(events: Iterable[dict[str, Any]], expected: Iterable[str]) -> list[str]:
    """Require each expected marker in order while retaining no raw log data."""

    names = [str(event.get("event")) for event in events]
    expected_names = list(expected)
    cursor = 0
    for name in expected_names:
        try:
            cursor = names.index(name, cursor) + 1
        except ValueError as exc:
            raise LifecycleProbeError(
                f"lifecycle missing ordered markers: expected {expected_names}, observed {names}"
            ) from exc
    return names


def _unique_node(snapshot: dict[str, Any], test_id: str) -> dict[str, Any]:
    nodes = snapshot.get("nodes")
    require(isinstance(nodes, list), "snapshot omitted semantic nodes")
    matches = [node for node in nodes if isinstance(node, dict) and node.get("testId") == test_id]
    require(len(matches) == 1, f"semantic node {test_id!r} was missing or ambiguous")
    return matches[0]


def semantic_state(snapshot: dict[str, Any], *, deep_link: bool) -> dict[str, Any]:
    """Validate the exact native fixture state used by every lifecycle phase."""

    require(snapshot.get("truncated") is False and isinstance(snapshot.get("snapshotId"), int),
            "partial or unidentified fixture snapshot")
    title = _unique_node(snapshot, TITLE)
    counter = _unique_node(snapshot, COUNTER)
    marker = _unique_node(snapshot, MARKER)
    require(title.get("text") == "Ashnazg fixture", "fixture title changed")
    require(counter.get("text") == "Count: 0" and counter.get("enabled") is True,
            "fixture counter was not at the clean zero state")
    require(marker.get("contentDescription") == "Frame count: 0",
            "fixture frame marker was not at the clean zero state")
    route_nodes = [node for node in snapshot["nodes"] if node.get("testId") == ROUTE]
    if deep_link:
        require(len(route_nodes) == 1 and route_nodes[0].get("text") == "Deep link",
                "OS link did not expose the fixture route")
    else:
        require(not route_nodes, "deep-link route remained after navigation back")
    return {"deep_link": deep_link, "count": 0, "route_nodes": len(route_nodes),
            "snapshot_id": snapshot["snapshotId"]}


def _png_dimensions(image: bytes) -> list[int]:
    require(image.startswith(b"\x89PNG\r\n\x1a\n") and len(image) >= 24, "screenshot was not a bounded PNG")
    width = int.from_bytes(image[16:20], "big")
    height = int.from_bytes(image[20:24], "big")
    require(width > 0 and height > 0, "screenshot dimensions were invalid")
    return [width, height]


def wait_for_screen(worker: AndroidWorker, *, deep_link: bool) -> dict[str, Any]:
    """Re-read semantics until the expected route is the active window."""

    deadline = time.monotonic() + MAX_WAIT_SECONDS
    while time.monotonic() < deadline:
        check_current(worker)
        try:
            snapshot = mcp_snapshot_payload(worker.mcp.call_tool("ui_snapshot", {}))
        except NoActiveWindow:
            snapshot = {}
        ids = {node.get("testId") for node in snapshot.get("nodes", [])}
        if COUNTER in ids and (ROUTE in ids) is deep_link:
            check_current(worker)
            semantic_state(snapshot, deep_link=deep_link)
            return snapshot
        time.sleep(0.1)
    raise LifecycleProbeError("expected fixture route did not become the active window")


def capture_frame(worker: AndroidWorker, *, deep_link: bool, phase: str) -> dict[str, Any]:
    """Independently decode the app-owned pixel marker, waiting only for drawing."""

    deadline = time.monotonic() + MAX_WAIT_SECONDS
    reads = 0
    while time.monotonic() < deadline:
        reads += 1
        before = worker._snapshot()
        semantic_state(before, deep_link=deep_link)
        check_current(worker)
        try:
            image = worker.mcp.screenshot("png")
        except NoActiveWindow:
            time.sleep(0.1)
            continue
        check_current(worker)
        after = worker._snapshot()
        semantic = semantic_state(after, deep_link=deep_link)
        try:
            count = frame_count(image, before)
        except RuntimeError:
            # A transition is still drawing the marker. Only a decoded value is evidence.
            count = None
        stable = _unique_node(before, MARKER).get("rect") == _unique_node(after, MARKER).get("rect")
        if count is None or not stable:
            time.sleep(0.1)
            continue
        require(count == 0, "independent screenshot disagreed with frame marker state")
        return {"phase": phase, "sha256": sha(image), "dimensions": _png_dimensions(image),
                "snapshot_ids": [before["snapshotId"], after["snapshotId"]], "reads": reads,
                "pixel_marker": 0, "semantic": semantic}
    raise LifecycleProbeError("fixture marker was not stable and decodable before the deadline")


def parse_top_activity(output: str) -> str | None:
    """Extract the package/activity from dumpsys without returning guest text."""

    record = r"ActivityRecord\{\S+ u0 ([A-Za-z0-9_.]+/[A-Za-z0-9_.$]+)"
    for field in (r"topResumedActivity=", r"ResumedActivity: ", r"mFocusedApp="):
        matches = re.findall(rf"^\s*{field}{record}", str(output), re.MULTILINE)
        if matches:
            return matches[-1]
    return None


def parse_resolved_activity(output: str, expected: str) -> str:
    candidates = [line.strip() for line in str(output).splitlines()
                  if re.fullmatch(r"[A-Za-z0-9_.]+/[A-Za-z0-9_.$]+", line.strip())]
    require(candidates == [expected], "OS resolver did not return exactly the fixture activity")
    return candidates[0]


def parse_am_start(output: str, expected: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in str(output).splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            if key in {"Status", "Activity", "Warning"}:
                fields[key] = value.strip()
    require(fields.get("Status") == "ok" and fields.get("Activity") == expected,
            "OS ACTION_VIEW dispatch did not report the fixture activity")
    return {key: fields[key] for key in ("Status", "Activity")}


def parse_package_version(output: str) -> str:
    versions = re.findall(r"\bversionName=([A-Za-z0-9_.-]+)", str(output))
    require(len(versions) == 1, "installed fixture version was missing or ambiguous")
    return versions[0]


def _signal(message: str) -> str | None:
    match = re.search(r"\b(SIG[A-Z0-9]+|signal=(?:SIG)?[0-9]+|Fatal signal\s+[0-9]+)\b", message,
                      re.IGNORECASE)
    if not match:
        return None
    value = match.group(1).upper()
    if value.startswith("FATAL SIGNAL"):
        return SIGNAL_NUMBER.get(value.split()[-1])
    if value.startswith("SIGNAL="):
        value = value.split("=", 1)[1]
        return SIGNAL_NUMBER.get(value, value if value.startswith("SIG") else None)
    return value if value in NATIVE_SIGNALS else None


def _library(message: str) -> str | None:
    match = re.search(r"\b(?:library=|in\s+)([A-Za-z0-9_.-]+\.so)\b", message, re.IGNORECASE)
    return match.group(1) if match else None


def correlate_crashes(crash_events: list[dict[str, Any]], lifecycle: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Link scoped native crashes to nearest lifecycle markers, never to a cause."""

    records: list[dict[str, Any]] = []
    for crash in crash_events:
        timestamp = int(crash["timestamp_ms"])
        preceding = [item for item in lifecycle if item["timestamp_ms"] <= timestamp]
        following = [item for item in lifecycle if item["timestamp_ms"] > timestamp]
        previous = preceding[-1] if preceding else None
        next_event = following[0] if following else None
        records.append({
            "timestamp_ms": timestamp,
            "signal": crash.get("signal"),
            "library": crash.get("library"),
            "scope": crash.get("scope"),
            "link_status": "linked" if previous or next_event else "unlinked",
            "preceding_event": previous["event"] if previous else None,
            "following_event": next_event["event"] if next_event else None,
        })
    return records


def crash_disposition(lines: Iterable[str], *, pids: set[int], lifecycle: list[dict[str, Any]],
                      started_ms: int, ended_ms: int) -> dict[str, Any]:
    """Read crash-buffer evidence without clearing it or calling it a clean pass."""

    observed: list[dict[str, Any]] = []
    unscoped = 0
    for line in lines:
        parsed = _log_fields(line)
        if parsed is None or not started_ms <= parsed["timestamp_ms"] <= ended_ms:
            continue
        signal = _signal(parsed["message"])
        if signal is None:
            continue
        item = {"timestamp_ms": parsed["timestamp_ms"], "pid": parsed["pid"], "signal": signal,
                "library": _library(parsed["message"])}
        if parsed["pid"] in pids:
            item["scope"] = "fixture"
            observed.append(item)
        else:
            unscoped += 1
    correlated = correlate_crashes(observed, lifecycle)
    if unscoped:
        status = "inconclusive"
    elif correlated:
        status = "observed"
    else:
        # An empty crash buffer is not proof of compatibility or a clean run.
        status = "unobserved"
    return {"status": status, "qualified": False, "crash_count": len(correlated),
            "unscoped_native_crashes": unscoped, "crashes": correlated,
            "source": "adb_logcat_crash_read_only"}


def _logs(worker: AndroidWorker) -> list[str]:
    check_current(worker)
    pids = _fixture_pids(worker)
    require(len(pids) == 1, "fixture lifecycle log process identity was missing or ambiguous")
    # Filter on the device. A line-count tail is applied before host filtering,
    # so unrelated guest chatter would silently evict the fixture's markers.
    result = worker.device.adb_cmd("logcat", "-v", "epoch", "-d", f"--pid={next(iter(pids))}",
                                   "-s", f"{LOG_TAG}:I", check=False, timeout=20)
    require(result.returncode == 0, "fixture lifecycle logs were unavailable")
    lines: list[str] = []
    for line in result.stdout.splitlines():
        parsed = _log_fields(line)
        if parsed is not None and parsed["tag"] == LOG_TAG and parsed["pid"] in pids:
            lines.append(line)
    return lines


def _wait_events(worker: AndroidWorker, before: list[str], expected: Iterable[str],
                 *, timeout: float = MAX_WAIT_SECONDS) -> tuple[list[str], list[dict[str, Any]]]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        after = _logs(worker)
        delta = append_only_delta(before, after)
        events = lifecycle_events(delta)
        try:
            ordered_events(events, expected)
        except LifecycleProbeError:
            time.sleep(0.1)
            continue
        return delta, events
    after = _logs(worker)
    delta = append_only_delta(before, after)
    ordered_events(lifecycle_events(delta), expected)
    raise AssertionError("unreachable")


def _fixture_pids(worker: AndroidWorker) -> set[int]:
    result = worker.device.adb_cmd("shell", "pidof", PACKAGE, check=False, timeout=5)
    if result.returncode not in (0, 1):
        raise LifecycleProbeError("fixture pid observation failed")
    values = set()
    for token in result.stdout.split():
        if token.isdecimal() and int(token) > 0:
            values.add(int(token))
    return values


def run(args: argparse.Namespace) -> dict[str, Any]:
    require(re.fullmatch(r"emulator-[1-9][0-9]{3,4}", args.disposable_serial) is not None,
            "an explicitly named disposable emulator is required")
    args.output.mkdir(mode=0o700, parents=False, exist_ok=False)
    paths = {"binary": args.binary, "agent": args.agent, "fixture": args.fixture}
    pins = {name: sha(read(path, 128 * MIB)) for name, path in paths.items()}
    worker = AndroidWorker(str(args.binary.resolve()), args.disposable_serial,
                           [args.agent, args.fixture], {"api": str(API), "abi": ABI})
    started_ms = int(time.time() * 1000)
    all_pids: set[int] = set()
    lifecycle: list[dict[str, Any]] = []
    try:
        worker.acquire(0, {"locks": []})
        worker._start()
        package_info = worker.device.adb_cmd("shell", "dumpsys", "package", PACKAGE, timeout=20)
        version = parse_package_version(package_info.stdout)

        cold_logs = _logs(worker)
        cold_events = lifecycle_events(cold_logs)
        ordered_events(cold_events, ("onCreate", "onStart", "onResume"))
        cold_pids = _fixture_pids(worker)
        require(len(cold_pids) == 1, "cold fixture process identity was missing or ambiguous")
        all_pids.update(cold_pids)
        cold_frame = capture_frame(worker, deep_link=False, phase="cold")
        lifecycle.extend(cold_events)

        warm_before_logs = _logs(worker)
        warm_before_pids = _fixture_pids(worker)
        require(warm_before_pids == cold_pids, "warm cycle did not begin with the cold fixture process")
        check_current(worker)
        worker.device.adb_cmd("shell", "input", "keyevent", "KEYCODE_HOME", timeout=10)
        warm_home_delta, warm_home_events = _wait_events(worker, warm_before_logs, ("onPause", "onStop"))
        top_after_home = parse_top_activity(worker.device.adb_cmd(
            "shell", "dumpsys", "activity", "activities", timeout=10).stdout)
        require(top_after_home is not None and top_after_home != f"{PACKAGE}/{ACTIVITY}",
                "Home did not leave the fixture activity in the foreground")
        check_current(worker)
        warm_launch = worker.device.adb_cmd("shell", "am", "start", "-W", "-n",
                                            f"{PACKAGE}/{ACTIVITY}", timeout=60)
        parse_am_start(warm_launch.stdout, f"{PACKAGE}/{ACTIVITY}")
        warm_after_home_logs = warm_before_logs + warm_home_delta
        warm_foreground_delta, warm_foreground_events = _wait_events(
            worker, warm_after_home_logs, ("onRestart", "onStart", "onResume"))
        check_current(worker)
        warm_after_pids = _fixture_pids(worker)
        require(warm_after_pids == cold_pids, "warm foreground created a new fixture process")
        wait_for_screen(worker, deep_link=False)
        warm_frame = capture_frame(worker, deep_link=False, phase="warm")
        lifecycle.extend(warm_home_events)
        lifecycle.extend(warm_foreground_events)

        link_before_logs = _logs(worker)
        check_current(worker)
        resolved = worker.device.adb_cmd("shell", "cmd", "package", "resolve-activity", "--brief",
                                        "-a", "android.intent.action.VIEW", "-d", DEEP_LINK, timeout=20)
        require(resolved.returncode == 0, "OS intent resolver failed")
        resolved_activity = parse_resolved_activity(resolved.stdout, f"{PACKAGE}/{ACTIVITY}")
        check_current(worker)
        link_launch = worker.device.adb_cmd("shell", "am", "start", "-W", "-a",
                                           "android.intent.action.VIEW", "-d", DEEP_LINK, timeout=60)
        link_result = parse_am_start(link_launch.stdout, f"{PACKAGE}/{ACTIVITY}")
        link_delta, link_events = _wait_events(worker, link_before_logs,
                                                ("onPause", "onCreate", "onStart", "onResume"))
        wait_for_screen(worker, deep_link=True)
        link_frame = capture_frame(worker, deep_link=True, phase="external-link")
        lifecycle.extend(link_events)

        back_before_logs = _logs(worker)
        check_current(worker)
        back_result = mcp_snapshot_payload(worker.mcp.call_tool("ui_act", {"action": "back"}))
        check_current(worker)
        require(back_result.get("dispatch", {}).get("outcome") == "accepted"
                and back_result.get("settled") is True, "back navigation was not a settled single dispatch")
        semantic_state(back_result["snapshot"], deep_link=False)
        back_delta, back_events = _wait_events(worker, back_before_logs,
                                               ("onPause", "onRestart", "onStart", "onResume"))
        require("onStop" in [event["event"] for event in back_events],
                "back navigation did not stop the deep-link activity")
        back_frame = capture_frame(worker, deep_link=False, phase="back")
        lifecycle.extend(back_events)
        all_pids.update(_fixture_pids(worker))

        worker._check()
        crash_log = worker.device.adb_cmd("logcat", "-b", "crash", "-d", "-t", "2000", "-v", "epoch",
                                          check=False, timeout=20)
        require(crash_log.returncode == 0, "crash buffer could not be observed")
        crash = crash_disposition(crash_log.stdout.splitlines(), pids=all_pids, lifecycle=lifecycle,
                                  started_ms=started_ms, ended_ms=int(time.time() * 1000))
        report = {
            "schema": 1,
            "scope": "one disposable Native fixture on Android API 35 x86_64",
            "qualification_scope": "observed lifecycle and OS-local intent behavior only",
            "api": API,
            "abi": ABI,
            "package": PACKAGE,
            "version": version,
            "activity": ACTIVITY,
            "uri": "ashnazg://fixture",
            "backend": {"kind": "adb", "worker": "AndroidWorker", "mode": "relaunch",
                        "cleanup_protocol": "adb-v1"},
            "sha256": pins,
            "cold": {"lifecycle": [event["event"] for event in cold_events],
                     "frame": cold_frame},
            "warm": {"pid_reused": True, "home_lifecycle": [event["event"] for event in warm_home_events],
                     "foreground_lifecycle": [event["event"] for event in warm_foreground_events],
                     "frame": warm_frame},
            "external_intent": {"resolver": "android.intent.action.VIEW", "resolved_activity": resolved_activity,
                                "dispatch": link_result, "lifecycle": [event["event"] for event in link_events],
                                "frame": link_frame, "route_semantics": "deep_link"},
            "back": {"dispatch": "accepted", "lifecycle": [event["event"] for event in back_events],
                     "frame": back_frame, "route_semantics": "home"},
            "crash": crash,
        }
    finally:
        clean = worker.release()
    require(clean and worker.teardown["forward"] == "removed"
            and sorted(worker.teardown["stopped"]) == ["dev.ashnazg.agent", PACKAGE],
            "Android teardown was not fully observed")
    require(all(sha(read(path, 128 * MIB)) == pins[name] for name, path in paths.items()),
            "probe input changed during the trial")
    report["teardown"] = "clean"
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=Path("target/release/ashnazg"))
    parser.add_argument("--disposable-serial", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--agent", type=Path,
                        default=Path("agent-android/agent/build/outputs/apk/debug/agent-debug.apk"))
    parser.add_argument("--fixture", type=Path,
                        default=Path("agent-android/fixture/build/outputs/apk/debug/fixture-debug.apk"))
    args = parser.parse_args()
    report = run(args)
    persist(args.output / "report.json", (json.dumps(report, indent=2, sort_keys=True) + "\n").encode())
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
