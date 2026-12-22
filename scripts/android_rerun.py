"""Replay a pinned Native fixture suite under fresh Android leases.

No UI operations originate from recorded events. The caller's approved suite
must regenerate the exact workload before the suite worker can be started.
An expected failure retains its failing suite verdict and exit code.
"""
import argparse
import json
import time
from pathlib import Path

from .experience.replay import contains_credential_literal, load_runner_artifact
from .suite_cli import execute, prepare
from .suite_evidence import check_manifest, verify
from .suite_io import MIB, decode, encode, read, sha
from .suite_plan import MAX_MANIFEST


def checked_run(root, pin):
    manifest = check_manifest(read(root / "manifest.json", MAX_MANIFEST), pin["manifest_sha256"])
    if decode(read(root / "identity.json")) != pin or manifest["run_id"] != pin["run_id"]:
        raise ValueError("runner identity mismatch")
    verdict = verify(root, **pin)
    if verdict["status"] not in ("passed", "failed"):
        raise ValueError("incomplete or nonterminal evidence")
    sessions, owners, results = set(), set(), []
    for index, (case, replica) in enumerate(manifest["entries"]):
        assignment = decode(read(root / f"{index}.assigned"))
        row = decode(read(root / f"{index}.result"))
        if row["status"] not in ("passed", "failed") or row.get("failure_stage") is not None:
            raise ValueError("only complete assertion outcomes can be compared")
        flow, evidence = load_runner_artifact(root, case_id=case, replica=replica)
        if contains_credential_literal(flow):
            raise ValueError("credential-like value is not allowed in a replay flow")
        if (not evidence["evidence_verified"] or evidence["manifest_sha256"] != pin["manifest_sha256"]
                or evidence["runner_run_id"] != pin["run_id"]
                or evidence["flow_sha256"] != manifest["cases"][case]["flow_sha256"]):
            raise ValueError("unverified recording")
        sessions.add(assignment["session_id"])
        owners.add(assignment["owner_id"])
        results.append((case, replica, row["status"], [(a["id"], a["status"]) for a in row["assertions"]]))
    if len(sessions) != len(results) or len(owners) != len(results):
        raise ValueError("fixture worker lease was reused")
    return manifest, verdict, sessions, owners, results


def validate_pair(source, rerun):
    left, first, left_sessions, left_owners, before = source
    right, second, right_sessions, right_owners, after = rerun
    if (left["run_id"] == right["run_id"] or left_sessions & right_sessions
            or left_owners & right_owners):
        raise ValueError("rerun requires fresh run, session and owner identities")
    if encode(dict(left, run_id=right["run_id"])) != encode(right):
        raise ValueError("rerun manifest changed")
    if first["status"] == "failed" and not any(
            result == "failed" for _, _, _, assertions in before for _, result in assertions):
        raise ValueError("missing original assertion failure")
    return {"assertions_reproduced": first == second and before == after,
            "visual_equivalence": "unassessed",
            "fresh_sessions": len(right_sessions), "status": second["status"],
            "suite_exit_code": second["exit_code"], "workload_sha256": left["workload_sha256"]}


def rerun(args):
    epoch = time.monotonic_ns()
    pin = {"run_id": args.run_id, "manifest_sha256": args.manifest_sha256}
    source = checked_run(args.source, pin)
    manifest = source[0]
    if manifest["workers"] != len(args.disposable_serial):
        raise ValueError("worker count mismatch")
    inputs = dict(manifest["inputs"])
    if (inputs.get("backend"), inputs.get("mode"), inputs.get("cleanup_protocol")) != (
            "adb", "relaunch", "adb-v1"):
        raise ValueError("requires the dedicated Android fixture worker")
    for key, path in (("agent", args.agent), ("fixture", args.fixture)):
        if sha(read(path, 128 * MIB)) != inputs[key]:
            raise ValueError("APK identity mismatch")
    options = dict(serials=args.disposable_serial, suite=args.suite, execute=True, platform="android",
                   workers=manifest["workers"], strategy=manifest["strategy"], inputs=inputs,
                   agent=args.agent, fixture=args.fixture, output=args.output)
    frozen = prepare(options)
    if encode(dict(frozen, run_id=pin["run_id"])) != encode(manifest):
        raise ValueError("approved suite does not match the original workload")
    if not args.execute:
        return {"plan_matches": True, "executed": False, "workload_sha256": frozen["workload_sha256"]}
    binary = args.binary.resolve(strict=True)
    host_sha256 = sha(read(binary, 128 * MIB))
    summary = execute(str(binary), options, frozen, epoch)
    if sha(read(binary, 128 * MIB)) != host_sha256:
        raise ValueError("host binary changed during rerun")
    fresh = decode(read(args.output / "identity.json"))
    if fresh["run_id"] != summary["run_id"] or fresh["manifest_sha256"] != summary["manifest_sha256"]:
        raise ValueError("unexpected rerun identity")
    result = validate_pair(source, checked_run(args.output, fresh))
    return dict(result, source=pin, rerun=fresh, executed=True, host_sha256=host_sha256)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=Path("target/release/ashnazg"))
    for key in ("source", "suite", "agent", "fixture", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--disposable-serial", action="append", required=True)
    parser.add_argument("--execute", action="store_true")
    result = rerun(parser.parse_args())
    print(json.dumps(result, indent=2, sort_keys=True))
    return result.get("suite_exit_code", 0) if result.get("assertions_reproduced", True) else 2


if __name__ == "__main__":
    raise SystemExit(main())
