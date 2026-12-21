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
        self.nodes[screen]["actions"].update(f"tap:{node['testId']}" for node in visible)
        return fingerprint

    def unexplored(self, screen: str) -> list[str]:
        node = self.nodes.get(screen)
        if node is None:
            return []
        return sorted(action for action in node["actions"] if (screen, action) not in self.visited)

    def transition(self, screen: str, action: str, destination: str, *, status: str = "observed",
                   frame_path: str | None = None) -> None:
        if status not in _EDGE_STATUSES:
            raise ValueError("edge status is invalid")
        if screen not in self.nodes or action not in self.nodes[screen]["actions"] or destination not in self.nodes:
            raise ValueError("unobserved transition")
        if frame_path is not None and (not isinstance(frame_path, str) or frame_path.startswith("/") or ".." in frame_path.split("/")):
            raise ValueError("frame path must be relative")
        self.visited.add((screen, action))
        target = self.nodes[destination]
        self.edges.append({"source": screen, "action": action, "destination": destination,
                           "source_fingerprint": self.nodes[screen]["fingerprint"],
                           "target_fingerprint": target["fingerprint"], "status": status,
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

