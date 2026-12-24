"""Deterministic versioned synthetic fixture people and relationships (O01).

Builds opaque, namespace- and seed-scoped actor/resource/relationship graphs,
derives the expected visibility matrix from the graph itself (independent of
any role vocabulary), compares restored platform snapshots strictly by logical
ID (ignoring device-specific labels), and checks storage-root isolation across
workspaces/platforms.

``evaluate(request)`` performs zero filesystem, network, or subprocess I/O and
never mutates its input.  Bounded, symlink-safe file helpers live separately
in ``load_request``, ``write_report_atomic``, ``export_fixture_bundle``, and
``hydrate_platform_store``.
"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import stat
import tempfile
from pathlib import Path
from typing import Any, Mapping

from scripts.experience.contracts import SCHEMA_VERSION, identifier
from scripts.experience.replay import contains_credential_literal

MAX_FILE_BYTES = 1024 * 1024  # 1 MiB

_TOKEN_PREFIX_RE = re.compile(
    r"(?:^|[\s=:,'\"])(?:ghp_[A-Za-z0-9]{16,}|gho_[A-Za-z0-9]{16,}|"
    r"github_pat_[A-Za-z0-9_]{16,}|sk-[A-Za-z0-9_-]{16,}|"
    r"xox[baprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{20,}|AKIA[0-9A-Z]{16})"
)
_SECRET_KEY_SUBSTRINGS = (
    "api_key",
    "apikey",
    "api-key",
    "password",
    "passwd",
    "secret",
    "token",
    "authorization",
    "cookie",
)

_REQUEST_KEYS = frozenset({
    "schema",
    "seed",
    "namespace",
    "workspace_id",
    "actors",
    "roles",
    "resources",
    "owner",
    "owners",
    "grants",
    "pending_invites",
    "platform_snapshots",
    "workspace_roots",
})
_RESOURCE_KEYS = frozenset({"id", "visibility", "revision"})
_RESOURCE_VISIBILITIES = frozenset({"shared", "private"})
_GRANT_KEYS = frozenset({"actor", "resource", "relation"})
_INVITE_KEYS = frozenset({"actor", "resource", "invited_by", "status"})
_SNAPSHOT_KEYS = frozenset({"visible", "device_label", "device_id", "os_version", "label"})


def _check_keys(obj: Any, allowed: frozenset[str], label: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError(f"{label} must be an object")
    unknown = set(obj) - allowed
    if unknown:
        raise ValueError(f"unknown {label} keys: {','.join(sorted(unknown))}")
    return obj


def _has_extra_secret_key(value: Any) -> bool:
    if isinstance(value, Mapping):
        for key, item in value.items():
            lowered = str(key).lower()
            if any(sub in lowered for sub in _SECRET_KEY_SUBSTRINGS):
                return True
            if _has_extra_secret_key(item):
                return True
        return False
    if isinstance(value, (list, tuple)):
        return any(_has_extra_secret_key(item) for item in value)
    return False


def _has_token_prefix(value: Any) -> bool:
    if isinstance(value, str):
        return _TOKEN_PREFIX_RE.search(value) is not None
    if isinstance(value, Mapping):
        return any(_has_token_prefix(key) or _has_token_prefix(item) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return any(_has_token_prefix(item) for item in value)
    return False


def _reject_secrets(value: Any, label: str = "request") -> None:
    if _has_extra_secret_key(value) or contains_credential_literal(value) or _has_token_prefix(value):
        raise ValueError(f"{label} must not contain secrets or credential literals")


def _require_id(value: Any, field: str) -> str:
    try:
        return identifier(value)
    except ValueError as exc:
        raise ValueError(f"{field} must be a bounded semantic identifier") from exc


def _require_non_empty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _require_int(value: Any, field: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{field} must be an integer >= {minimum}")
    return value


def _canonical_sha256(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def _opaque_id(namespace: str, seed: int, kind: str, logical_id: str) -> str:
    prefix = {"actor": "actor", "resource": "res", "relationship": "rel", "invite": "inv"}[kind]
    raw = f"{namespace}\x00{seed}\x00{kind}\x00{logical_id}".encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    return f"{prefix}-{digest[:12]}"


def _normalize_root_string(raw: str, field: str) -> str:
    _require_non_empty_str(raw, field)
    if "\x00" in raw:
        raise ValueError(f"{field} must not contain NUL bytes")
    posix_like = raw.replace("\\", "/")
    normalized = posixpath.normpath(posix_like)
    if normalized.startswith("//"):
        normalized = "/" + normalized.lstrip("/")
    if normalized != "/" and normalized.endswith("/"):
        normalized = normalized.rstrip("/")
    return normalized


def _parse_actors(raw: Any) -> list[str]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("actors must be a non-empty list")
    seen: set[str] = set()
    actors: list[str] = []
    for index, item in enumerate(raw):
        actor = _require_id(item, f"actors[{index}]")
        if actor in seen:
            raise ValueError(f"duplicate actor id: {actor}")
        seen.add(actor)
        actors.append(actor)
    return actors


def _parse_roles(raw: Any) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("roles must be an object mapping actor id to role label")
    roles: dict[str, str] = {}
    for raw_actor, raw_role in raw.items():
        actor = _require_id(raw_actor, f"roles.{raw_actor}")
        role = _require_non_empty_str(raw_role, f"roles.{actor}")
        roles[actor] = role
    return roles


def _parse_resources(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("resources must be a non-empty list")
    seen: set[str] = set()
    resources: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if isinstance(item, str):
            res_id = _require_id(item, f"resources[{index}]")
            visibility = "shared"
            revision = 1
        elif isinstance(item, dict):
            obj = _check_keys(item, _RESOURCE_KEYS, f"resources[{index}]")
            if "id" not in obj:
                raise ValueError(f"resources[{index}] requires id")
            res_id = _require_id(obj["id"], f"resources[{index}].id")
            visibility = obj.get("visibility", "shared")
            if not isinstance(visibility, str) or visibility not in _RESOURCE_VISIBILITIES:
                raise ValueError(f"resources[{index}].visibility must be 'shared' or 'private'")
            revision = _require_int(obj.get("revision", 1), f"resources[{index}].revision", minimum=1)
        else:
            raise ValueError(f"resources[{index}] must be a string or object")
        if res_id in seen:
            raise ValueError(f"duplicate resource id: {res_id}")
        seen.add(res_id)
        resources.append({"logical_id": res_id, "visibility": visibility, "revision": revision})
    return resources


def _parse_pair(raw: Any, field: str) -> tuple[str, str]:
    if not isinstance(raw, list) or len(raw) != 2:
        raise ValueError(f"{field} must be a [actor, resource] pair")
    return _require_id(raw[0], f"{field}[0]"), _require_id(raw[1], f"{field}[1]")


def _parse_owners(request: dict[str, Any]) -> list[tuple[str, str]]:
    has_single = "owner" in request
    has_many = "owners" in request
    if has_single and has_many:
        raise ValueError("owner and owners are mutually exclusive")
    if has_single:
        return [_parse_pair(request["owner"], "owner")]
    if has_many:
        raw_owners = request["owners"]
        if not isinstance(raw_owners, list):
            raise ValueError("owners must be a list of [actor, resource] pairs")
        return [_parse_pair(item, f"owners[{index}]") for index, item in enumerate(raw_owners)]
    return []


def _parse_grants(raw: Any) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("grants must be a list")
    grants: list[dict[str, str]] = []
    for index, item in enumerate(raw):
        if isinstance(item, list):
            actor, resource = _parse_pair(item, f"grants[{index}]")
            grants.append({"actor": actor, "resource": resource, "relation": "read"})
        elif isinstance(item, dict):
            obj = _check_keys(item, _GRANT_KEYS, f"grants[{index}]")
            if "actor" not in obj or "resource" not in obj:
                raise ValueError(f"grants[{index}] requires actor and resource")
            actor = _require_id(obj["actor"], f"grants[{index}].actor")
            resource = _require_id(obj["resource"], f"grants[{index}].resource")
            relation = _require_non_empty_str(obj.get("relation", "read"), f"grants[{index}].relation")
            grants.append({"actor": actor, "resource": resource, "relation": relation})
        else:
            raise ValueError(f"grants[{index}] must be a [actor, resource] pair or object")
    return grants


def _parse_pending_invites(raw: Any) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("pending_invites must be a list")
    invites: list[dict[str, str]] = []
    for index, item in enumerate(raw):
        obj = _check_keys(item, _INVITE_KEYS, f"pending_invites[{index}]")
        for required in ("actor", "resource", "invited_by"):
            if required not in obj:
                raise ValueError(f"pending_invites[{index}] requires {required}")
        status = obj.get("status", "pending")
        if status != "pending":
            raise ValueError(f"pending_invites[{index}].status must be 'pending'")
        invites.append({
            "actor": _require_id(obj["actor"], f"pending_invites[{index}].actor"),
            "resource": _require_id(obj["resource"], f"pending_invites[{index}].resource"),
            "invited_by": _require_id(obj["invited_by"], f"pending_invites[{index}].invited_by"),
            "status": "pending",
        })
    return invites


def _parse_platform_snapshots(raw: Any) -> dict[str, dict[str, list[str]]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("platform_snapshots must be an object")
    snapshots: dict[str, dict[str, list[str]]] = {}
    for raw_platform, raw_snap in raw.items():
        platform = _require_id(raw_platform, f"platform_snapshots.{raw_platform}")
        snap = _check_keys(raw_snap, _SNAPSHOT_KEYS, f"platform_snapshots.{platform}")
        if "visible" not in snap or not isinstance(snap["visible"], dict):
            raise ValueError(f"platform_snapshots.{platform}.visible must be an object")
        for meta_key in ("device_label", "device_id", "os_version", "label"):
            if meta_key in snap and not isinstance(snap[meta_key], str):
                raise ValueError(f"platform_snapshots.{platform}.{meta_key} must be a string")
        normalized_visible: dict[str, list[str]] = {}
        for raw_actor, raw_resources in snap["visible"].items():
            actor = _require_id(raw_actor, f"platform_snapshots.{platform}.visible.{raw_actor}")
            if not isinstance(raw_resources, list):
                raise ValueError(f"platform_snapshots.{platform}.visible.{actor} must be a list")
            items: list[str] = []
            seen_items: set[str] = set()
            for idx, res in enumerate(raw_resources):
                res_id = _require_id(res, f"platform_snapshots.{platform}.visible.{actor}[{idx}]")
                if res_id in seen_items:
                    raise ValueError(
                        f"duplicate resource ID in platform snapshot {platform}.visible.{actor}: {res_id}"
                    )
                seen_items.add(res_id)
                items.append(res_id)
            normalized_visible[actor] = sorted(items)
        snapshots[platform] = normalized_visible
    return snapshots


def _parse_workspace_roots(raw: Any) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("workspace_roots must be an object mapping scope key to storage root path")
    roots: dict[str, str] = {}
    for key, path_str in raw.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("workspace_roots keys must be non-empty strings")
        if not isinstance(path_str, str):
            raise ValueError(f"workspace_roots.{key} must be a string path")
        roots[key] = _normalize_root_string(path_str, f"workspace_roots.{key}")
    return roots


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Build and verify a deterministic synthetic people/relationship fixture in memory.

    Raises ``ValueError`` on malformed input, unknown keys, type mismatches, or
    embedded credential literals.  Referential integrity failures, unauthorized
    visibility, platform mismatches, and reused storage roots are reported as
    structured ``violations`` with ``outcome == "failed"``.  Never mutates
    *request* and performs zero filesystem, network, or subprocess I/O.
    """
    _check_keys(request, _REQUEST_KEYS, "request")
    _reject_secrets(request, "request")

    if "schema" not in request or type(request["schema"]) is not int or request["schema"] != SCHEMA_VERSION:
        raise ValueError("schema must be integer 1")
    if "seed" not in request:
        raise ValueError("seed is required")
    seed = _require_int(request["seed"], "seed", minimum=0)
    if "namespace" not in request:
        raise ValueError("namespace is required")
    namespace = _require_id(request["namespace"], "namespace")
    workspace_id = _require_id(request.get("workspace_id", "default"), "workspace_id")

    if "actors" not in request:
        raise ValueError("actors is required")
    actor_ids = _parse_actors(request["actors"])
    actor_set = set(actor_ids)

    roles = _parse_roles(request.get("roles"))
    if "resources" not in request:
        raise ValueError("resources is required")
    raw_resources = _parse_resources(request["resources"])
    resource_set = {row["logical_id"] for row in raw_resources}

    owners = _parse_owners(request)
    grants = _parse_grants(request.get("grants"))
    pending_invites_raw = _parse_pending_invites(request.get("pending_invites"))
    platform_snapshots = _parse_platform_snapshots(request.get("platform_snapshots"))
    workspace_roots = _parse_workspace_roots(request.get("workspace_roots"))

    violations: list[dict[str, Any]] = []

    # Referential integrity checks.
    for role_actor in sorted(roles):
        if role_actor not in actor_set:
            violations.append({
                "code": "missing_referenced_actor",
                "source": "roles",
                "actor": role_actor,
                "detail": f"role references unknown actor {role_actor}",
            })

    valid_owners: list[tuple[str, str]] = []
    for owner_actor, res_id in owners:
        ok = True
        if owner_actor not in actor_set:
            ok = False
            violations.append({
                "code": "missing_referenced_actor",
                "source": "owners",
                "actor": owner_actor,
                "detail": f"owner references unknown actor {owner_actor}",
            })
        if res_id not in resource_set:
            ok = False
            violations.append({
                "code": "missing_referenced_resource",
                "source": "owners",
                "resource": res_id,
                "detail": f"owner references unknown resource {res_id}",
            })
        if ok:
            valid_owners.append((owner_actor, res_id))

    valid_grants: list[dict[str, str]] = []
    for grant in grants:
        ok = True
        if grant["actor"] not in actor_set:
            ok = False
            violations.append({
                "code": "missing_referenced_actor",
                "source": "grants",
                "actor": grant["actor"],
                "detail": f"grant references unknown actor {grant['actor']}",
            })
        if grant["resource"] not in resource_set:
            ok = False
            violations.append({
                "code": "missing_referenced_resource",
                "source": "grants",
                "resource": grant["resource"],
                "detail": f"grant references unknown resource {grant['resource']}",
            })
        if ok:
            valid_grants.append(grant)

    valid_invites: list[dict[str, str]] = []
    for invite in pending_invites_raw:
        ok = True
        if invite["actor"] not in actor_set:
            ok = False
            violations.append({
                "code": "missing_referenced_actor",
                "source": "pending_invites",
                "actor": invite["actor"],
                "detail": f"pending invite references unknown actor {invite['actor']}",
            })
        if invite["invited_by"] not in actor_set:
            ok = False
            violations.append({
                "code": "missing_referenced_actor",
                "source": "pending_invites.invited_by",
                "actor": invite["invited_by"],
                "detail": f"pending invite inviter references unknown actor {invite['invited_by']}",
            })
        if invite["resource"] not in resource_set:
            ok = False
            violations.append({
                "code": "missing_referenced_resource",
                "source": "pending_invites",
                "resource": invite["resource"],
                "detail": f"pending invite references unknown resource {invite['resource']}",
            })
        if ok:
            valid_invites.append(invite)

    # Deterministic opaque IDs and records.
    actors_out = [
        {
            "logical_id": actor_id,
            "opaque_id": _opaque_id(namespace, seed, "actor", actor_id),
            "role": roles.get(actor_id),
        }
        for actor_id in sorted(actor_ids)
    ]
    resources_out = [
        {
            "logical_id": row["logical_id"],
            "opaque_id": _opaque_id(namespace, seed, "resource", row["logical_id"]),
            "visibility": row["visibility"],
            "revision": row["revision"],
        }
        for row in sorted(raw_resources, key=lambda item: item["logical_id"])
    ]

    actor_opaque = {row["logical_id"]: row["opaque_id"] for row in actors_out}
    resource_opaque = {row["logical_id"]: row["opaque_id"] for row in resources_out}

    relationships_out: list[dict[str, Any]] = []
    seen_rel_keys: set[tuple[str, str, str]] = set()
    visible_sets: dict[str, set[str]] = {actor_id: set() for actor_id in sorted(actor_ids)}

    for owner_actor, res_id in sorted(valid_owners):
        rel_key = (owner_actor, res_id, "owner")
        if rel_key in seen_rel_keys:
            continue
        seen_rel_keys.add(rel_key)
        visible_sets[owner_actor].add(res_id)
        relationships_out.append({
            "opaque_id": _opaque_id(namespace, seed, "relationship", f"owner:{owner_actor}:{res_id}"),
            "actor": owner_actor,
            "actor_opaque_id": actor_opaque[owner_actor],
            "resource": res_id,
            "resource_opaque_id": resource_opaque[res_id],
            "relation": "owner",
            "grants_visibility": True,
        })

    for grant in sorted(valid_grants, key=lambda g: (g["actor"], g["resource"], g["relation"])):
        rel_key = (grant["actor"], grant["resource"], grant["relation"])
        if rel_key in seen_rel_keys:
            continue
        seen_rel_keys.add(rel_key)
        visible_sets[grant["actor"]].add(grant["resource"])
        relationships_out.append({
            "opaque_id": _opaque_id(
                namespace, seed, "relationship", f"{grant['relation']}:{grant['actor']}:{grant['resource']}"
            ),
            "actor": grant["actor"],
            "actor_opaque_id": actor_opaque[grant["actor"]],
            "resource": grant["resource"],
            "resource_opaque_id": resource_opaque[grant["resource"]],
            "relation": grant["relation"],
            "grants_visibility": True,
        })

    pending_invites_out = [
        {
            "opaque_id": _opaque_id(
                namespace, seed, "invite", f"{inv['invited_by']}:{inv['actor']}:{inv['resource']}"
            ),
            "actor": inv["actor"],
            "actor_opaque_id": actor_opaque[inv["actor"]],
            "resource": inv["resource"],
            "resource_opaque_id": resource_opaque[inv["resource"]],
            "invited_by": inv["invited_by"],
            "invited_by_opaque_id": actor_opaque[inv["invited_by"]],
            "status": "pending",
            "grants_visibility": False,
        }
        for inv in sorted(valid_invites, key=lambda i: (i["actor"], i["resource"], i["invited_by"]))
    ]

    visible = {actor_id: sorted(visible_sets[actor_id]) for actor_id in sorted(actor_ids)}
    expected_matrix = {
        "actors": sorted(actor_ids),
        "resources": sorted(resource_set),
        "visible": visible,
        "relationships": [
            {
                "actor": rel["actor"],
                "resource": rel["resource"],
                "relation": rel["relation"],
                "grants_visibility": rel["grants_visibility"],
            }
            for rel in relationships_out
        ],
        "pending_invites": [
            {
                "actor": inv["actor"],
                "resource": inv["resource"],
                "invited_by": inv["invited_by"],
                "status": inv["status"],
                "grants_visibility": False,
            }
            for inv in pending_invites_out
        ],
    }

    # Platform snapshot comparison strictly by logical ID (device labels stripped).
    platforms_compared = sorted(platform_snapshots)
    platforms_agree = True
    normalized_by_platform: dict[str, dict[str, list[str]]] = {}
    for platform in platforms_compared:
        snap_visible = platform_snapshots[platform]
        normalized_by_platform[platform] = snap_visible
        all_actors = sorted(set(visible) | set(snap_visible))
        for actor_id in all_actors:
            expected_res = set(visible.get(actor_id, []))
            actual_res = set(snap_visible.get(actor_id, []))
            if actor_id not in visible:
                violations.append({
                    "code": "missing_referenced_actor",
                    "source": f"platform_snapshots.{platform}.visible",
                    "platform": platform,
                    "actor": actor_id,
                    "detail": f"platform {platform} snapshot references unknown actor {actor_id}",
                })
            for unknown_res in sorted(actual_res - resource_set):
                violations.append({
                    "code": "missing_referenced_resource",
                    "source": f"platform_snapshots.{platform}.visible",
                    "platform": platform,
                    "actor": actor_id,
                    "resource": unknown_res,
                    "detail": f"platform {platform} snapshot references unknown resource {unknown_res}",
                })
            for extra in sorted(actual_res - expected_res):
                violations.append({
                    "code": "unauthorized_visibility",
                    "platform": platform,
                    "actor": actor_id,
                    "resource": extra,
                    "detail": f"platform {platform} exposed {extra} to unauthorized actor {actor_id}",
                })
            for missing in sorted(expected_res - actual_res):
                violations.append({
                    "code": "missing_expected_visibility",
                    "platform": platform,
                    "actor": actor_id,
                    "resource": missing,
                    "detail": f"platform {platform} omitted expected resource {missing} for actor {actor_id}",
                })

    if len(platforms_compared) > 1:
        baseline_name = platforms_compared[0]
        baseline_map = {
            actor_id: sorted(set(normalized_by_platform[baseline_name].get(actor_id, [])))
            for actor_id in sorted(set().union(*(m.keys() for m in normalized_by_platform.values())))
        }
        for other_name in platforms_compared[1:]:
            other_map = {
                actor_id: sorted(set(normalized_by_platform[other_name].get(actor_id, [])))
                for actor_id in sorted(set().union(*(m.keys() for m in normalized_by_platform.values())))
            }
            if other_map != baseline_map:
                platforms_agree = False
                violations.append({
                    "code": "platform_snapshot_mismatch",
                    "platform": other_name,
                    "baseline_platform": baseline_name,
                    "detail": f"platform {other_name} visible relationships differ from {baseline_name}",
                })

    # Storage root isolation check.
    root_owners: dict[str, list[str]] = {}
    for scope_key, norm_root in sorted(workspace_roots.items()):
        root_owners.setdefault(norm_root, []).append(scope_key)
    reused_roots: list[dict[str, Any]] = []
    for norm_root, scopes in sorted(root_owners.items()):
        if len(scopes) > 1:
            reused_roots.append({"root": norm_root, "scopes": scopes})
            violations.append({
                "code": "storage_root_reused",
                "root": norm_root,
                "scopes": scopes,
                "detail": f"storage root {norm_root} is reused across {', '.join(scopes)}",
            })

    fixture_payload = {
        "schema": SCHEMA_VERSION,
        "seed": seed,
        "namespace": namespace,
        "workspace_id": workspace_id,
        "actors": actors_out,
        "resources": resources_out,
        "relationships": relationships_out,
        "pending_invites": pending_invites_out,
    }
    fixture_sha256 = _canonical_sha256(fixture_payload)
    matrix_sha256 = _canonical_sha256(expected_matrix)

    return {
        "schema": SCHEMA_VERSION,
        "seed": seed,
        "namespace": namespace,
        "workspace_id": workspace_id,
        "outcome": "failed" if violations else "passed",
        "violations": violations,
        "actors": actors_out,
        "resources": resources_out,
        "relationships": relationships_out,
        "pending_invites": pending_invites_out,
        "visible": visible,
        "expected_matrix": expected_matrix,
        "platform_comparison": {
            "platforms": platforms_compared,
            "platforms_agree": platforms_agree,
            "ignored_device_labels": True,
            "normalized_visible": normalized_by_platform,
        },
        "storage_isolation": {
            "roots": dict(sorted(workspace_roots.items())),
            "isolated": not reused_roots,
            "reused_roots": reused_roots,
        },
        "fixture_sha256": fixture_sha256,
        "matrix_sha256": matrix_sha256,
        "synthetic_only": True,
        "live_execution": "not_performed",
    }


def _reject_symlink_ancestors(path: Path) -> None:
    current = Path(os.path.abspath(str(path)))
    while current != current.parent:
        if current.is_symlink():
            raise ValueError(f"path component must not be a symlink: {current}")
        current = current.parent


def _write_json_private_atomic(path: str | Path, payload: Any) -> Path:
    target = Path(path)
    _reject_symlink_ancestors(target)
    if target.is_dir():
        raise ValueError(f"output path must not be a directory: {target}")
    if target.exists() and not target.is_file():
        raise ValueError(f"output path must be a regular file: {target}")
    encoded = (
        json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")
    if len(encoded) > MAX_FILE_BYTES:
        raise ValueError("JSON output exceeds 1 MiB limit")
    target.parent.mkdir(parents=True, exist_ok=True)
    _reject_symlink_ancestors(target.parent)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{target.name}.", suffix=".tmp", dir=target.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
        temporary = None
        return target
    finally:
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass


def load_request(path: str | Path) -> dict[str, Any]:
    """Load a bounded JSON request without following symlinks."""
    target = Path(path)
    _reject_symlink_ancestors(target.parent)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags)
    except OSError as exc:
        raise ValueError(f"cannot open request file safely: {target}") from exc
    try:
        mode = os.fstat(fd).st_mode
        if not stat.S_ISREG(mode):
            raise ValueError("request path must be a regular file")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            raw = stream.read(MAX_FILE_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("request file exceeds 1 MiB limit")

    def reject_constant(constant: str) -> None:
        raise ValueError(f"non-finite JSON value: {constant}")

    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        data = json.loads(
            raw.decode("utf-8"),
            parse_constant=reject_constant,
            object_pairs_hook=reject_duplicates,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"malformed JSON request: {target}") from exc
    if not isinstance(data, dict):
        raise ValueError("request JSON must be an object")
    return data


def write_report_atomic(path: str | Path, report: dict[str, Any]) -> Path:
    """Atomically write an evaluated fixture report with mode 0o600."""
    return _write_json_private_atomic(path, report)


def export_fixture_bundle(report: dict[str, Any], output_dir: str | Path) -> dict[str, Path]:
    """Export immutable ``fixture.json`` and separate ``expected_matrix.json``."""
    out = Path(output_dir)
    _reject_symlink_ancestors(out)
    if out.exists() and not out.is_dir():
        raise ValueError(f"output_dir must be a directory: {out}")
    out.mkdir(parents=True, exist_ok=True)
    _reject_symlink_ancestors(out)

    fixture_doc = {
        "schema": report["schema"],
        "seed": report["seed"],
        "namespace": report["namespace"],
        "workspace_id": report["workspace_id"],
        "actors": report["actors"],
        "resources": report["resources"],
        "relationships": report["relationships"],
        "pending_invites": report["pending_invites"],
        "fixture_sha256": report["fixture_sha256"],
        "synthetic_only": True,
    }
    matrix_doc = {
        "schema": report["schema"],
        "seed": report["seed"],
        "namespace": report["namespace"],
        "workspace_id": report["workspace_id"],
        "visible": report["visible"],
        "expected_matrix": report["expected_matrix"],
        "matrix_sha256": report["matrix_sha256"],
        "fixture_sha256": report["fixture_sha256"],
        "synthetic_only": True,
    }
    fixture_path = _write_json_private_atomic(out / "fixture.json", fixture_doc)
    matrix_path = _write_json_private_atomic(out / "expected_matrix.json", matrix_doc)
    return {"fixture": fixture_path, "expected_matrix": matrix_path}


def hydrate_platform_store(
    report: dict[str, Any],
    *,
    platform: str,
    workspace_root: str | Path,
    reset: bool = False,
) -> dict[str, Any]:
    """Hydrate mock-service state into an isolated platform/namespace/workspace root."""
    safe_platform = _require_id(platform, "platform")
    safe_workspace = _require_id(report["workspace_id"], "workspace_id")
    safe_namespace = _require_id(report["namespace"], "namespace")
    if type(reset) is not bool:
        raise ValueError("reset must be a boolean")

    root = Path(workspace_root)
    _reject_symlink_ancestors(root)
    store_dir = root / safe_workspace / safe_namespace / safe_platform
    _reject_symlink_ancestors(store_dir)
    store_path = store_dir / "store.json"
    _reject_symlink_ancestors(store_path)

    if store_path.is_symlink():
        raise ValueError(f"store path must not be a symlink: {store_path}")
    if store_path.is_dir():
        raise ValueError(f"store path must not be a directory: {store_path}")
    reset_performed = bool(reset and store_path.exists())

    store_payload = {
        "schema": report["schema"],
        "seed": report["seed"],
        "namespace": safe_namespace,
        "workspace_id": safe_workspace,
        "platform": safe_platform,
        "actors": report["actors"],
        "resources": report["resources"],
        "relationships": report["relationships"],
        "pending_invites": report["pending_invites"],
        "visible": report["visible"],
        "fixture_sha256": report["fixture_sha256"],
        "matrix_sha256": report["matrix_sha256"],
        "reset_performed": reset_performed,
        "synthetic_only": True,
        "live_execution": "not_performed",
    }
    written = _write_json_private_atomic(store_path, store_payload)
    return {
        "schema": SCHEMA_VERSION,
        "platform": safe_platform,
        "workspace_id": safe_workspace,
        "namespace": safe_namespace,
        "store_path": str(written),
        "reset_performed": reset_performed,
        "fixture_sha256": report["fixture_sha256"],
        "synthetic_only": True,
        "live_execution": "not_performed",
    }
