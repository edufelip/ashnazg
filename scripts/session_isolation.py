"""Generate the two-owner stress workload and independently check its evidence."""
import argparse
import json
from pathlib import Path

from .suite_evidence import check_manifest, verify
from .suite_io import decode, encode, persist, read
from .suite_plan import MAX_MANIFEST


def workload():
    counter = {"testId": "dev.ashnazg.fixture:id/increment"}
    field = {"testId": "dev.ashnazg.fixture:id/input"}
    for side, taps in (("left", 100), ("right", 115)):
        marker = f"isolated {side}"
        steps = [dict(op="text", id="tag", target=field, value=marker)]
        for n in range(1, taps + 1):
            steps.append(dict(op="tap", id=f"tap-{n}", target=counter))
            steps.append(dict(op="assert_text", id=f"counter-{n}", target=counter,
                              equals=f"Count: {n}"))
            if n == 1 or n % 10 == 0 or n == taps:
                steps.append(dict(op="assert_text", id=f"marker-{n}", target=field, equals=marker))
        yield dict(schema=1, case_id=f"isolation.{side}", steps=steps,
                   requires=["ui.tree", "ui.text", "ui.tap", "ui.screenshot"])


def generate(path):
    path.mkdir(mode=0o700, exist_ok=False)
    for flow in workload():
        persist(path / (flow["case_id"] + ".json"), encode(flow))


def assess(path, run_id, digest):
    plan = check_manifest(read(path / "manifest.json", MAX_MANIFEST), digest)
    if (plan["strategy"] != "split" or plan["workers"] != 2 or
            plan["inputs"].get("cleanup_protocol") != "adb-v1" or
            verify(path, run_id, digest)["status"] != "passed"):
        raise ValueError("required two-worker run or cleanup evidence is missing")
    expected = list(workload())
    if [plan["cases"][name]["flow"] for name, _ in plan["entries"]] != expected:
        raise ValueError("wrong workload")
    workers, starts, ends, counts, observations = [], [], [], [], []
    for i, flow in enumerate(expected):
        cleanup = decode(read(path / f"{i}.cleanup"))
        workers.append(cleanup)
        starts.append(cleanup["started_ns"])
        ends.append(cleanup["finished_ns"] - cleanup["cleanup_ns"])
        events = [decode(line) for line in read(path / "recordings" / str(i) / "events.jsonl",
                                                 8 << 20).splitlines()]
        frames = [row["payload"] for row in events if row["kind"] == "frame"]
        actions = [row["payload"]["id"] for row in events if row["kind"] == "action"]
        taps = sum(step["op"] == "tap" for step in flow["steps"])
        if ([p.get("seq") for p in frames] != list(range(taps + 1)) or
                len({p.get("sha256") for p in frames}) != taps + 1 or
                actions != [s["id"] for s in flow["steps"]]):
            raise ValueError("missing or duplicated action or marker evidence")
        samples = [p.get("observed_ns") for p in frames]
        if any(t is not None for t in samples):
            if (not all(type(t) is int and starts[-1] <= t <= ends[-1] for t in samples)
                    or any(a >= b for a, b in zip(samples, samples[1:]))):
                raise ValueError("frame time outside the assigned session")
            observations.append(samples)
        counts.append(taps)
    for key in ("worker_id", "session_id", "owner_id"):
        if len({item[key] for item in workers}) != 2:
            raise ValueError("workers shared identity")
    if len({w["teardown"]["boot_sha256"] for w in workers}) != 2 or min(ends) <= max(starts):
        raise ValueError("a concurrent run on independent guests is required")
    later_frames = None
    if len(observations) == 2:
        first = min(w["finished_ns"] for w in workers)
        later_frames = sum(t > first for samples in observations for t in samples)
    return dict(schema=1, status="passed", run_id=run_id, manifest_sha256=digest,
                counters=counts, verified_frames=[n+1 for n in counts], independent_boots=2,
                overlap_ns=min(ends)-max(starts), verified_releases=2,
                frames_after_first_release=later_frames)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--generate", type=Path)
    mode.add_argument("--verify", nargs=3, metavar=("DIR", "RUN_ID", "SHA256"))
    args = parser.parse_args()
    try:
        if args.generate:
            generate(args.generate)
        else:
            directory, run_id, digest = args.verify
            print(json.dumps(assess(Path(directory), run_id, digest), sort_keys=True))
    except (KeyError, AttributeError, OSError, TypeError, ValueError) as exc:
        parser.error(f"missing or incompatible isolation evidence ({type(exc).__name__})")


if __name__ == "__main__":
    main()
