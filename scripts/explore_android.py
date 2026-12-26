"""Explore a supervisor-owned Android fixture with a bounded number of taps.

Only the trusted Rust host handles the private proof and guest connection.
An attempt consumes its single-use observation even if the reply is lost.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Callable

from . import frontier
from .suite_io import MIB, decode, read


_PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")
_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_OBSERVATION = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


@dataclass(frozen=True)
class Plan:
    package: str
    markers: dict[str, str]
    taps: dict[str, dict[str, str]]
    policy: frontier.Policy


def _selector(value: str, package: str) -> str:
    # Bare IDs are exact test tags, never aliases for native resources.
    if (not isinstance(value, str) or len(value) > 384
            or not _ID.fullmatch(value.removeprefix(package + ":id/"))):
        raise ValueError("invalid test ID for this package")
    return value


def validate_plan(payload: dict, budget: int) -> Plan:
    """Copy the owner-supplied mapping before any host request."""
    if (not isinstance(payload, dict)
            or set(payload) - {"schema", "package", "screens", "changed_screens", "hints"}
            or type(payload.get("schema")) is not int or payload["schema"] != 1):
        raise ValueError("expected an Android exploration plan with schema 1")
    package = payload.get("package")
    if not isinstance(package, str) or len(package) > 255 or not _PACKAGE.fullmatch(package):
        raise ValueError("invalid Android package")
    screens = payload.get("screens")
    if not isinstance(screens, dict) or not 1 <= len(screens) <= frontier.MAX_SCREENS:
        raise ValueError("expected a bounded, nonempty screen map")

    markers = {}
    taps = {}
    for name, screen in screens.items():
        frontier.identifier(name)
        if not isinstance(screen, dict) or set(screen) != {"marker", "taps"}:
            raise ValueError("each screen needs a marker and a tap map")
        marker = _selector(screen["marker"], package)
        if marker in markers:
            raise ValueError("each screen needs a different marker")
        markers[marker] = name
        targets = screen["taps"]
        if not isinstance(targets, dict) or len(targets) > frontier.MAX_ACTIONS:
            raise ValueError("invalid tap map")
        taps[name] = {frontier.identifier(alias): _selector(target, package)
                      for alias, target in targets.items()}
        if len(set(taps[name].values())) != len(targets):
            raise ValueError("multiple tap aliases for one control")

    policy = frontier.validate_policy({
        "budget": budget, "allowed": {name: list(row) for name, row in taps.items()},
        "changed_screens": payload.get("changed_screens", []), "hints": payload.get("hints", {}),
    })
    if not policy.changed_screens <= screens.keys() or any(
            dest not in screens for row in policy.hints.values() for dest in row.values()):
        raise ValueError("unknown screen in changes or hints")
    return Plan(package, markers, taps, policy)


def validate_goal(plan: Plan, goal: str | None) -> tuple[str, str] | None:
    """Validate a goal before an adapter can issue its first observation."""

    if goal is None:
        return None
    if not isinstance(goal, str):
        raise ValueError("goal must be a screen name or approved test ID")
    try:
        goal = frontier.identifier(goal)
    except ValueError as exc:
        raise ValueError("goal must be a screen name or approved test ID") from exc
    if goal in plan.taps:
        return "screen", goal
    if any(goal in aliases for aliases in plan.taps.values()):
        return "testId", goal
    raise ValueError("goal is not a declared screen or approved test ID")


class AndroidAdapter:
    """Project visible controls into the plan's aliases. Never expose the raw tree."""

    offline_only = False
    live_backend = True

    def __init__(self, plan: Plan, step: Callable[..., dict]):
        self.plan = plan
        self._step = step
        self._seen: set[str] = set()
        self._pending: tuple[str, dict[str, str]] | None = None
        self._remaining = plan.policy.budget

    def observe(self) -> dict:
        self._pending = None
        result = self._step(self.plan.package)
        token = result.get("observation")
        if (not isinstance(token, str) or not _OBSERVATION.fullmatch(token)
                or token in self._seen or result.get("truncated") is not False):
            raise ValueError("missing, stale or incomplete observation")
        self._seen.add(token)
        nodes = result.get("nodes")
        if not isinstance(nodes, list) or len(nodes) > 10_000:
            raise ValueError("invalid observation nodes")

        visible = {}
        duplicates = set()
        for node in nodes:
            if (not isinstance(node, dict) or not isinstance(node.get("testId"), str) or not node["testId"]
                    or any(type(node.get(flag)) is not bool for flag in ("enabled", "clickable", "password"))):
                raise ValueError("invalid visible control")
            key = node["testId"]
            if key in visible:
                duplicates.add(key)
            visible[key] = node

        markers = self.plan.markers.keys() & visible.keys()
        if len(markers) != 1 or duplicates & markers:
            raise ValueError("missing or ambiguous screen")
        marker, = markers
        if visible[marker]["password"]:
            raise ValueError("password fields cannot identify a screen")
        screen = self.plan.markers[marker]
        targets = self.plan.taps[screen]
        if not duplicates.isdisjoint(targets.values()):
            raise ValueError("ambiguous tap target")
        approved = {}
        for alias, key in targets.items():
            node = visible.get(key)
            if node and node["enabled"] and node["clickable"] and not node["password"]:
                approved[alias] = key
        self._pending = token, approved
        return {"screen": screen, "nodes": [
            {"testId": alias, "visible": True, "enabled": True, "clickable": True}
            for alias in approved
        ]}

    def tap(self, test_id: str) -> None:
        pending, self._pending = self._pending, None
        if not self._remaining or not pending or test_id not in pending[1]:
            raise ValueError("tap requires a fresh approved control and remaining budget")
        self._remaining -= 1
        token, targets = pending
        result = self._step(self.plan.package, targets[test_id], token)
        if result.get("dispatch", {}).get("outcome") != "accepted" or result.get("settled") is not True:
            raise ValueError("tap was not confirmed")

    def back(self) -> None:
        raise ValueError("live exploration cannot use Back")


def explore(payload: dict, budget: int, step: Callable[..., dict], *, goal: str | None = None) -> dict:
    plan = validate_plan(payload, budget)
    goal_spec = validate_goal(plan, goal)
    report = frontier._run_android(
        plan.policy, AndroidAdapter(plan, step),
        goal=None if goal_spec is None else goal_spec[1],
        goal_kind=None if goal_spec is None else goal_spec[0],
    )
    report["unvisited_screens"] = sorted(plan.taps.keys() - set(report["path"]))
    report["distinct_transitions"] = len(report["graph"]["edges"])
    return report


def _host_step(args: argparse.Namespace):
    if not args.ashnazg.is_file() or not os.access(args.ashnazg, os.X_OK):
        raise ValueError("expected an executable Ashnazg host")
    if (not 1 <= args.generation < 2**64 or not re.fullmatch(r"[0-9a-f]{32}", args.session_id)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", args.owner_id)):
        raise ValueError("invalid lease identity")
    command = [str(args.ashnazg.absolute()), "explore-step",
               "--session-id", args.session_id, "--generation", str(args.generation),
               "--owner-id", args.owner_id, "--proof-file", str(args.proof_file.absolute())]

    def step(package: str, target: str | None = None, token: str | None = None) -> dict:
        argv = [*command, "--package", package]
        if target is not None:
            argv.extend(["--tap", target, "--observation", token])
        # The child authenticates the original generation on each call and
        # never renews or disposes the lease. No shell, RPC fallback or retry.
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=65, check=True)
        if len(result.stdout) > 8 * MIB:
            raise ValueError("oversized host response")
        return decode(result.stdout)

    return step


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--live", action="store_true", required=True,
                        help="allow observation and budgeted taps on the attached fixture")
    parser.add_argument("--budget", type=int, required=True, help="0–256 taps, 0 observes only")
    parser.add_argument("--ashnazg", type=Path, required=True, help="trusted host executable")
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--generation", type=int, required=True)
    parser.add_argument("--owner-id", required=True)
    parser.add_argument("--proof-file", type=Path, required=True)
    parser.add_argument("--goal", help="stop before another tap when this screen or approved ID is observed")
    args = parser.parse_args(argv)
    try:
        payload = decode(read(args.plan))
        plan = validate_plan(payload, args.budget)
        validate_goal(plan, args.goal)
        # Validate the complete semantic plan and goal before constructing the
        # subprocess adapter.  The adapter itself still revalidates at the
        # exploration boundary before its first observation.
        report = explore(payload, args.budget, _host_step(args), goal=args.goal)
    except OSError:
        parser.error("cannot read the plan or access the host executable")
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0 if report["status"] == "observed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
