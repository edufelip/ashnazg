"""Offline semantic fixtures. Only the adapter and static analysis see routes."""

from __future__ import annotations

from copy import deepcopy

from ..flow_spec import FlowSpec
from ..frontier import MAX_ACTIONS, MAX_SCREENS, identifier, run, validate_policy


_FLAGS = {"visible": True, "enabled": True, "clickable": True, "destructive": False}
_FIELDS = {"schema", "start", "screens", "allowed", "changed_screens", "allow_back"}


def _controls(nodes: list, screens: dict) -> dict:
    if not isinstance(nodes, list) or len(nodes) > MAX_ACTIONS:
        raise ValueError("expected a bounded list of fixture controls")
    result = {}
    for node in nodes:
        if (not isinstance(node, dict) or not {"testId", "to"} <= node.keys()
                or node.keys() - {"testId", "to"} - _FLAGS.keys()):
            raise ValueError("invalid fixture control")
        key = identifier(node["testId"])
        if key in result:
            raise ValueError("duplicate test ID on screen")
        if identifier(node["to"]) not in screens:
            raise ValueError("unknown target screen")
        if any(type(node.get(k, default)) is not bool for k, default in _FLAGS.items()):
            raise ValueError("control flags must be boolean")
        result[key] = {**_FLAGS, **node}
    return result


class ExplorationFixture:
    """In-memory app with independent navigation history and policy enforcement."""

    offline_only = True

    def __init__(self, payload: dict):
        if (not isinstance(payload, dict) or not _FIELDS <= payload.keys()
                or payload.keys() - _FIELDS - {"hints"}):
            raise ValueError("invalid top-level fixture fields")
        if type(payload["schema"]) is not int or payload["schema"] != 1:
            raise ValueError("expected fixture schema 1")
        screens = payload["screens"]
        if not isinstance(screens, dict) or not 1 <= len(screens) <= MAX_SCREENS:
            raise ValueError("expected a bounded, nonempty screen map")
        self._start = self._screen = identifier(payload["start"])
        if self._start not in screens:
            raise ValueError("start screen is not declared")
        self._screens = {identifier(name): _controls(nodes, screens) for name, nodes in screens.items()}
        self._history: list[str] = []
        policy = {key: payload[key] for key in ("allowed", "changed_screens", "allow_back", "hints")
                  if key in payload}
        checked = validate_policy({"budget": 0, **policy})
        if checked.allowed.keys() != screens.keys() or any(
                not actions <= self._screens[screen].keys() for screen, actions in checked.allowed.items()):
            raise ValueError("allowed must list declared actions for every screen")
        if not checked.changed_screens <= screens.keys() or any(
                dest not in screens for row in checked.hints.values() for dest in row.values()):
            raise ValueError("changed screens and hint targets must be declared")
        self._policy = deepcopy(policy)
        self._allowed = checked.allowed

    def observe(self) -> dict:
        return {"screen": self._screen, "nodes": [
            {"testId": key, "role": "button", **{k: node[k] for k in _FLAGS}}
            for key, node in self._screens[self._screen].items()
        ]}

    def _destination(self, screen: str, key: str) -> str:
        if key not in self._allowed[screen]:
            raise ValueError("fixture action is not allowed")
        node = self._screens[screen][key]
        if node["destructive"]:
            raise ValueError("destructive fixture action is forbidden")
        if not node["visible"] or not node["enabled"] or not node["clickable"]:
            raise ValueError("fixture control is not actionable")
        return node["to"]

    def tap(self, test_id: str) -> dict:
        destination = self._destination(self._screen, test_id)
        self._history.append(self._screen)
        self._screen = destination
        return self.observe()

    def back(self) -> dict:
        if not self._policy["allow_back"] or not self._history:
            raise ValueError("Back requires permission and history")
        self._screen = self._history.pop()
        return self.observe()

    def request(self, budget: int) -> dict:
        request = {"budget": budget, **deepcopy(self._policy)}
        validate_policy(request)
        return request

    def unreachable(self) -> list[str]:
        """Static reachability under the fixture policy, independent of the run."""
        reachable = {self._start}
        pending = [self._start]
        while pending:
            screen = pending.pop()
            for key in self._allowed[screen]:
                try:
                    target = self._destination(screen, key)
                except ValueError:
                    continue
                if target not in reachable:
                    reachable.add(target)
                    pending.append(target)
        return sorted(self._screens.keys() - reachable)


def _fixed_walk(payload: dict, budget: int, flow: FlowSpec) -> dict:
    if len(flow.steps) != budget:
        raise ValueError("fixed walk must contain exactly one tap per budgeted move")
    if any(step.op != "tap" or step.platforms or "testId" not in step.target for step in flow.steps):
        raise ValueError("fixed walk requires platform-neutral testId taps")
    guest = ExplorationFixture(payload)
    path = [guest.observe()["screen"]]
    edges = set()
    for step in flow.steps:
        key = step.target["testId"]
        dest = guest.tap(key)["screen"]
        edges.add((path[-1], key, dest))
        path.append(dest)
    return {"case_id": flow.case_id, "path": path, "moves": len(flow.steps),
            "distinct_transitions": len(edges)}


def explore_fixture(payload: dict, budget: int, fixed: FlowSpec | None = None) -> dict:
    fixture = ExplorationFixture(payload)
    request = fixture.request(budget)
    baseline = _fixed_walk(payload, budget, fixed) if fixed is not None else None
    report = run(request, fixture)
    unreachable = fixture.unreachable()
    report["fixture_analysis"] = {
        "unreachable": unreachable,
        "reachable_unvisited": sorted(payload["screens"].keys() - set(unreachable) - set(report["path"])),
    }
    # Each fixture screen has a single fingerprint. Back is navigation, never a tap edge.
    report["distinct_transitions"] = len(report["graph"]["edges"])
    if baseline is not None:
        report["fixed_walk"] = baseline
    return report
