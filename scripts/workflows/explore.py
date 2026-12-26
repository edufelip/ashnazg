"""Safe local checkpoint, fork, exploration and replay workflows.

This module is intentionally a small facade over the existing experience
package.  It never starts a device, opens a socket, follows a symlink, or
turns a live-looking object into a synthetic success.  The package dispatcher
passes the verb as ``argv[0]`` to :func:`main`.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Mapping

from scripts.experience.checkpoints import (
    MAX_SEED_BYTES,
    MAX_SEED_FILE_BYTES,
    _load_seed,
    branch_from_seed,
    digest_manifest,
)
from scripts.experience.contracts import identifier, is_relative_path, read_json
from scripts.experience.exploration_fixture import ExplorationFixture
from scripts.experience.minimize import failure_contract, minimize_case, predicate_for_failure
from scripts.experience.replay import contains_credential_literal
from scripts.frontier import MAX_BUDGET, validate_policy
from scripts.suite_io import decode, encode, persist, read, sha
from scripts.workflows.output import require_new_path, write_json_new


MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_REPLAY_RUNS = 256
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_BRANCH_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}\Z")
_CREDENTIAL_FILENAME = re.compile(
    r"(?i)(?:password|passwd|secret|token|credential|authorization|api[-_]?key|private[-_]?key|\.pem$|\.key$)"
)
_CREDENTIAL_CONTENT = re.compile(
    rb"(?i)\b(?:password|passwd|secret|token|authorization|bearer|api[-_]?key)\b[\"']?\s*(?:=|:)"
)


def _reject_symlink_ancestors(path: Path, description: str) -> None:
    """Reject symlinked path components, including an existing parent."""

    current = path if path.is_absolute() else Path.cwd() / path
    for parent in (current, *current.parents):
        if parent.is_symlink():
            raise ValueError(f"{description} cannot contain symlinked path components")


def _safe_identifier(value: Any, description: str) -> str:
    try:
        return identifier(value)
    except ValueError as exc:
        raise ValueError(f"{description} must be a safe semantic identifier") from exc


def _read_bounded_json(path: str | Path) -> Any:
    source = Path(path)
    _reject_symlink_ancestors(source, "input")
    if source.is_symlink() or not source.is_file():
        raise ValueError("input must be a regular file")
    return decode(read(source, MAX_JSON_BYTES))


def _validate_output_directory(path: str | Path) -> Path:
    destination = Path(path)
    _reject_symlink_ancestors(destination, "output")
    if destination.exists():
        raise ValueError("output directory must be fresh")
    if destination.name in {"", ".", ".."}:
        raise ValueError("output directory is invalid")
    return destination


def _validate_output_file(path: str | Path) -> Path:
    destination = Path(path)
    _reject_symlink_ancestors(destination, "output")
    if destination.is_symlink() or destination.is_dir():
        raise ValueError("output must be a regular file path")
    require_new_path(destination)
    return destination


def _safe_state_path(value: Any) -> str:
    if not is_relative_path(value):
        raise ValueError("state file paths must be relative and traversal-free")
    if any(_CREDENTIAL_FILENAME.search(part) for part in Path(value).parts):
        raise ValueError("state cannot contain credential files")
    return value


def _safe_state_bytes(relative: str, data: bytes) -> bytes:
    _safe_state_path(relative)
    if not isinstance(data, bytes) or len(data) > MAX_SEED_FILE_BYTES:
        raise ValueError("state file exceeds its size limit")
    if _CREDENTIAL_CONTENT.search(data):
        raise ValueError("state cannot contain credential material")
    return data


def _state_mapping_files(payload: Any) -> dict[str, bytes]:
    """Convert the friendly JSON shortcut into verified state files.

    ``files`` is a mapping of relative names to JSON values.  A fixture may
    instead provide ``data`` and/or ``screen``; the latter is useful for the
    branch starting-assertion checks.  Any other JSON object becomes
    ``data.json`` so a plain state document is still useful.
    """

    if not isinstance(payload, Mapping):
        values: Mapping[str, Any] = {"data.json": payload}
    elif "files" in payload:
        raw_files = payload["files"]
        if not isinstance(raw_files, Mapping) or not raw_files:
            raise ValueError("files must be a non-empty mapping")
        values = raw_files
    elif "data" in payload or "screen" in payload:
        values = {key: payload[key] for key in ("data", "screen") if key in payload}
        values = {f"{key}.json": value for key, value in values.items()}
    else:
        values = {"data.json": payload}

    result: dict[str, bytes] = {}
    total = 0
    for raw_name, value in values.items():
        name = _safe_state_path(raw_name)
        try:
            data = encode(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"state value for {name} is not JSON-safe") from exc
        data = _safe_state_bytes(name, data)
        if name in result:
            raise ValueError("state contains duplicate file paths")
        total += len(data)
        if total > MAX_SEED_BYTES:
            raise ValueError("state exceeds its size limit")
        result[name] = data
    if not result:
        raise ValueError("state must contain at least one file")
    return dict(sorted(result.items()))


def _directory_state_files(source: Path) -> dict[str, bytes]:
    """Read a source directory without trusting its manifest or links."""

    if source.is_symlink() or not source.is_dir():
        raise ValueError("state directory must be a regular directory")
    manifest = source / "checkpoint.json"
    if manifest.exists() or manifest.is_symlink():
        # An existing checkpoint is treated as a pinned source.  This retains
        # the experience module's complete branch identity and credential
        # checks instead of silently accepting a stale state directory.
        try:
            _manifest, _pin, contents = _load_seed(source)
        except (OSError, ValueError) as exc:
            raise ValueError("source checkpoint is invalid") from exc
        return dict(sorted((name, _safe_state_bytes(name, data)) for name, data in contents.items()))

    files: dict[str, bytes] = {}
    total = 0
    for item in source.rglob("*"):
        if item.is_symlink():
            raise ValueError("state directory cannot contain symlinks")
        if item.is_dir():
            continue
        if not item.is_file() or item.stat().st_nlink != 1:
            raise ValueError("state requires independent regular files")
        name = _safe_state_path(item.relative_to(source).as_posix())
        data = _safe_state_bytes(name, read(item, MAX_SEED_FILE_BYTES))
        if name in files:
            raise ValueError("state contains duplicate file paths")
        total += len(data)
        if total > MAX_SEED_BYTES:
            raise ValueError("state exceeds its size limit")
        files[name] = data
    if not files:
        raise ValueError("state directory must contain a regular state file")
    return dict(sorted(files.items()))


def _new_checkpoint(source: str | Path, destination: str | Path) -> dict[str, Any]:
    """Create a verified disposable checkpoint from a JSON file or directory."""

    source_path = Path(source)
    _reject_symlink_ancestors(source_path, "state input")
    destination_path = _validate_output_directory(destination)
    source_resolved = source_path.resolve()
    destination_resolved = destination_path.resolve()
    if source_resolved == destination_resolved or source_resolved in destination_resolved.parents:
        raise ValueError("checkpoint destination must not be inside the source")
    if source_path.is_dir():
        files = _directory_state_files(source_path)
    else:
        files = _state_mapping_files(_read_bounded_json(source_path))

    entries = [{"path": name, "sha256": sha(data)} for name, data in sorted(files.items())]
    manifest: dict[str, Any] = {
        "schema": 1,
        "source_kind": "disposable_mock",
        "live_execution": "not_performed",
        "generation": 0,
        "state_sha256": digest_manifest(entries),
        "files": entries,
    }
    destination_path.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        for name, data in files.items():
            target = destination_path / name
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            target.parent.chmod(0o700)
            persist(target, data)
        persist(destination_path / "checkpoint.json", encode(manifest))
    except BaseException:
        # This is the newly created directory only; no caller state is
        # touched.  Best-effort cleanup keeps a failed publication invisible.
        import shutil

        shutil.rmtree(destination_path)
        raise
    return manifest


def checkpoint(source: str | Path, destination: str | Path) -> dict[str, Any]:
    manifest = _new_checkpoint(source, destination)
    return {"schema": 1, "operation": "checkpoint", "status": "passed",
            "output": str(destination), "manifest": manifest,
            "live_execution": "not_performed", "evidence_scope": "disposable_mock"}


def fork(source: str | Path, destination: str | Path, *, name: str, seed: int,
         parent_sha256: str | None = None, parent_generation: int | None = None,
         expect_screen: str | None = None, expect_visible: str | None = None) -> dict[str, Any]:
    if not isinstance(name, str) or _BRANCH_NAME.fullmatch(name) is None:
        raise ValueError("branch name must be a safe identifier")
    if type(seed) is not int or isinstance(seed, bool) or seed < 0:
        raise ValueError("seed must be a non-negative integer")
    if parent_sha256 is not None and _HEX.fullmatch(parent_sha256) is None:
        raise ValueError("parent SHA-256 must be lowercase hexadecimal")
    if parent_generation is not None and (type(parent_generation) is not int or parent_generation < 0):
        raise ValueError("parent generation must be a non-negative integer")
    manifest = branch_from_seed(source, destination, branch=name, seed_value=seed,
                                expected_parent_sha256=parent_sha256,
                                expected_generation=parent_generation,
                                expected_screen=expect_screen,
                                expected_visible=expect_visible)
    return {"schema": 1, "operation": "fork", "status": "passed",
            "output": str(destination), "manifest": manifest,
            "live_execution": "not_performed", "evidence_scope": "disposable_mock"}


def _fixture_policy(payload: Mapping[str, Any], budget: int) -> tuple[ExplorationFixture, Any]:
    if type(budget) is not int or isinstance(budget, bool) or not 0 <= budget <= MAX_BUDGET:
        raise ValueError(f"budget must be an integer from 0 to {MAX_BUDGET}")
    fixture = ExplorationFixture(dict(payload))
    policy = validate_policy(fixture.request(budget))
    return fixture, policy


def _goal_kind(payload: Mapping[str, Any], goal: str) -> str:
    goal = _safe_identifier(goal, "goal")
    screens = payload.get("screens")
    if not isinstance(screens, Mapping):
        raise ValueError("fixture screens are required")
    if goal in screens:
        return "screen"
    for nodes in screens.values():
        if isinstance(nodes, list) and any(isinstance(node, Mapping) and node.get("testId") == goal for node in nodes):
            return "testId"
    raise ValueError("goal is not a declared screen or test ID")


def _goal_report(payload: Mapping[str, Any], goal: str, budget: int, seed: int) -> dict[str, Any]:
    fixture, policy = _fixture_policy(payload, budget)
    kind = _goal_kind(payload, goal)
    # Reuse the same frontier planner as live Android.  The fixture itself is
    # the explicit offline adapter, so no device or network can be reached.
    from scripts.frontier import run as frontier_run

    report = frontier_run(fixture.request(budget), fixture, goal=goal, goal_kind=kind)
    reached = report.get("goal_reached") is True
    stop_reason = report.get("stop_reason")
    if reached:
        status = "passed"
    else:
        status = "inconclusive"
        if stop_reason == "frontier_exhausted":
            stop_reason = "goal_unreachable"
    report.update({
        "operation": "explore",
        "status": status,
        "execution_kind": "offline_fixture_goal_exploration",
        "live_execution": "not_performed",
        "evidence_scope": "disposable_mock",
        "live_backend": False,
        "network_calls": 0,
        "external_calls": 0,
        "seed": seed,
        "goal": goal,
        "goal_kind": kind,
        "goal_reached": reached,
        "stop_reason": stop_reason,
        "explored_states": len(report.get("graph", {}).get("nodes", [])),
    })
    return report


def explore_fixture_file(source: str | Path, *, goal: str, budget: int, seed: int = 0) -> dict[str, Any]:
    payload = _read_bounded_json(source)
    if not isinstance(payload, Mapping):
        raise ValueError("exploration fixture must be a JSON object")
    if type(seed) is not int or isinstance(seed, bool):
        raise ValueError("seed must be an integer")
    return _goal_report(payload, goal, budget, seed)


def explore_live(request: Mapping[str, Any], adapter: Any, *, goal: str, seed: int = 0) -> dict[str, Any]:
    """Run the repository's explicit live adapter with fail-closed fencing.

    This API is intentionally separate from the JSON CLI: callers must supply
    the already-owned adapter.  The frontier module performs the live marker
    checks before observation and before each action.  Live exploration cannot
    use Back because that would make ownership/recovery ambiguous.
    """

    if getattr(adapter, "live_backend", None) is not True or getattr(adapter, "offline_only", None) is not False:
        raise ValueError("live exploration requires an explicit live adapter")
    if not isinstance(request, Mapping):
        raise ValueError("live request must be an object")
    budget = request.get("budget")
    if type(budget) is not int or isinstance(budget, bool) or not 0 <= budget <= MAX_BUDGET:
        raise ValueError(f"budget must be an integer from 0 to {MAX_BUDGET}")
    if request.get("allow_back", False):
        raise ValueError("live exploration cannot use Back")
    policy = validate_policy(dict(request))
    goal = _safe_identifier(goal, "goal")
    if goal in policy.allowed:
        goal_kind = "screen"
    elif any(goal in actions for actions in policy.allowed.values()):
        goal_kind = "testId"
    else:
        raise ValueError("goal is not a declared screen or approved test ID")
    from scripts.frontier import _run_android

    report = _run_android(policy, adapter, goal=goal, goal_kind=goal_kind)
    goal_reached = report.get("goal_reached") is True
    report.update({"operation": "explore", "seed": seed, "goal": goal,
                   "goal_kind": goal_kind, "goal_reached": goal_reached,
                   "execution_kind": "live_android_goal_exploration",
                   "live_execution": "performed" if report.get("live_backend") is True else "inconclusive",
                   "evidence_scope": "owner_fenced_android"})
    if not report["goal_reached"]:
        report["status"] = "inconclusive"
    return report


def explore_live_plan(plan_source: str | Path, *, goal: str, budget: int, ashnazg: str | Path,
                      session_id: str, generation: int, owner_id: str,
                      proof_file: str | Path, seed: int = 0) -> dict[str, Any]:
    """Run the existing owner-fenced Android explorer for an explicit plan.

    The slightly verbose arguments mirror ``scripts.explore_android``.  The
    trusted Rust binary remains the only component that holds the private
    proof and contacts the guest; this wrapper merely connects the workflow
    verb to that already-tested path.  No ``--live`` invocation can fall back
    to the offline fixture adapter.
    """

    if not isinstance(session_id, str) or not session_id:
        raise ValueError("live exploration requires a session ID")
    if type(generation) is not int or isinstance(generation, bool) or generation < 1:
        raise ValueError("live exploration requires a positive generation")
    if not isinstance(owner_id, str) or not owner_id:
        raise ValueError("live exploration requires an owner ID")
    source = Path(plan_source)
    payload = _read_bounded_json(source)
    if not isinstance(payload, dict):
        raise ValueError("live Android plan must be a JSON object")
    # Import only after explicit live input was requested.  The helper builds
    # an argv list for a trusted executable and never invokes a shell.
    from scripts.explore_android import _host_step, explore as android_explore, validate_goal, validate_plan

    plan = validate_plan(payload, budget)
    goal_spec = validate_goal(plan, goal)
    if goal_spec is None:
        raise ValueError("live exploration requires a goal")
    namespace = argparse.Namespace(
        ashnazg=Path(ashnazg), session_id=session_id, generation=generation,
        owner_id=owner_id, proof_file=Path(proof_file),
    )
    report = android_explore(payload, budget, _host_step(namespace), goal=goal)
    # The Android explorer has already classified the goal as a screen or an
    # approved control ID.  Do not infer a screen goal from a path or a tap
    # alias with the same name.  That would turn an initial Home observation
    # into a false success when the goal screen was never observed.
    goal_reached = report.get("goal_reached") is True
    report.update({"operation": "explore", "workflow_backend": "android-owner-fenced",
                   "seed": seed, "goal": goal, "goal_reached": goal_reached,
                   "goal_kind": goal_spec[0],
                   "live_execution": "performed" if report.get("live_backend") is True else "inconclusive",
                   "evidence_scope": "owner_fenced_android"})
    if not goal_reached:
        report["status"] = "inconclusive"
    return report


def _stable_boolean(predicate: Any, case: Mapping[str, Any]) -> bool | None:
    try:
        first = predicate(copy.deepcopy(dict(case)))
        second = predicate(copy.deepcopy(dict(case)))
    except Exception:
        return None
    if type(first) is not bool or type(second) is not bool or first != second:
        return None
    return first


def replay_failure(source: str | Path, *, max_runs: int = 64) -> dict[str, Any]:
    return replay_case(_read_bounded_json(source), max_runs=max_runs)


def replay_case(case: Mapping[str, Any], *, max_runs: int) -> dict[str, Any]:
    """Execute the same bounded fixture for standalone replay and diagnosis."""
    if type(max_runs) is not int or not 2 <= max_runs <= MAX_REPLAY_RUNS:
        raise ValueError(f"max-runs must be an integer from 2 to {MAX_REPLAY_RUNS}")
    if not isinstance(case, Mapping):
        raise ValueError("failure case must be a JSON object")
    case = dict(case)
    if case.get("environment") != "disposable-mock":
        raise ValueError("replay requires a disposable mock")
    if type(case.get("seed")) is not int or isinstance(case.get("seed"), bool):
        raise ValueError("failure case seed must be an integer")
    if "expected_seed" in case and case["expected_seed"] != case["seed"]:
        raise ValueError("failure case seed does not match expected seed")
    if contains_credential_literal(case):
        raise ValueError("credential-like value is not allowed in a replay case")
    declared_failure = case.get("failure")
    if not isinstance(declared_failure, Mapping) or declared_failure.get("observed") is not True:
        raise ValueError("replay requires an observed failure declaration")
    contract = failure_contract(case)
    if contract["category"] != "assertion" or not contract.get("screen"):
        raise ValueError("replay requires a named failure screen and visibility assertion")
    matches_failure = predicate_for_failure(case)
    fixture = case.get("fixture")
    ExplorationFixture(fixture)  # Validate once before minimizing any steps.

    def predicate(candidate):
        if not matches_failure(candidate):
            return False
        app = ExplorationFixture(fixture)
        steps = candidate["flow"]["steps"]
        for index, step in enumerate(steps):
            if not isinstance(step, dict) or not isinstance(step.get("target"), dict):
                return False
            target = step["target"].get("testId")
            if not isinstance(target, str) or not target:
                return False
            state = app.observe()
            visible = any(node["testId"] == target and node["visible"] for node in state["nodes"])
            if index == len(steps) - 1:
                return (step.get("op") == "assert_visible" and state["screen"] == contract["screen"]
                        and not visible)
            if step.get("op") == "tap":
                try:
                    app.tap(target)
                except ValueError:
                    return False
            elif step.get("op") != "assert_visible" or not visible:
                return False
        return False

    stable = _stable_boolean(predicate, case)
    if stable is None:
        return {"schema": 1, "operation": "replay", "status": "inconclusive",
                "command_status": "inconclusive", "execution_kind": "deterministic_mock_replay",
                "live_execution": "not_performed", "evidence_scope": "disposable_mock",
                "live_backend": False, "network_calls": 0, "external_calls": 0,
                "reproductions": 0, "false_positive": None, "runs": 2,
                "failure": contract, "reason": "failure predicate was nondeterministic"}
    if stable is False:
        return {"schema": 1, "operation": "replay", "status": "inconclusive",
                "command_status": "inconclusive", "execution_kind": "deterministic_mock_replay",
                "live_execution": "not_performed", "evidence_scope": "disposable_mock",
                "live_backend": False, "network_calls": 0, "external_calls": 0,
                "reproductions": 0, "false_positive": True, "runs": 2,
                "failure": contract, "reason": "failure did not reproduce"}
    if max_runs < 4:
        minimized = dict(case, minimization={"runs": 2, "seed": case["seed"], "failure": contract})
    else:
        minimized = minimize_case(case, predicate=predicate, max_runs=max_runs - 2)
        minimized["minimization"]["runs"] += 2
    minimized["status"] = "failed"
    minimized["operation"] = "replay"
    minimized["command_status"] = "passed"
    minimized["execution_kind"] = "deterministic_mock_replay"
    minimized["live_execution"] = "not_performed"
    minimized["evidence_scope"] = "disposable_mock"
    minimized["live_backend"] = False
    minimized["network_calls"] = 0
    minimized["external_calls"] = 0
    minimized["reproductions"] = 2
    minimized["false_positive"] = False
    minimized["failure"] = dict(contract, observed=True)
    minimized["case_sha256"] = sha(encode(case))
    return minimized


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m scripts.workflows", description="safe local exploration workflows")
    sub = parser.add_subparsers(dest="verb", required=True)

    command = sub.add_parser("checkpoint", help="create a verified disposable checkpoint")
    command.add_argument("state", type=Path)
    command.add_argument("output_path", nargs="?", type=Path,
                         help="fresh checkpoint directory (or use --output)")
    command.add_argument("--output", dest="output_option", type=Path)

    command = sub.add_parser("fork", help="fork an independently writable checkpoint")
    command.add_argument("checkpoint", type=Path)
    command.add_argument("output_path", nargs="?", type=Path,
                         help="fresh branch directory (or use --output)")
    command.add_argument("--output", dest="output_option", type=Path)
    command.add_argument("--name", required=True)
    command.add_argument("--seed", "--seed-value", dest="seed", required=True, type=int)
    command.add_argument("--parent-sha256")
    command.add_argument("--parent-generation", type=int)
    command.add_argument("--expect-screen")
    command.add_argument("--expect-visible")

    command = sub.add_parser("explore", help="explore an offline fixture toward a goal")
    command.add_argument("fixture", type=Path)
    command.add_argument("--goal", required=True)
    command.add_argument("--budget", required=True, type=int)
    command.add_argument("--seed", type=int, default=0)
    command.add_argument("--output", type=Path)
    command.add_argument("--live", action="store_true", help="opt in to the owner-fenced Android explorer")
    command.add_argument("--ashnazg", type=Path, help="trusted Ashnazg host executable for --live")
    command.add_argument("--session-id", help="current owner-fenced session ID for --live")
    command.add_argument("--generation", type=int, help="current owner-fenced generation for --live")
    command.add_argument("--owner-id", help="current owner ID for --live")
    command.add_argument("--proof-file", type=Path, help="private lease proof for --live")

    command = sub.add_parser("replay", help="replay and minimize a deterministic fixture failure")
    command.add_argument("failure", type=Path)
    command.add_argument("--max-runs", type=int, default=64)
    command.add_argument("--output", type=Path)
    return parser


def _print_result(result: Mapping[str, Any], output: Path | None = None) -> None:
    encoded = (json.dumps(result, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
    if len(encoded) > MAX_JSON_BYTES:
        raise ValueError("workflow result exceeds its size limit")
    if output is not None:
        _validate_output_file(output)
        write_json_new(output, result)
    sys.stdout.write(encoded.decode())


def main(argv: list[str] | None = None) -> int:
    """Run one workflow verb and return a shell-friendly status code."""

    parser = _parser()
    try:
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    try:
        if args.verb == "checkpoint":
            output_path = args.output_option or args.output_path
            if output_path is None:
                raise ValueError("checkpoint requires an output directory")
            if args.output_option is not None and args.output_path is not None:
                raise ValueError("use either a positional output or --output, not both")
            result = checkpoint(args.state, output_path)
            output = None
        elif args.verb == "fork":
            output_path = args.output_option or args.output_path
            if output_path is None:
                raise ValueError("fork requires an output directory")
            if args.output_option is not None and args.output_path is not None:
                raise ValueError("use either a positional output or --output, not both")
            result = fork(args.checkpoint, output_path, name=args.name, seed=args.seed,
                          parent_sha256=args.parent_sha256, parent_generation=args.parent_generation,
                          expect_screen=args.expect_screen, expect_visible=args.expect_visible)
            output = None
        elif args.verb == "explore":
            output = args.output
            if output is not None:
                # Refuse an unsafe destination before constructing a live
                # adapter or making its first host request.
                _validate_output_file(output)
            if args.live:
                missing = [name for name, value in {
                    "--ashnazg": args.ashnazg, "--session-id": args.session_id,
                    "--generation": args.generation, "--owner-id": args.owner_id,
                    "--proof-file": args.proof_file,
                }.items() if value is None]
                if missing:
                    raise ValueError(f"--live requires {', '.join(missing)}")
                result = explore_live_plan(
                    args.fixture, goal=args.goal, budget=args.budget, ashnazg=args.ashnazg,
                    session_id=args.session_id, generation=args.generation,
                    owner_id=args.owner_id, proof_file=args.proof_file, seed=args.seed,
                )
            else:
                result = explore_fixture_file(args.fixture, goal=args.goal, budget=args.budget, seed=args.seed)
        elif args.verb == "replay":
            output = args.output
            if output is not None:
                _validate_output_file(output)
            result = replay_failure(args.failure, max_runs=args.max_runs)
        else:  # pragma: no cover - argparse choices make this unreachable.
            raise ValueError("unknown workflow verb")
        _print_result(result, output)
        return 1 if result.get("command_status", result.get("status")) == "inconclusive" else 0
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"explore: {exc}\n")
        return 2


if __name__ == "__main__":  # pragma: no cover - exercised through subprocess tests.
    raise SystemExit(main())
