"""Observe the host once per interval, including shared costs and background noise."""
from math import isfinite
import os
from pathlib import Path
from threading import Event, Thread
from time import monotonic_ns


def metrics(count, seconds, baseline, samples):
    if (type(count) is not int or count < 0 or type(seconds) not in (float, int)
            or not isfinite(seconds) or seconds <= 0):
        raise ValueError("invalid workload interval")
    delta = None
    if baseline is not None and samples and None not in samples:
        delta = max(samples) - baseline
    return count * 3600 / seconds, delta


def sample():
    """Linux totals, with guest ticks already included in user/nice."""
    try:
        rows = Path("/proc/meminfo").read_text().splitlines()
        mem = {r.split(":")[0]: int(r.split()[1])*1024 for r in rows if r.endswith(" kB")}
        ticks = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
        cpu_ns = sum(ticks[i] for i in (0, 1, 2, 5, 6, 7)) * 10**9 // os.sysconf("SC_CLK_TCK")
        psi = Path("/proc/pressure/memory").read_text().splitlines()
        full = next(int(r.split("total=")[1]) for r in psi if r.startswith("full "))
        row = dict(at_ns=monotonic_ns(), memory_bytes=mem["MemTotal"]-mem["MemAvailable"],
                   swap_bytes=mem["SwapTotal"]-mem["SwapFree"], cpu_ns=cpu_ns, psi_full_us=full)
        row.update(_cgroup_sample())
        return row
    except (OSError, KeyError, ValueError, StopIteration, IndexError, ZeroDivisionError):
        return None


def _read_int(path, *, multiplier=1):
    try:
        value = int(Path(path).read_text().strip())
        return value * multiplier if value >= 0 else None
    except (OSError, ValueError, TypeError):
        return None


CGROUP_MOUNT = Path("/sys/fs/cgroup")


def _cgroup_root():
    """Return the v2 cgroup directory without claiming host-wide ownership."""

    try:
        relative = next(line[3:] for line in Path("/proc/self/cgroup").read_text().splitlines()
                        if line.startswith("0::"))
    except (OSError, StopIteration):
        return None
    if not relative.startswith("/") or ".." in Path(relative).parts:
        return None
    root = CGROUP_MOUNT / relative.lstrip("/")
    try:
        if not root.is_dir() or root.resolve(strict=True) != root:
            return None
    except (OSError, RuntimeError):
        return None
    return root


def _effective_concurrency(root):
    """Use the smaller effective affinity and cgroup CPU quota, if observed."""

    try:
        affinity = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        affinity = None
    if root is None or not root.is_relative_to(CGROUP_MOUNT):
        return None
    values = [affinity] if affinity else []
    # A leaf can be unlimited while an ancestor constrains the whole slice.
    while root != CGROUP_MOUNT:
        try:
            limit, period = root.joinpath("cpu.max").read_text().split()
            period = int(period)
            if period <= 0:
                return None
            if limit != "max":
                limit = int(limit)
                if limit <= 0:
                    return None
                values.append(max(1, limit // period))
        except (OSError, ValueError):
            return None
        root = root.parent
    return min(values) if values else None


def _cgroup_sample():
    """Read optional per-process cgroup counters; missing streams stay null."""

    root = _cgroup_root()
    row = {
        "effective_concurrency": _effective_concurrency(root),
        "cgroup_current_bytes": None,
        "cgroup_anon_bytes": None,
        "cgroup_file_bytes": None,
        "cgroup_peak_bytes": None,
        "cpu_throttled_ns": None,
    }
    if root is None:
        return row
    row["cgroup_current_bytes"] = _read_int(root / "memory.current")
    row["cgroup_peak_bytes"] = _read_int(root / "memory.peak")
    try:
        stats = {}
        for line in root.joinpath("memory.stat").read_text().splitlines():
            key, value = line.split()[:2]
            stats[key] = int(value)
        for field in ("anon", "file"):
            value = stats.get(field)
            row[f"cgroup_{field}_bytes"] = value if type(value) is int and value >= 0 else None
    except (OSError, ValueError):
        pass
    try:
        for line in root.joinpath("cpu.stat").read_text().splitlines():
            key, value = line.split()[:2]
            if key == "throttled_usec":
                value = int(value)
                row["cpu_throttled_ns"] = value * 1000 if value >= 0 else None
                break
    except (OSError, ValueError):
        pass
    return row


def aggregate(samples, count):
    summary = dict(scope="whole_host", attributable=False, complete=False, sample_count=len(samples),
                   peak_incremental_bytes=None, cpu_seconds_per_journey=None, swap_delta_bytes=None,
                   pressure_full_us=None, max_gap_ns=None, baseline_bytes=None,
                   effective_concurrency=None, cgroup_peak_bytes=None,
                   cgroup_current_delta_bytes=None, cpu_throttled_delta_ns=None)
    keys = ("at_ns", "memory_bytes", "cpu_ns", "swap_bytes", "psi_full_us")
    if (len(samples) < 2 or any(not isinstance(row, dict) or
            any(type(row.get(k)) is not int or row[k] < 0 for k in keys) for row in samples)):
        return summary
    gaps = [b["at_ns"]-a["at_ns"] for a,b in zip(samples, samples[1:])]
    if (min(gaps) <= 0 or max(gaps) > 2_000_000_000 or
            any(b[k] < a[k] for a,b in zip(samples, samples[1:]) for k in ("cpu_ns", "psi_full_us"))):
        return summary
    first, last = samples[0], samples[-1]
    effective = [row.get("effective_concurrency") for row in samples
                 if type(row.get("effective_concurrency")) is int
                 and row["effective_concurrency"] > 0]
    cgroup_peaks = [row.get("cgroup_peak_bytes") for row in samples
                    if type(row.get("cgroup_peak_bytes")) is int
                    and row["cgroup_peak_bytes"] >= 0]
    currents = [row.get("cgroup_current_bytes") for row in samples]
    throttled = [row.get("cpu_throttled_ns") for row in samples]
    current_delta = None
    throttled_delta = None
    if (len(currents) == len(samples) and all(type(value) is int and value >= 0 for value in currents)):
        current_delta = currents[-1] - currents[0]
    if (len(throttled) == len(samples)
            and all(type(value) is int and value >= 0 for value in throttled)
            and all(b >= a for a, b in zip(throttled, throttled[1:]))):
        throttled_delta = throttled[-1] - throttled[0]
    return dict(summary, complete=True, max_gap_ns=max(gaps), baseline_bytes=first["memory_bytes"],
                peak_incremental_bytes=max(row["memory_bytes"] for row in samples[1:])-first["memory_bytes"],
                cpu_seconds_per_journey=((last["cpu_ns"]-first["cpu_ns"])/1e9/count if count else None),
                swap_delta_bytes=last["swap_bytes"]-first["swap_bytes"],
                pressure_full_us=last["psi_full_us"]-first["psi_full_us"],
                effective_concurrency=min(effective) if len(effective) == len(samples) else None,
                cgroup_peak_bytes=max(cgroup_peaks) if len(cgroup_peaks) == len(samples) else None,
                cgroup_current_delta_bytes=current_delta,
                cpu_throttled_delta_ns=throttled_delta)


class HostSampler:
    """Bounded observation. A lost interval invalidates cost estimates, never the case verdict."""

    def __init__(self):
        self.samples = []
        self.stop = Event()

    def __enter__(self):
        self.samples.append(sample())
        self.thread = Thread(target=self._collect, daemon=True, name="suite-host-observer")
        self.thread.start()
        return self

    def _collect(self):
        while not self.stop.wait(.2):
            if len(self.samples) >= 8192:
                self.samples.append(None)
                return
            self.samples.append(sample())

    def __exit__(self, *args):
        self.stop.set()
        self.thread.join(2)
        self.samples.append(None if self.thread.is_alive() else sample())
