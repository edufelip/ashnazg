"""Observed-only semantic screen graph."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping


_EDGE_STATUSES = {"observed", "passed", "failed", "blocked", "inconclusive"}


class Graph:
    def __init__(self):
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: list[dict[str, Any]] = []
        self.visited: set[tuple[str, str]] = set()
        # Keep exploration state per observed screen fingerprint. The legacy
        # visited set remains the screen-level view used by older callers.
        self._actions_by_state: dict[tuple[str, str], set[str]] = {}
        self._visited_states: set[tuple[str, str, str]] = set()

    def observe(self, snapshot: Mapping[str, Any]) -> str:
        if not isinstance(snapshot, Mapping) or not isinstance(snapshot.get("screen"), str) \
                or not isinstance(snapshot.get("nodes"), list):
            raise ValueError("screen snapshot is missing or malformed")
        screen = snapshot["screen"]
        if not screen.strip() or len(screen) > 256:
            raise ValueError("screen name is invalid")
        visible = []
        for node in snapshot["nodes"]:
            if not isinstance(node, Mapping):
                continue
            if node.get("visible") is True and node.get("enabled") is True and node.get("clickable") is True:
                test_id = node.get("testId")
                if not isinstance(test_id, str) or not test_id.strip() or len(test_id) > 256:
                    raise ValueError("test ID is not semantic")
                visible.append(node)
        ids = [node["testId"] for node in visible]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate visible test IDs are ambiguous")
        fingerprint = hashlib.sha256(json.dumps(
            sorted((node["testId"], node.get("role"), node.get("enabled", True)) for node in visible),
            separators=(",", ":"), sort_keys=True).encode()).hexdigest()
        existing = self.nodes.get(screen)
        if existing is not None and existing["fingerprint"] != fingerprint:
            # A changed tree is an observed new state, not an invented route;
            # retain the first fingerprint and union only semantic actions.
            existing["fingerprints"].add(fingerprint)
        else:
            self.nodes.setdefault(screen, {"fingerprint": fingerprint, "fingerprints": {fingerprint}, "actions": set()})
        actions = {f"tap:{key}" for key in ids}
        self.nodes[screen]["actions"].update(actions)
        self._actions_by_state[screen, fingerprint] = actions
        return fingerprint

    def unexplored(self, screen: str, *, fingerprint: str | None = None) -> list[str]:
        node = self.nodes.get(screen)
        if node is None:
            return []
        if fingerprint is None:
            return sorted(action for action in node["actions"] if (screen, action) not in self.visited)
        if not isinstance(fingerprint, str) or (screen, fingerprint) not in self._actions_by_state:
            raise ValueError("fingerprint is not observed for screen")
        actions = self._actions_by_state[(screen, fingerprint)]
        return sorted(action for action in actions if (screen, fingerprint, action) not in self._visited_states)

    def transition(self, screen: str, action: str, destination: str, *, status: str = "observed",
                   frame_path: str | None = None, source_fingerprint: str | None = None,
                   target_fingerprint: str | None = None) -> None:
        if status not in _EDGE_STATUSES:
            raise ValueError("edge status is invalid")
        if screen not in self.nodes or destination not in self.nodes:
            raise ValueError("unobserved transition")
        if source_fingerprint is not None:
            source_state = (screen, source_fingerprint)
            if not isinstance(source_fingerprint, str) or source_state not in self._actions_by_state:
                raise ValueError("source fingerprint is not observed")
            if action not in self._actions_by_state[(screen, source_fingerprint)]:
                raise ValueError("action is not observed for source fingerprint")
        elif action not in self.nodes[screen]["actions"]:
            raise ValueError("unobserved transition")
        if target_fingerprint is not None:
            target_state = (destination, target_fingerprint)
            if not isinstance(target_fingerprint, str) or target_state not in self._actions_by_state:
                raise ValueError("target fingerprint is not observed")
        if frame_path is not None and (not isinstance(frame_path, str) or frame_path.startswith("/") or ".." in frame_path.split("/")):
            raise ValueError("frame path must be relative")
        effective_source = source_fingerprint or self.nodes[screen]["fingerprint"]
        if action not in self._actions_by_state[screen, effective_source]:
            # Legacy callers omit fingerprints. The first screen view can
            # predate this control, so use its first observed occurrence.
            effective_source = next(fp for (name, fp), actions in self._actions_by_state.items()
                                    if name == screen and action in actions)
        self.visited.add((screen, action))
        self._visited_states.add((screen, effective_source, action))
        target = self.nodes[destination]
        self.edges.append({"source": screen, "action": action, "destination": destination,
                           "source_fingerprint": effective_source,
                           "target_fingerprint": target_fingerprint or target["fingerprint"], "status": status,
                           "frame_path": frame_path})

    def to_dict(self) -> dict[str, Any]:
        nodes = []
        for screen in sorted(self.nodes):
            value = self.nodes[screen]
            nodes.append({"screen": screen, "fingerprint": value["fingerprint"],
                          "fingerprints": sorted(value["fingerprints"]),
                          "actions": sorted(value["actions"])})
        return {"schema": 1, "nodes": nodes,
                "edges": sorted(self.edges, key=lambda edge: (edge["source"], edge["action"], edge["destination"]))}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, indent=2) + "\n"
