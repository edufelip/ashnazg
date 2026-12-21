"""Freeze branch-independent work identities before reserving a worker."""
import graphlib
import re
from pathlib import Path

from .suite_io import MIB, decode, encode, read, sha

MAX_CASES = 10_000
MAX_ENTRIES = 100_000
MAX_WORKERS = 64
MAX_MANIFEST = 32 * MIB
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")


def names(items):
    if (not isinstance(items, (tuple, list)) or
            any(not isinstance(s, str) or not NAME.fullmatch(s) for s in items)
            or len(set(items)) != len(items)):
        raise ValueError("invalid or duplicate identifier")
    return tuple(items)


def expand(cases, workers, strategy):
    if type(workers) is not int or not 1 <= workers <= MAX_WORKERS or strategy not in ("split", "repeat"):
        raise ValueError("invalid worker count or strategy")
    cases = names(cases)
    repeats = workers if strategy == "repeat" else 1
    if not 1 <= len(cases) <= MAX_CASES or len(cases) * repeats > MAX_ENTRIES:
        raise ValueError("invalid suite size")
    return tuple((case, replica) for replica in range(repeats) for case in cases)


def load_cases(directory, platform, capabilities=None):
    from .flow_spec import parse_flow, resolve_flow
    directory = Path(directory)
    if not directory.is_dir() or directory.is_symlink():
        raise ValueError("suite must be a directory")
    policy = {}
    cases = {}
    budget = 16 * MIB
    for path in directory.glob("*.json"):
        if len(cases) >= MAX_CASES and path.name != "suite.json":
            raise ValueError("too many flows")
        data = read(path, min(budget, MIB))
        budget -= len(data)
        raw = decode(data)
        if path.name == "suite.json":
            if not isinstance(raw, dict):
                raise ValueError("invalid suite policy")
            policy = raw
            continue
        spec = resolve_flow(parse_flow(raw), platform)
        if spec.case_id in cases:
            raise ValueError("duplicate case")
        if capabilities is not None and not set(spec.requires).issubset(capabilities):
            raise ValueError("unsupported required capability")
        assertions = names([step.id for step in spec.steps if step.op.startswith("assert_")])
        if not assertions:
            raise ValueError("each flow requires an assertion")
        cases[spec.case_id] = {"flow": raw, "flow_sha256": sha(encode(raw)),
                               "assertions": list(assertions)}
    if not cases or not policy.keys() <= cases.keys():
        raise ValueError("empty suite or missing case")
    names(tuple(cases))
    for case, entry in cases.items():
        rules = policy.get(case, {})
        if not isinstance(rules, dict) or rules.keys() - {"needs", "locks", "estimate_ms"}:
            raise ValueError("invalid scheduling rules")
        entry["needs"] = list(names(rules.get("needs", [])))
        entry["locks"] = list(names(rules.get("locks", [])))
        if (not set(entry["needs"]) <= cases.keys() or len(entry["locks"]) > 64
                or len(entry["needs"]) > 256):
            raise ValueError("invalid dependencies or resource locks")
        estimate = rules.get("estimate_ms")
        if estimate is not None and (type(estimate) is not int or not 1 <= estimate <= 86_400_000):
            raise ValueError("invalid duration")
        entry["estimate_ms"] = estimate
    graphlib.TopologicalSorter({k: v["needs"] for k, v in cases.items()}).prepare()
    return dict(sorted(cases.items()))


def freeze(directory, workers, strategy, *, platform, inputs, capabilities=None):
    cases = load_cases(directory, platform, capabilities)
    entries = expand(tuple(cases), workers, strategy)
    workload = {"cases": cases, "inputs": inputs, "platform": platform}
    result = {"schema": 1, **workload, "workload_sha256": sha(encode(workload)),
              "strategy": strategy, "workers": workers,
              "entries": [[case, replica] for case, replica in entries]}
    if len(encode(result)) > MAX_MANIFEST:
        raise ValueError("manifest exceeds limit")
    return result
