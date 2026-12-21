"""Offline parsing and lifecycle correlation for Mapbox crash receipts."""

from __future__ import annotations

import re


_LIFECYCLE = {"onCreate", "onStart", "onResume", "onPause", "onStop", "onDestroy"}
_SIGNAL = re.compile(r"\bsignal=(?P<value>[A-Za-z0-9_]+)")
_LIBRARY = re.compile(r"\blibrary=(?P<value>[^\s]+)")


def is_mapbox_crash(line: str) -> bool:
    lower = line.lower()
    return ("sigsegv" in lower or "sigabrt" in lower) and (
        "mapbox" in lower or "libmapbox" in lower
    )


def parse_events(lines: list[str]) -> list[dict]:
    events: list[dict] = []
    for line in lines:
        words = line.split()
        if not words:
            continue
        try:
            timestamp = int(words[0])
        except ValueError:
            timestamp = len(events)
        event: dict = {"timestamp": timestamp, "raw": line}
        if "ACTIVITY" in words:
            index = words.index("ACTIVITY")
            if index + 1 < len(words) and words[index + 1] in _LIFECYCLE:
                event["kind"] = "lifecycle"
                event["event"] = words[index + 1]
                if index + 2 < len(words):
                    event["package"] = words[index + 2]
        if "MapboxMaps" in line or "mapbox" in line.lower():
            event.setdefault("kind", "mapbox")
            if "initialized" in line.lower():
                event["event"] = "renderer_initialized"
            elif "error" in line.lower():
                event["event"] = "renderer_error"
        if "FATAL" in words and is_mapbox_crash(line):
            event["kind"] = "crash"
            signal = _SIGNAL.search(line)
            library = _LIBRARY.search(line)
            if signal:
                event["signal"] = signal.group("value")
            if library:
                event["library"] = library.group("value")
        events.append(event)
    return events


def correlate_crashes(events: list[dict]) -> list[dict]:
    lifecycle = [item for item in events if item.get("kind") == "lifecycle"]
    crashes = []
    for index, item in enumerate(events):
        if item.get("kind") != "crash":
            continue
        preceding = [event for event in lifecycle if event["timestamp"] <= item["timestamp"]]
        following = [event for event in lifecycle if event["timestamp"] > item["timestamp"]]
        crashes.append(
            {
                "timestamp": item["timestamp"],
                "signal": item.get("signal"),
                "library": item.get("library"),
                "preceding_lifecycle": preceding,
                "following_lifecycle": following[:1],
                "preceding_event_index": next(
                    (position for position in range(index - 1, -1, -1) if events[position].get("kind") == "lifecycle"),
                    None,
                ),
                "link_status": "linked" if preceding or following else "unlinked",
            }
        )
    return crashes


def mapbox_receipt(
    events: list[dict],
    *,
    package: str | None = None,
    version: str | None = None,
    abi: str | None = None,
    apk_sha256: str | None = None,
    backend: dict | None = None,
) -> dict:
    crashes = correlate_crashes(events)
    return {
        "schema_version": 1,
        "status": "passed" if not crashes else "failed",
        "crash_count": len(crashes),
        "package": package,
        "version": version,
        "abi": abi,
        "apk_sha256": apk_sha256,
        "backend": backend,
        "crashes": crashes,
        "qualification_scope": "observed lifecycle log only",
    }
