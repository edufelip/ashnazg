"""Join immutable intents, issued assignments, outcomes and cleanup. Never trust a worker's total."""
import graphlib
import re
from pathlib import Path

from .suite_io import decode, encode, read, sha
from .suite_plan import MAX_MANIFEST, NAME, expand, names

STATES = ("infrastructure_error", "canceled", "inconclusive", "failed",
          "blocked", "unsupported", "passed")
FIELDS = ("run_id", "manifest_sha256", "case_id", "replica", "attempt",
          "worker_id", "session_id", "generation", "backend", "mode")


def belongs(assignment, row):
    return all(k in assignment and k in row and type(row[k]) is type(assignment[k])
               and row[k] == assignment[k] for k in FIELDS)


def classify(plan, rows):
    try:
        return _classify(plan, rows)
    except (KeyError, TypeError, AttributeError, ValueError):
        return "incomplete"


def _classify(plan, rows):
    first, seen = {}, set()
    if not plan or any(not names(ids) for ids in plan.values()):
        return "incomplete"
    for row in rows:
        key = (row["case_id"], row["replica"])
        attempt = row["attempt"]
        if (type(key[1]) is not int or key not in plan or type(attempt) is not int
                or attempt < 1 or (key, attempt) in seen or row["status"] not in STATES):
            return "incomplete"
        seen.add((key, attempt))
        assertions = row["assertions"]
        if not isinstance(assertions, list):
            return "incomplete"
        ids = tuple(a["id"] for a in assertions)
        expected = tuple(plan[key])
        if ids != expected[:len(ids)] or any(a["status"] not in STATES for a in assertions):
            return "incomplete"
        if row["status"] == "passed" and (
                ids != expected or any(a["status"] != "passed" for a in assertions)):
            return "incomplete"
        if row["status"] == "failed" and not (
                any(a["status"] == "failed" for a in assertions)
                or row.get("failure_stage") in ("launch", "readiness", "pixel_mismatch")):
            return "incomplete"
        if attempt == 1:
            first[key] = row["status"]
    if first.keys() != plan.keys() or any(n > 1 and (k, n - 1) not in seen for k, n in seen):
        return "incomplete"
    return next(state for state in STATES if state in first.values())


def check_manifest(data, digest):
    if sha(data) != digest:
        raise ValueError("manifest hash mismatch")
    manifest = decode(data)
    cases = manifest["cases"]
    deps = {name: names(case["needs"]) for name, case in cases.items()}
    if any(dep not in cases for prerequisites in deps.values() for dep in prerequisites):
        raise ValueError("unknown prerequisite")
    graphlib.TopologicalSorter(deps).prepare()
    entries = expand(tuple(cases), manifest["workers"], manifest["strategy"])
    if encode(entries) != encode(manifest["entries"]):
        raise ValueError("invalid expansion")
    workload = {key: manifest[key] for key in ("cases", "inputs", "platform")}
    if sha(encode(workload)) != manifest["workload_sha256"]:
        raise ValueError("workload hash mismatch")
    for case_id, case in cases.items():
        flow = case["flow"]
        expected = [s["id"] for s in flow["steps"] if s["op"].startswith("assert_")]
        if (not names(expected) or expected != case["assertions"] or flow["case_id"] != case_id
                or case["flow_sha256"] != sha(encode(flow))):
            raise ValueError("invalid assertion contract")
    return manifest


def _check_launch(root, index, assignment, case, inputs, result, teardown):
    from .suite_launch import COUNTER, PACKAGE, ready_step

    protocol = inputs["launch_protocol"]
    if protocol not in ("adb-ready-v1", "adb-hold-v1") or inputs["backend"] != "adb":
        raise ValueError("unknown launch protocol")
    if teardown["authority"]["app_identity"] != {"bundle_id": PACKAGE, "digest": inputs["fixture"]}:
        raise ValueError("released session has the wrong application")
    held = protocol == "adb-hold-v1"
    selector = ready_step(case).target["testId"] if held else COUNTER
    required = ("ready", "continued") if held else ("ready",)
    if set(result["launch"]) != set(required):
        raise ValueError("missing launch observation")
    last_snapshot = 0
    for key in required:
        data = read(root / f"{index}.{key}.json")
        observed = decode(data)
        snapshot = observed["snapshot_id"]
        seq = observed["sequence"]
        expected = dict(assignment, schema=1, status="ready" if key == "ready" else "observed",
                        sequence=seq, selector={"testId": selector}, snapshot_id=snapshot,
                        package=PACKAGE, boot_sha256=teardown["boot_sha256"],
                        app_sha256=inputs["fixture"], agent_sha256=inputs["agent"],
                        diagnostic=f"recordings/{index}", held=held)
        if (data != encode(expected) or sha(data) != result["launch"][key]
                or type(snapshot) is not int or snapshot <= last_snapshot
                or type(seq) is not int or (seq != 1 if key == "ready" else not 2 <= seq <= 17)):
            raise ValueError("inconsistent launch observation")
        last_snapshot = snapshot


def _check_one(root, index, identity, case, inputs):
    assertions = case["assertions"]
    assignment = decode(read(root / f"{index}.assigned"))
    if "tombstone" in assignment:
        if any((root / f"{index}.{suffix}").exists() or (root / f"{index}.{suffix}").is_symlink()
               for suffix in ("result", "cleanup")):
            return "incomplete"
        expected = dict(identity, tombstone=assignment["tombstone"])
        if assignment["tombstone"] == "blocked":
            expected["blocked_by"] = assignment["blocked_by"]
        if (assignment["tombstone"] in ("blocked", "canceled", "infrastructure_error")
                and encode(expected) == encode(assignment)):
            return assignment["tombstone"]
        return "incomplete"
    if (not all(encode(assignment[k]) == encode(v) for k, v in identity.items())
            or type(assignment["generation"]) is not int or assignment["generation"] < 1
            or not NAME.fullmatch(assignment["worker_id"])
            or not NAME.fullmatch(assignment["session_id"])
            or assignment["backend"] != inputs["backend"] or assignment["mode"] != inputs["mode"]):
        return "incomplete"
    result = decode(read(root / f"{index}.result"))
    cleanup = decode(read(root / f"{index}.cleanup"))
    if not belongs(assignment, result) or not belongs(assignment, cleanup):
        return "incomplete"
    bundle = root / "recordings" / str(index)
    if bundle.is_symlink() or bundle.parent.is_symlink():
        return "incomplete"
    for name in ("receipt.json", "events.jsonl", "manifest.json"):
        if sha(read(bundle / name, 8 << 20)) != result["recording"][name]:
            return "incomplete"
    receipt = decode(read(bundle / "receipt.json"))
    if (not belongs(assignment, receipt) or receipt["status"] != result["status"]
            or receipt["assertions"] != result["assertions"]):
        return "incomplete"
    if cleanup["verified"] is not True:
        return "infrastructure_error"
    if "launch_protocol" in inputs and inputs.get("cleanup_protocol") != "adb-v1":
        return "incomplete"
    if inputs.get("cleanup_protocol") == "adb-v1":
        teardown = cleanup["teardown"]
        final = teardown["authority"]
        if (final["state"] != "released" or final["endpoints"] != []
                or any(encode(final[k]) != encode(assignment[k])
                       for k in ("session_id", "owner_id", "generation", "mode", "backend"))
                or any(assignment[k] != cleanup[k] or assignment[k] != result[k] for k in ("owner_id",))
                or any(type(cleanup[k]) is not int or cleanup[k] < 0
                       for k in ("started_ns", "finished_ns", "cleanup_ns", "queue_ns"))
                or cleanup["finished_ns"] - cleanup["started_ns"] < cleanup["cleanup_ns"]):
            return "incomplete"
        if result["status"] in ("passed", "failed") and (
                teardown["stopped"] != ["dev.ashnazg.agent", "dev.ashnazg.fixture"]
                or teardown["forward"] != "removed"
                or not re.fullmatch(r"[0-9a-f]{64}", teardown["boot_sha256"])):
            return "incomplete"
        if "launch_protocol" in inputs and result["status"] in ("passed", "failed"):
            _check_launch(root, index, assignment, case, inputs, result, teardown)
    return classify({(identity["case_id"], identity["replica"]): assertions}, [result])


def summarize(cases, *, integrity=True):
    values = list(cases.values())
    if not values or not integrity or "incomplete" in values:
        status = "incomplete"
    else:
        status = next(state for state in STATES if state in values)
    return {"status": status, "exit_code": {"passed": 0, "failed": 1}.get(status, 2),
            "expected": len(values), "passed": values.count("passed"), "cases": cases}


def verify(root, run_id, manifest_sha256):
    root = Path(root)
    bad = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError)
    try:
        manifest = check_manifest(read(root / "manifest.json", MAX_MANIFEST), manifest_sha256)
        if manifest["run_id"] != run_id or manifest["schema"] != 1 or not NAME.fullmatch(run_id):
            raise ValueError("invalid run")
        cases, allowed, causes = {}, set(), {}
        for index, (case, replica) in enumerate(manifest["entries"]):
            identity = dict(run_id=run_id, manifest_sha256=manifest_sha256,
                            case_id=case, replica=replica, attempt=1)
            try:
                status = _check_one(root, index, identity, manifest["cases"][case],
                                    manifest["inputs"])
                allowed.add(f"{index}.assigned")
                if status == "blocked":
                    causes[f"{case}#{replica}"] = decode(read(root / f"{index}.assigned"))["blocked_by"]
                if status not in ("canceled", "blocked") or (root / f"{index}.result").exists():
                    allowed.update((f"{index}.result", f"{index}.cleanup"))
            except bad:
                status = "incomplete"
            cases[f"{case}#{replica}"] = status
        integrity = all(p.name in allowed for p in root.iterdir()
                        if p.suffix in (".assigned", ".result", ".cleanup"))
        for case, replica in manifest["entries"]:
            key = f"{case}#{replica}"
            unmet = [f"{dep}#{replica}" for dep in manifest["cases"][case]["needs"]
                     if cases[f"{dep}#{replica}"] != "passed"]
            if cases[key] == "blocked":
                integrity &= bool(unmet) and causes.get(key) == unmet
            elif unmet and cases[key] != "canceled":
                integrity = False
        summary = summarize(cases, integrity=integrity)
        summary["blocked_by"] = causes if integrity else {}
        return summary
    except bad:
        return summarize({})
