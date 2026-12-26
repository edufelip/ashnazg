"""Bounded exploration of disposable fixtures, offline by default.

The caller owns the adapter. Only the explicit per-screen policy grants taps.
Destination hints influence ordering but are never recorded as observations.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import NamedTuple, Protocol

from .experience.contracts import identifier
from .experience.screen_graph import Graph

MAX_BUDGET = 256
MAX_SCREENS = 256
MAX_ACTIONS = 256


class Adapter(Protocol):
    offline_only: bool

    def observe(self) -> dict: ...
    def tap(self, test_id: str) -> object: ...
    def back(self) -> object: ...


@dataclass(frozen=True)
class Policy:
    budget: int
    allowed: dict[str, frozenset[str]]
    changed_screens: frozenset[str]
    allow_back: bool
    hints: dict[str, dict[str, str]]


def _ids(values, limit):
    if not isinstance(values, list) or len(values) > limit:
        raise ValueError("expected a bounded list of identifiers")
    result = frozenset(identifier(value) for value in values)
    if len(result) != len(values):
        raise ValueError("duplicate identifiers")
    return result


def validate_policy(request: dict) -> Policy:
    """Copy policy inputs before any adapter calls, including the first read."""
    if not isinstance(request, dict) or set(request) - {
        "budget", "allowed", "changed_screens", "allow_back", "hints"
    }:
        raise ValueError("invalid exploration request")
    budget = request.get("budget")
    if type(budget) is not int or not 0 <= budget <= MAX_BUDGET:
        raise ValueError(f"budget must be an integer from 0 to {MAX_BUDGET}")
    raw = request.get("allowed")
    if not isinstance(raw, dict) or len(raw) > MAX_SCREENS:
        raise ValueError("expected a per-screen tap policy")
    allowed = {identifier(k): _ids(v, MAX_ACTIONS) for k, v in raw.items()}
    changed = _ids(request.get("changed_screens", []), MAX_SCREENS)
    back = request.get("allow_back", False)
    if type(back) is not bool:
        raise ValueError("allow_back must be a boolean")
    raw_hints = request.get("hints", {})
    if not isinstance(raw_hints, dict) or not raw_hints.keys() <= allowed.keys():
        raise ValueError("unknown screen in destination hints")
    hints = {}
    for screen, targets in raw_hints.items():
        if not isinstance(targets, dict) or not targets.keys() <= allowed[screen]:
            raise ValueError("hints must refer to approved test IDs")
        hints[screen] = {key: identifier(dest) for key, dest in targets.items()}
    return Policy(budget, allowed, changed, back, hints)


class _State(NamedTuple):
    screen: str
    fingerprint: str


def _require_offline(adapter: Adapter) -> None:
    calls = getattr(adapter, "network_calls", 0)
    if (getattr(adapter, "offline_only", None) is not True
            or getattr(adapter, "live_backend", False) is not False
            or type(calls) is not int or calls != 0):
        raise ValueError("exploration requires an offline fixture")


def _require_live(adapter: Adapter) -> None:
    """Require the explicit live adapter marker before any device call."""
    if (getattr(adapter, "live_backend", None) is not True
            or getattr(adapter, "offline_only", None) is not False):
        raise ValueError("live exploration requires a live adapter")


def _observe(adapter: Adapter, policy: Policy, graph: Graph, *, live: bool = False) -> _State:
    """Fingerprint only the safe semantic controls. Never retain raw UI text."""
    check = _require_live if live else _require_offline
    check(adapter)
    snapshot = adapter.observe()
    check(adapter)
    screen = identifier(snapshot["screen"])
    nodes = snapshot["nodes"]
    if not isinstance(nodes, list) or len(nodes) > MAX_ACTIONS:
        raise ValueError("invalid screen nodes")
    seen = set()
    approved = []
    for node in nodes:
        if not isinstance(node, dict):
            raise ValueError("invalid node")
        flags = (node["visible"], node["enabled"], node["clickable"])
        destructive = node.get("destructive", False)
        if any(type(flag) is not bool for flag in (*flags, destructive)):
            raise ValueError("invalid semantic control flags")
        # tap(test_id) cannot distinguish a safe match from a second hidden
        # or disabled control with the same ID.
        target = identifier(node["testId"])
        if target in seen:
            raise ValueError("ambiguous semantic target")
        seen.add(target)
        if all(flags) and not destructive and target in policy.allowed.get(screen, ()):
            role = node.get("role")
            if role is not None:
                identifier(role)
            approved.append(node)
    return _State(screen, graph.observe({"screen": screen, "nodes": approved}))


class _Explorer:
    def __init__(self, policy: Policy, adapter: Adapter, *, live: bool = False,
                 goal: str | None = None, goal_kind: str | None = None):
        self.policy = policy
        self.adapter = adapter
        self.live = live
        self.goal = goal
        self.goal_kind = goal_kind
        self.graph = Graph()
        self.visits = Counter()
        self.states: set[_State] = set()
        self.path: list[str] = []
        self.stack: list[_State] = []
        self.steps: list[dict] = []
        self.destinations: dict[tuple[str, str], str] = {}

    def _arrive(self) -> _State:
        state = _observe(self.adapter, self.policy, self.graph, live=self.live)
        self.path.append(state.screen)
        self.visits[state.screen] += 1
        self.states.add(state)
        return state

    def _rank(self, state: _State, action: str):
        screen = state.screen
        destination = self.destinations.get((screen, action))
        if destination is None:
            destination = self.policy.hints.get(screen, {}).get(action.removeprefix("tap:"))
        changed = self.policy.changed_screens
        return (screen not in changed and destination not in changed,
                self.visits[destination], action, state)

    def _options(self, state: _State):
        return self.graph.unexplored(state.screen, fingerprint=state.fingerprint)

    def _goal_reached(self, state: _State) -> bool:
        """Return whether the just-observed semantic state satisfies the goal.

        A goal is checked immediately after every observation, before choosing
        another action.  Test-ID goals are matched only against the approved
        visible controls for this exact fingerprint; they are never inferred
        from a hidden route or from a previous screen.
        """

        if self.goal is None:
            return False
        if self.goal_kind in (None, "screen") and state.screen == self.goal:
            return True
        if self.goal_kind in (None, "testId"):
            actions = getattr(self.graph, "_actions_by_state", {}).get((state.screen, state.fingerprint), set())
            return f"tap:{self.goal}" in actions
        return False

    def _choose(self, current: _State, remaining: int) -> tuple[str | None, int]:
        """Return the next move and minimum cost to reach its pending tap."""
        local = min((self._rank(current, a) for a in self._options(current)), default=None)
        if self.policy.allow_back:
            # Compare reachable branches before taking a lower-priority tap.
            # Reserve one Back per hop plus the tap. Local work wins ties so
            # we don't abandon a branch just for another screen's test ID.
            for distance, parent in enumerate(reversed(self.stack), start=1):
                cost = distance + 1
                if local and cost > remaining:
                    break
                options = self._options(parent)
                if options and (not local or any(self._rank(parent, a)[:2] < local[:2] for a in options)):
                    return "back", cost
        return (local[2], 1) if local else (None, 0)

    def _report(self, reason: str, *, next_action=None, incomplete=False):
        ranked = sorted(self._rank(state, action)
                        for state in self.states for action in self._options(state))
        backend = None if incomplete else self.live
        if self.live and self.path:
            backend = True  # A later failure cannot erase a confirmed live read.
        reached = reason == "goal_reached"
        return {
            "schema": 1,
            "execution_kind": "live_android_exploration" if self.live else "offline_fixture_exploration",
            "live_backend": backend,
            "status": "inconclusive" if incomplete else "observed", "stop_reason": reason,
            "goal": self.goal,
            "goal_kind": self.goal_kind,
            "goal_reached": reached,
            "budget": self.policy.budget, "moves": len(self.steps), "path": self.path,
            "steps": self.steps, "graph": self.graph.to_dict(),
            "next_move": {"screen": self.path[-1], "action": next_action} if next_action else None,
            "frontier": [{"screen": state.screen, "fingerprint": state.fingerprint, "action": action}
                         for _, _, action, state in ranked],
        }

    def explore(self) -> dict:
        try:
            state = self._arrive()
        except Exception:
            return self._report("observation_failed", incomplete=True)
        if self._goal_reached(state):
            return self._report("goal_reached")
        while True:
            remaining = self.policy.budget - len(self.steps)
            action, cost = self._choose(state, remaining)
            if action is None:
                if not any(self._options(s) for s in self.states):
                    return self._report("frontier_exhausted")
                return self._report("no_route" if remaining else "budget_exhausted")
            if cost > remaining:
                return self._report("insufficient_budget" if remaining else "budget_exhausted",
                                    next_action=action)

            # A stale or ambiguous preflight must not create an observed edge.
            try:
                fresh = _observe(self.adapter, self.policy, Graph(), live=self.live)
            except Exception:
                return self._report("observation_failed", incomplete=True)
            if fresh != state:
                return self._report("stale_observation", incomplete=True)

            step = {"source": state.screen, "source_fingerprint": state.fingerprint,
                    "action": action, "status": "inconclusive"}
            self.steps.append(step)  # Charge the attempt even if its reply is lost.
            try:
                if action == "back":
                    self.adapter.back()
                else:
                    self.adapter.tap(action.removeprefix("tap:"))
            except Exception:
                return self._report("dispatch_uncertain", incomplete=True)
            try:
                dest = self._arrive()
            except Exception:
                return self._report("observation_failed", incomplete=True)

            step.update(destination=dest.screen, target_fingerprint=dest.fingerprint)
            if action == "back":
                if self.stack.pop() != dest:
                    return self._report("unexpected_back", incomplete=True)
            else:
                self.graph.transition(state.screen, action, dest.screen,
                                      source_fingerprint=state.fingerprint,
                                      target_fingerprint=dest.fingerprint)
                self.destinations[state.screen, action] = dest.screen
                self.stack.append(state)
            step["status"] = "observed"
            state = dest
            if self._goal_reached(state):
                return self._report("goal_reached")


def run(request: dict, adapter: Adapter, *, goal: str | None = None,
        goal_kind: str | None = None) -> dict:
    """Explore a caller-supplied trusted offline fixture without opening a session."""
    policy = validate_policy(request)
    _require_offline(adapter)
    return _Explorer(policy, adapter, goal=goal, goal_kind=goal_kind).explore()


def _run_android(policy: Policy, adapter: Adapter, *, goal: str | None = None,
                 goal_kind: str | None = None) -> dict:
    """Internal entry for the validated tap-only adapter. Never enable Back."""
    if policy.allow_back:
        raise ValueError("live exploration cannot use Back")
    _require_live(adapter)
    return _Explorer(policy, adapter, live=True, goal=goal, goal_kind=goal_kind).explore()
