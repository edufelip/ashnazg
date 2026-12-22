"""Bounded Linux process-tree accounting for explicitly owned workloads.

The module never discovers a workload by name.  Callers provide a PID and its
``/proc/<pid>/stat`` start-time jiffies, so a reused PID cannot silently become
part of an observation.  Process identities appearing in more than one owned
or shared-service tree are read once and charged once in the aggregate totals.
Missing roots, vanished descendants and unreadable counters make the sample
``unknown``; they are not converted into zero-cost observations.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Sequence


PROC_ROOT = Path("/proc")
MAX_GROUPS = 64
MAX_MEMBERS = 16_384
MAX_INVENTORY = 65_536
MAX_SAMPLES = 8_192
MAX_DURATION_SECONDS = 3_600
MIN_INTERVAL_SECONDS = .01
MAX_INTERVAL_SECONDS = 60
MAX_MEMBER_ROWS = 2_000_000
_GROUP_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")

try:
    _CLOCK_TICKS = int(os.sysconf("SC_CLK_TCK"))
except (AttributeError, OSError, ValueError):
    _CLOCK_TICKS = 0
try:
    _PAGE_SIZE = int(os.sysconf("SC_PAGE_SIZE"))
except (AttributeError, OSError, ValueError):
    _PAGE_SIZE = 0


@dataclass(frozen=True)
class RootSpec:
    """One explicitly owned process root and its Linux start-time identity."""

    name: str
    pid: int
    start_time: int
    kind: str = "owned"

    def __post_init__(self):
        if not isinstance(self.name, str) or not _GROUP_NAME.fullmatch(self.name):
            raise ValueError("group name must be 1..64 ASCII identifier characters")
        if isinstance(self.pid, bool) or type(self.pid) is not int or self.pid <= 0:
            raise ValueError("pid must be positive")
        if (isinstance(self.start_time, bool) or type(self.start_time) is not int
                or self.start_time <= 0):
            raise ValueError("start_time must be positive /proc jiffies")
        if self.kind not in {"owned", "shared"}:
            raise ValueError("group kind must be owned or shared")


def _stat_path(pid: int) -> Path:
    return PROC_ROOT / str(pid) / "stat"


def _read_stat(pid: int) -> dict | None:
    """Read the stable identity and cumulative CPU counters from procfs."""

    try:
        raw = _stat_path(pid).read_text(encoding="utf-8")
        close = raw.rfind(")")
        if close <= 0 or close + 2 >= len(raw):
            return None
        pid_text = raw[:raw.find(" ")]
        tail = raw[close + 2:].split()
        # tail[0] is state; field 4 starts at tail[1].  Linux field 22 is
        # tail[19], and fields 14/15 are tail[11]/tail[12].
        if len(tail) < 20:
            return None
        return {
            "pid": int(pid_text),
            "comm": raw[raw.find("(") + 1:close][:128],
            "state": tail[0],
            "ppid": int(tail[1]),
            "utime_ticks": int(tail[11]),
            "stime_ticks": int(tail[12]),
            "start_time": int(tail[19]),
        }
    except (OSError, UnicodeError, ValueError, IndexError):
        return None


def process_identity(pid: int) -> dict | None:
    """Return ``pid`` and its current procfs start time, or ``None``."""

    if isinstance(pid, bool) or type(pid) is not int or pid <= 0:
        raise ValueError("pid must be positive")
    stat = _read_stat(pid)
    if stat is None:
        return None
    return {"pid": stat["pid"], "start_time": stat["start_time"]}


def _inventory(limit: int = MAX_INVENTORY) -> tuple[dict[int, dict], bool]:
    """Read a bounded PID/PPID inventory; the boolean reports truncation."""

    records: dict[int, dict] = {}
    truncated = False
    try:
        entries = PROC_ROOT.iterdir()
        for entry in entries:
            if not entry.name.isdecimal():
                continue
            if len(records) >= limit:
                truncated = True
                break
            record = _read_stat(int(entry.name))
            if record is not None:
                records[record["pid"]] = record
    except OSError:
        return {}, True
    return records, truncated


def _read_key_values(path: Path) -> dict[str, int] | None:
    try:
        values = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            key, raw = line.split(":", 1)
            value = raw.strip().split()[0]
            values[key] = int(value)
        return values
    except (OSError, UnicodeError, ValueError, IndexError):
        return None


def _read_process(identity: tuple[int, int], stat: dict | None = None) -> dict | None:
    """Read one process's cumulative CPU, RSS and I/O counters."""

    pid, start_time = identity
    current = _read_stat(pid)
    if current is None or current["start_time"] != start_time:
        return None
    if stat is not None and stat.get("start_time") != start_time:
        return None
    if not _CLOCK_TICKS or not _PAGE_SIZE:
        return None
    try:
        words = (PROC_ROOT / str(pid) / "statm").read_text(encoding="utf-8").split()
        if len(words) < 2:
            return None
        rss_bytes = int(words[1]) * _PAGE_SIZE
    except (OSError, UnicodeError, ValueError, IndexError):
        return None
    io = _read_key_values(PROC_ROOT / str(pid) / "io")
    if io is None or any(key not in io for key in ("rchar", "wchar", "read_bytes", "write_bytes")):
        return None
    try:
        raw_cmdline = (PROC_ROOT / str(pid) / "cmdline").read_bytes()
        command = raw_cmdline.replace(b"\0", b" ").decode("utf-8", "replace").strip()[:256]
    except OSError:
        command = current["comm"]
    if not command:
        command = current["comm"]
    cgroup = None
    try:
        lines = (PROC_ROOT / str(pid) / "cgroup").read_text(encoding="utf-8").splitlines()
        cgroup = next((line[3:] for line in lines if line.startswith("0::")), None)
    except (OSError, UnicodeError):
        pass
    return {
        "pid": pid,
        "start_time": start_time,
        "ppid": current["ppid"],
        "command": command,
        "state": current["state"],
        "cgroup": cgroup,
        "cpu_ns": ((current["utime_ticks"] + current["stime_ticks"])
                   * 1_000_000_000 // _CLOCK_TICKS),
        "rss_bytes": rss_bytes,
        "rchar_bytes": io["rchar"],
        "wchar_bytes": io["wchar"],
        "read_bytes": io["read_bytes"],
        "write_bytes": io["write_bytes"],
        "known": True,
    }


def _coerce_specs(specs: Iterable[RootSpec] | Mapping[str, RootSpec] | None,
                  kind: str) -> list[RootSpec]:
    if specs is None:
        return []
    values = specs.values() if isinstance(specs, Mapping) else specs
    result = []
    for spec in values:
        if not isinstance(spec, RootSpec):
            raise TypeError("groups must contain RootSpec values")
        result.append(RootSpec(spec.name, spec.pid, spec.start_time, kind))
    return result


def _descendants(inventory: Mapping[int, dict], root: RootSpec,
                 max_members: int) -> tuple[set[tuple[int, int]], str | None]:
    root_record = inventory.get(root.pid)
    root_identity = (root.pid, root.start_time)
    if root_record is None or root_record["start_time"] != root.start_time:
        return set(), "root_missing_or_reused"
    children: dict[int, list[dict]] = defaultdict(list)
    for record in inventory.values():
        children[record["ppid"]].append(record)
    members = {root_identity}
    queue = deque([root.pid])
    while queue:
        parent = queue.popleft()
        for record in children.get(parent, []):
            identity = (record["pid"], record["start_time"])
            if identity in members:
                continue
            members.add(identity)
            if len(members) > max_members:
                return set(), "member_limit"
            queue.append(record["pid"])
    return members, None


def _duration(value: float, name: str, *, zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be finite")
    value = float(value)
    if not math.isfinite(value) or value < 0 or (not zero and value <= 0):
        raise ValueError(f"{name} must be finite and positive")
    return value


def _sample(specs: Sequence[RootSpec], previous: dict[str, set[tuple[int, int]]],
            *, max_members: int, max_inventory: int) -> tuple[dict, dict[str, set[tuple[int, int]]]]:
    inventory, truncated = _inventory(max_inventory)
    groups: dict[str, dict] = {}
    group_members: dict[str, set[tuple[int, int]]] = {}
    memberships: dict[tuple[int, int], list[str]] = defaultdict(list)
    group_reasons: dict[str, list[str]] = defaultdict(list)
    for spec in specs:
        members, reason = _descendants(inventory, spec, max_members)
        group_members[spec.name] = members
        if reason:
            group_reasons[spec.name].append(reason)
        for identity in members:
            memberships[identity].append(spec.name)
    process_rows = []
    missing_by_group: dict[str, list[dict]] = defaultdict(list)
    for name, old_members in previous.items():
        missing = old_members - group_members.get(name, set())
        for pid, start_time in sorted(missing):
            missing_by_group[name].append({"pid": pid, "start_time": start_time,
                                           "reason": "member_missing"})
    for spec in specs:
        if group_reasons.get(spec.name):
            for reason in group_reasons[spec.name]:
                missing_by_group[spec.name].append({"pid": spec.pid,
                                                    "start_time": spec.start_time,
                                                    "reason": reason})
    for identity, names in sorted(memberships.items()):
        row = _read_process(identity, inventory.get(identity[0]))
        if row is None:
            row = {"pid": identity[0], "start_time": identity[1], "known": False,
                   "groups": sorted(names), "reason": "member_missing_or_unreadable"}
            for name in names:
                missing_by_group[name].append({"pid": identity[0], "start_time": identity[1],
                                               "reason": row["reason"]})
        else:
            row["groups"] = sorted(names)
        process_rows.append(row)
    process_by_identity = {(row["pid"], row["start_time"]): row for row in process_rows}
    for spec in specs:
        members = group_members[spec.name]
        missing = missing_by_group.get(spec.name, [])
        rows = [process_by_identity.get(identity) for identity in members]
        complete = not truncated and not missing and all(row is not None and row.get("known") for row in rows)
        group = {
            "kind": spec.kind,
            "pid": spec.pid,
            "start_time": spec.start_time,
            "status": "observed" if complete else "unknown",
            "member_count": len(members),
            "members": [{"pid": pid, "start_time": start_time,
                         "shared": len(memberships[(pid, start_time)]) > 1}
                        for pid, start_time in sorted(members)],
            "missing_members": missing,
        }
        if complete:
            for field in ("cpu_ns", "rss_bytes", "rchar_bytes", "wchar_bytes",
                          "read_bytes", "write_bytes"):
                group[field] = sum(row[field] for row in rows)
        else:
            for field in ("cpu_ns", "rss_bytes", "rchar_bytes", "wchar_bytes",
                          "read_bytes", "write_bytes"):
                group[field] = None
        groups[spec.name] = group
    all_complete = (not truncated and all(group["status"] == "observed"
                                          for group in groups.values()))
    totals = {
        "process_count": len(process_rows),
        "known_process_count": sum(1 for row in process_rows if row.get("known")),
    }
    for field in ("cpu_ns", "rss_bytes", "rchar_bytes", "wchar_bytes",
                  "read_bytes", "write_bytes"):
        totals[field] = (sum(row[field] for row in process_rows)
                         if all_complete else None)
    sample = {
        "at_ns": time.monotonic_ns(),
        "status": "observed" if all_complete else "unknown",
        "inventory_complete": not truncated,
        "groups": groups,
        "processes": process_rows,
        "deduplicated_processes": sum(len(members) for members in group_members.values()) - len(process_rows),
        "totals": totals,
    }
    return sample, group_members


def observe(owned: Iterable[RootSpec] | Mapping[str, RootSpec], *,
            shared: Iterable[RootSpec] | Mapping[str, RootSpec] | None = None,
            duration_s: float = 0, interval_s: float = .2,
            max_members: int = MAX_MEMBERS) -> dict:
    """Observe owned and explicitly shared process trees for a bounded interval."""

    duration = _duration(duration_s, "duration_s", zero=True)
    interval = _duration(interval_s, "interval_s")
    if duration > MAX_DURATION_SECONDS:
        raise ValueError("duration_s exceeds the bounded observation limit")
    if not MIN_INTERVAL_SECONDS <= interval <= MAX_INTERVAL_SECONDS:
        raise ValueError("interval_s is outside the bounded range")
    if (isinstance(max_members, bool) or type(max_members) is not int
            or not 1 <= max_members <= MAX_MEMBERS):
        raise ValueError("max_members is outside the bounded range")
    specs = _coerce_specs(owned, "owned") + _coerce_specs(shared, "shared")
    if not specs:
        raise ValueError("at least one owned process group is required")
    if len(specs) > MAX_GROUPS or len({spec.name for spec in specs}) != len(specs):
        raise ValueError("duplicate or excessive process groups")
    if duration and int(math.ceil(duration / interval)) + 1 > MAX_SAMPLES:
        raise ValueError("observation would exceed the sample bound")
    if duration and (int(math.ceil(duration / interval)) + 1) * max_members > MAX_MEMBER_ROWS:
        raise ValueError("observation would exceed the member-row bound")
    samples = []
    previous: dict[str, set[tuple[int, int]]] = {}
    deadline = time.monotonic() + duration
    while True:
        sample, previous = _sample(specs, previous, max_members=max_members,
                                   max_inventory=MAX_INVENTORY)
        samples.append(sample)
        if not duration or time.monotonic() >= deadline:
            break
        time.sleep(min(interval, max(0, deadline - time.monotonic())))
    status = "observed" if all(sample["status"] == "observed" for sample in samples) else "unknown"
    return {
        "schema": 1,
        "platform": "linux-procfs" if os.name == "posix" and PROC_ROOT.is_dir() else "unsupported",
        "clock": "monotonic_ns",
        "status": status,
        "duration_s": duration,
        "interval_s": interval,
        "groups": [{"name": spec.name, "kind": spec.kind, "pid": spec.pid,
                    "start_time": spec.start_time} for spec in specs],
        "samples": samples,
    }


def _parse_spec(value: str, kind: str) -> RootSpec:
    try:
        name, identity = value.split("=", 1)
        pid, start_time = identity.split(":", 1)
        return RootSpec(name, int(pid), int(start_time), kind)
    except (AttributeError, TypeError, ValueError):
        raise ValueError("group must be NAME=PID:START_TIME") from None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="bounded owned process-tree accounting")
    parser.add_argument("--group", action="append", default=[], metavar="NAME=PID:START_TIME",
                        help="owned root; START_TIME is /proc/PID/stat field 22")
    parser.add_argument("--shared", action="append", default=[], metavar="NAME=PID:START_TIME",
                        help="explicit shared-service root, deduplicated from owned trees")
    parser.add_argument("--duration", type=float, default=0, help="seconds, bounded to 8192 samples")
    parser.add_argument("--interval", type=float, default=.2, help="seconds between samples")
    parser.add_argument("--max-members", type=int, default=MAX_MEMBERS)
    parser.add_argument("--output", type=Path, help="write JSON here instead of stdout")
    args = parser.parse_args(argv)
    try:
        owned = [_parse_spec(value, "owned") for value in args.group]
        shared = [_parse_spec(value, "shared") for value in args.shared]
        result = observe(owned, shared=shared, duration_s=args.duration,
                         interval_s=args.interval, max_members=args.max_members)
    except (TypeError, ValueError) as exc:
        parser.error(str(exc))
    output = json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n"
    if args.output is None:
        print(output, end="")
    else:
        args.output.write_text(output, encoding="utf-8")
    return 0 if result["status"] == "observed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
