"""Track observer lineage so copies of one source cannot corroborate each other."""

from __future__ import annotations

from typing import Any

from .contracts import identifier
from .replay import contains_credential_literal

_REQUEST_KEYS = {
    "schema",
    "assertion_id",
    "required_independent_roots",
    "required_families",
    "registry",
    "lineage_edges",
    "observations",
}
_REGISTRY_KEYS = {"family", "approved"}
_OBS_KEYS = {"id", "producer", "origin", "parents", "revision", "transport"}


def _safe_id(value: Any, name: str) -> str:
    safe = identifier(value)
    if contains_credential_literal(safe):
        raise ValueError(f"credential-like identifier in {name}")
    return safe


def _detect_cycles(graph: dict[str, list[str]]) -> None:
    """Iterative 3-color cycle detection over the directed parent graph."""

    state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
    for start in sorted(graph):
        if state.get(start, 0) != 0:
            continue
        stack: list[tuple[str, int]] = [(start, 0)]
        state[start] = 1
        while stack:
            node, idx = stack[-1]
            parents = graph.get(node, ())
            if idx < len(parents):
                stack[-1] = (node, idx + 1)
                parent = parents[idx]
                status = state.get(parent, 0)
                if status == 1:
                    raise ValueError("cycle in observer lineage graph")
                if status == 0:
                    state[parent] = 1
                    stack.append((parent, 0))
            else:
                state[node] = 2
                stack.pop()


def _ancestors_and_roots(start: str, graph: dict[str, list[str]]) -> tuple[frozenset[str], frozenset[str]]:
    """Iteratively collect all strict ancestors and sink roots reachable from *start*."""

    visited: set[str] = set()
    roots: set[str] = set()
    stack = [start]
    while stack:
        node = stack.pop()
        parents = graph.get(node, ())
        if not parents:
            roots.add(node)
            continue
        for parent in parents:
            if parent not in visited:
                visited.add(parent)
                stack.append(parent)
    return frozenset(visited), frozenset(roots)


def _max_disjoint_root_sets(root_sets: list[frozenset[str]]) -> int:
    """Return the exact maximum number of pairwise-disjoint witness root sets.

    Composite witnesses whose root set is a strict superset of another approved
    witness's root set are dominated and never reduce or inflate independence.
    """

    unique = sorted(set(root_sets), key=lambda s: (len(s), sorted(s)))
    minimal: list[frozenset[str]] = []
    for candidate in unique:
        if any(existing < candidate for existing in minimal):
            continue
        minimal.append(candidate)

    # Dominance pruning already removed every multi-root superset of any singleton,
    # so all singletons are pairwise disjoint from every other minimal root set.
    singleton_count = sum(1 for item in minimal if len(item) == 1)
    multi = [item for item in minimal if len(item) > 1]
    if len(multi) <= 1:
        return singleton_count + len(multi)

    # Iterative branch-and-bound over the remaining multi-root sets.
    best = 0
    stack: list[tuple[int, frozenset[str], int]] = [(0, frozenset(), 0)]
    while stack:
        index, used, count = stack.pop()
        if count + (len(multi) - index) <= best:
            continue
        if index == len(multi):
            if count > best:
                best = count
            continue
        stack.append((index + 1, used, count))
        current = multi[index]
        if used.isdisjoint(current):
            stack.append((index + 1, used | current, count + 1))

    return singleton_count + best


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Evaluate witness independence over a directed provenance lineage graph."""

    if not isinstance(request, dict) or request.keys() - _REQUEST_KEYS:
        raise ValueError("invalid observer lineage request")
    if type(request.get("schema")) is not int or request["schema"] != 1:
        raise ValueError("observer lineage request requires schema 1")

    assertion_id = _safe_id(request.get("assertion_id", "persistence"), "assertion_id")
    required_roots = request.get("required_independent_roots", 2)
    if type(required_roots) is not int or required_roots < 1:
        raise ValueError("required_independent_roots must be a positive integer")

    raw_req_families = request.get("required_families", [])
    if not isinstance(raw_req_families, list):
        raise ValueError("required_families must be a list")
    required_families: list[str] = []
    for item in raw_req_families:
        fam = _safe_id(item, "required_families")
        if fam not in required_families:
            required_families.append(fam)

    raw_registry = request.get("registry")
    if not isinstance(raw_registry, dict) or not raw_registry:
        raise ValueError("registry must be a non-empty object")
    registry: dict[str, dict[str, Any]] = {}
    for prod_id, entry in raw_registry.items():
        safe_prod = _safe_id(prod_id, "registry key")
        if not isinstance(entry, dict) or entry.keys() - _REGISTRY_KEYS or "family" not in entry:
            raise ValueError("registry entry requires family and optional approved flag")
        approved = entry.get("approved", True)
        if type(approved) is not bool:
            raise ValueError("registry approved flag must be boolean")
        registry[safe_prod] = {
            "family": _safe_id(entry["family"], "registry.family"),
            "approved": approved,
        }

    raw_edges = request.get("lineage_edges", {})
    if not isinstance(raw_edges, dict):
        raise ValueError("lineage_edges must be an object")
    lineage_edges: dict[str, list[str]] = {}
    for node, parents in raw_edges.items():
        safe_node = _safe_id(node, "lineage_edges key")
        if not isinstance(parents, list):
            raise ValueError("lineage_edges parents must be a list")
        lineage_edges[safe_node] = [_safe_id(p, "lineage_edges parent") for p in parents]

    raw_obs = request.get("observations")
    if not isinstance(raw_obs, list):
        raise ValueError("observations must be a list")

    observations: list[dict[str, Any]] = []
    seen_obs_ids: set[str] = set()
    implicit_roots: set[str] = set()
    for entry in raw_obs:
        if not isinstance(entry, dict) or not {"id", "producer", "origin"} <= entry.keys() or entry.keys() - _OBS_KEYS:
            raise ValueError("observation requires id, producer, and origin")
        obs_id = _safe_id(entry["id"], "observation.id")
        if obs_id in seen_obs_ids:
            raise ValueError("duplicate observation id")
        seen_obs_ids.add(obs_id)
        producer = _safe_id(entry["producer"], "observation.producer")
        origin = _safe_id(entry["origin"], "observation.origin")
        revision = entry.get("revision")
        if revision is not None and (type(revision) is not int or revision < 0):
            raise ValueError("observation revision must be a non-negative integer")
        if "transport" in entry and entry["transport"] is not None:
            # Transport metadata is validated for safety and intentionally ignored for independence.
            _safe_id(entry["transport"], "observation.transport")
        if "parents" in entry and entry["parents"] is not None:
            if not isinstance(entry["parents"], list):
                raise ValueError("observation parents must be a list")
            parents = [_safe_id(p, "observation.parents") for p in entry["parents"]]
            if not parents and origin != obs_id:
                # Empty parents cannot detach an observation from its declared origin.
                parents = [origin]
                implicit_roots.add(origin)
        else:
            parents = [] if origin == obs_id else [origin]
            implicit_roots.add(origin)
        observations.append(
            {
                "id": obs_id,
                "producer": producer,
                "origin": origin,
                "parents": parents,
                "revision": revision,
            }
        )

    known_nodes = set(lineage_edges) | seen_obs_ids | implicit_roots
    graph: dict[str, list[str]] = {node: [] for node in known_nodes}

    for node, parents in lineage_edges.items():
        for parent in parents:
            if parent not in known_nodes:
                raise ValueError(f"unknown parent in observer lineage graph: {parent}")
        graph[node] = list(parents)

    for obs in observations:
        if obs["id"] in lineage_edges:
            raise ValueError("observation id cannot collide with lineage_edges node")
        for parent in obs["parents"]:
            if parent not in known_nodes:
                raise ValueError(f"unknown parent in observer lineage graph: {parent}")
        graph[obs["id"]] = list(obs["parents"])

    _detect_cycles(graph)

    obs_ancestors: dict[str, frozenset[str]] = {}
    obs_roots: dict[str, frozenset[str]] = {}
    for obs in observations:
        ancestors, roots = _ancestors_and_roots(obs["id"], graph)
        origin = obs["origin"]
        if origin != obs["id"] and origin not in ancestors:
            raise ValueError(f"declared origin {origin} is not reachable from observation {obs['id']}")
        obs_ancestors[obs["id"]] = ancestors
        obs_roots[obs["id"]] = roots

    directly_unapproved: set[str] = set()
    for obs in observations:
        reg = registry.get(obs["producer"])
        if reg is None or reg["approved"] is not True:
            directly_unapproved.add(obs["id"])

    approved_obs: list[dict[str, Any]] = []
    unresolved_provenance: list[str] = []
    for obs in observations:
        obs_id = obs["id"]
        if obs_id in directly_unapproved or (obs_ancestors[obs_id] & directly_unapproved):
            unresolved_provenance.append(obs_id)
            continue
        approved_obs.append(
            {
                "id": obs_id,
                "family": registry[obs["producer"]]["family"],
                "roots": obs_roots[obs_id],
            }
        )

    grouped: dict[frozenset[str], dict[str, set[str]]] = {}
    for item in approved_obs:
        bucket = grouped.setdefault(item["roots"], {"witnesses": set(), "families": set()})
        bucket["witnesses"].add(item["id"])
        bucket["families"].add(item["family"])

    witness_groups = sorted(
        (
            {
                "roots": sorted(root_set),
                "witnesses": sorted(bucket["witnesses"]),
                "families": sorted(bucket["families"]),
            }
            for root_set, bucket in grouped.items()
        ),
        key=lambda g: (g["roots"], g["witnesses"]),
    )

    independent_roots = _max_disjoint_root_sets([item["roots"] for item in approved_obs])
    observed_families = {fam for group in witness_groups for fam in group["families"]}
    missing_origins = [fam for fam in required_families if fam not in observed_families]
    unresolved_sorted = sorted(unresolved_provenance)

    if unresolved_sorted and (independent_roots < required_roots or missing_origins):
        outcome = "inconclusive"
        reason: str | None = "unresolved_provenance"
    elif missing_origins:
        outcome = "failed"
        reason = "missing_required_origin"
    elif independent_roots < required_roots:
        outcome = "failed"
        reason = "insufficient_independent_roots"
    else:
        outcome = "passed"
        reason = None

    return {
        "schema": 1,
        "assertion_id": assertion_id,
        "required_independent_roots": required_roots,
        "independent_roots": independent_roots,
        "witness_groups": witness_groups,
        "unresolved_provenance": unresolved_sorted,
        "missing_origins": missing_origins,
        "outcome": outcome,
        "reason": reason,
        "live_execution": "not_performed",
    }
