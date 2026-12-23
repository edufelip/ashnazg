"""Verify resource visibility and revocation across isolated per-actor sessions."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol

from .experience.contracts import identifier, resource_key
from .experience.replay import contains_credential_literal

_REQUEST_KEYS = {
    "schema",
    "namespace",
    "writer",
    "resource_key",
    "initial_revision",
    "revision",
    "grant_revision",
    "revoke_revision",
    "readers",
    "grant_to",
    "revoke_from",
    "expected",
    "timeout_ms",
    "execution_mode",
}
_MODES = {"sequential_isolated", "concurrent_isolated"}
_PHASES = ("initial", "granted", "revoked")


class RoleWitnessAdapter(Protocol):
    offline_only: bool

    def open_session(self, actor: str, namespace: str) -> dict[str, Any]: ...
    def confirm_identity(self, session: dict[str, Any], expected_actor: str) -> bool: ...
    def sync_revision(self, session: dict[str, Any], target_revision: int, *, timeout_ms: int) -> dict[str, Any]: ...
    def grant(self, writer_session: dict[str, Any], key: int | str, recipients: list[str], revision: int) -> dict[str, Any]: ...
    def revoke(self, writer_session: dict[str, Any], key: int | str, recipients: list[str], revision: int) -> dict[str, Any]: ...
    def observe_ui(self, session: dict[str, Any], key: int | str) -> list[int | str] | None: ...
    def observe_store(self, session: dict[str, Any], key: int | str, revision: int) -> dict[str, Any] | None: ...
    def close_session(self, session: dict[str, Any]) -> bool: ...


def _typed_bag(values: list[int | str]) -> Counter[tuple[str, int | str]]:
    return Counter((type(item).__name__, item) for item in values)


def _validate_id_list(values: Any, name: str, *, allow_empty: bool = True) -> list[str]:
    if not isinstance(values, list):
        raise ValueError(f"{name} must be a list")
    if not allow_empty and not values:
        raise ValueError(f"{name} must not be empty")
    out: list[str] = []
    seen: set[str] = set()
    for item in values:
        safe = identifier(item)
        if contains_credential_literal(safe) or safe in seen:
            raise ValueError(f"{name} must contain unique safe identifiers")
        seen.add(safe)
        out.append(safe)
    return out


def _validate_resource_list(values: Any, name: str) -> list[int | str]:
    if not isinstance(values, list):
        raise ValueError(f"{name} must be a list of resource keys")
    out: list[int | str] = []
    for item in values:
        key = resource_key(item)
        if isinstance(key, str) and contains_credential_literal(key):
            raise ValueError(f"credential-like key in {name}")
        out.append(key)
    return out


def _parse_request(request: Any) -> dict[str, Any]:
    if not isinstance(request, dict) or request.keys() - _REQUEST_KEYS:
        raise ValueError("invalid role witness request")
    if type(request.get("schema")) is not int or request["schema"] != 1:
        raise ValueError("role witness request requires schema 1")

    namespace = identifier(request.get("namespace", "fixture-ns"))
    writer = identifier(request.get("writer"))
    key = resource_key(request.get("resource_key"))
    if contains_credential_literal([namespace, writer, key]):
        raise ValueError("credential-like identifier in role witness request")

    readers = _validate_id_list(request.get("readers"), "readers", allow_empty=False)
    if writer in readers:
        raise ValueError("writer must be distinct from readers")
    grant_to = _validate_id_list(request.get("grant_to", []), "grant_to")
    revoke_from = _validate_id_list(request.get("revoke_from", []), "revoke_from")
    reader_set = set(readers)
    if not set(grant_to) <= reader_set or not set(revoke_from) <= reader_set:
        raise ValueError("grant_to and revoke_from must name declared readers")

    initial_rev = request.get("initial_revision", 1)
    if "revision" in request and "grant_revision" in request:
        raise ValueError("provide only one of revision or grant_revision")
    grant_rev = request.get("grant_revision", request.get("revision", 2))
    revoke_rev = request.get("revoke_revision", grant_rev + 1 if type(grant_rev) is int else None)
    for label, value in (
        ("initial_revision", initial_rev),
        ("grant_revision", grant_rev),
        ("revoke_revision", revoke_rev),
    ):
        if type(value) is not int or value < 1:
            raise ValueError(f"{label} must be a positive integer")
    if not (initial_rev < grant_rev < revoke_rev):
        raise ValueError("revisions must satisfy initial_revision < grant_revision < revoke_revision")

    timeout_ms = request.get("timeout_ms", 5000)
    if type(timeout_ms) is not int or not 1 <= timeout_ms <= 60_000:
        raise ValueError("timeout_ms must be an integer between 1 and 60000")

    execution_mode = request.get("execution_mode", "sequential_isolated")
    if execution_mode not in _MODES:
        raise ValueError("unsupported execution_mode")

    if "expected" in request and request["expected"] is not None:
        raw_exp = request["expected"]
        if not isinstance(raw_exp, dict) or set(raw_exp) != set(_PHASES):
            raise ValueError("expected must declare initial, granted, and revoked phases")
        expected = {}
        for phase in _PHASES:
            phase_map = raw_exp[phase]
            if not isinstance(phase_map, dict) or set(phase_map) != reader_set:
                raise ValueError(f"expected.{phase} must cover every declared reader")
            expected[phase] = {
                reader: _validate_resource_list(phase_map[reader], f"expected.{phase}.{reader}")
                for reader in readers
            }
    else:
        granted_set = set(grant_to)
        remaining_set = granted_set - set(revoke_from)
        expected = {
            "initial": {reader: [] for reader in readers},
            "granted": {reader: ([key] if reader in granted_set else []) for reader in readers},
            "revoked": {reader: ([key] if reader in remaining_set else []) for reader in readers},
        }

    return {
        "namespace": namespace,
        "writer": writer,
        "resource_key": key,
        "readers": readers,
        "grant_to": grant_to,
        "revoke_from": revoke_from,
        "initial_revision": initial_rev,
        "grant_revision": grant_rev,
        "revoke_revision": revoke_rev,
        "timeout_ms": timeout_ms,
        "execution_mode": execution_mode,
        "expected": expected,
    }


def _combine_status(current: str, update: str) -> str:
    if "failed" in (current, update):
        return "failed"
    if "inconclusive" in (current, update):
        return "inconclusive"
    return "passed"


def _observe_reader_phase(
    adapter: RoleWitnessAdapter,
    actor: str,
    session: dict[str, Any],
    key: int | str,
    target_revision: int,
    expected_ids: list[int | str],
    timeout_ms: int,
) -> dict[str, Any]:
    if not adapter.confirm_identity(session, actor):
        return {
            "actor": actor,
            "revision": None,
            "expected": list(expected_ids),
            "ui_observed": None,
            "store_observed": None,
            "ui": "failed",
            "store": "failed",
            "reason": "identity_mismatch",
        }

    sync = adapter.sync_revision(session, target_revision, timeout_ms=timeout_ms)
    if (
        not isinstance(sync, dict)
        or sync.get("reached") is not True
        or type(sync.get("revision")) is not int
        or sync["revision"] != target_revision
    ):
        return {
            "actor": actor,
            "revision": sync.get("revision") if isinstance(sync, dict) else None,
            "expected": list(expected_ids),
            "ui_observed": None,
            "store_observed": None,
            "ui": "inconclusive",
            "store": "inconclusive",
            "reason": "revision_timeout",
        }

    if not adapter.confirm_identity(session, actor):
        return {
            "actor": actor,
            "revision": target_revision,
            "expected": list(expected_ids),
            "ui_observed": None,
            "store_observed": None,
            "ui": "failed",
            "store": "failed",
            "reason": "identity_mismatch",
        }
    ui_obs = adapter.observe_ui(session, key)
    if ui_obs is None:
        ui_status = "inconclusive"
        ui_list = None
    else:
        ui_list = _validate_resource_list(ui_obs, "observe_ui")
        ui_status = "passed" if _typed_bag(ui_list) == _typed_bag(expected_ids) else "failed"

    if not adapter.confirm_identity(session, actor):
        return {
            "actor": actor,
            "revision": target_revision,
            "expected": list(expected_ids),
            "ui_observed": ui_list,
            "store_observed": None,
            "ui": "failed",
            "store": "failed",
            "reason": "identity_mismatch",
        }
    store_obs = adapter.observe_store(session, key, target_revision)
    if (
        store_obs is None
        or not isinstance(store_obs, dict)
        or type(store_obs.get("revision")) is not int
        or store_obs["revision"] != target_revision
        or not isinstance(store_obs.get("visible_ids"), list)
    ):
        store_status = "inconclusive"
        store_list = None
    else:
        store_list = _validate_resource_list(store_obs["visible_ids"], "observe_store.visible_ids")
        store_status = "passed" if _typed_bag(store_list) == _typed_bag(expected_ids) else "failed"

    reason = None
    if ui_status == "failed" or store_status == "failed":
        if not expected_ids and ((ui_list and len(ui_list) > 0) or (store_list and len(store_list) > 0)):
            reason = "unauthorized_visibility"
        else:
            reason = "visibility_mismatch"
    elif ui_status == "inconclusive" or store_status == "inconclusive":
        reason = "reader_disconnected"

    return {
        "actor": actor,
        "revision": target_revision,
        "expected": list(expected_ids),
        "ui_observed": ui_list,
        "store_observed": store_list,
        "ui": ui_status,
        "store": store_status,
        "reason": reason,
    }


def run(request: dict[str, Any], adapter: RoleWitnessAdapter, *, live: bool = False) -> dict[str, Any]:
    """Execute a multi-actor grant/revoke visibility check over isolated sessions."""

    if type(live) is not bool:
        raise ValueError("live must be boolean")
    if not live and getattr(adapter, "offline_only", False) is not True:
        raise ValueError("adapter must declare offline_only=True unless live=True is explicitly requested")

    spec = _parse_request(request)
    writer = spec["writer"]
    readers = spec["readers"]
    actors = [writer, *readers]
    roles: dict[str, dict[str, str]] = {
        actor: {"ui": "inconclusive", "store": "inconclusive", "cleanup": "unknown"}
        for actor in actors
    }
    phases: dict[str, dict[str, Any]] = {}
    observed: dict[str, dict[str, list[int | str] | None]] = {"granted": {}, "revoked": {}}

    acquired: list[tuple[str, dict[str, Any]]] = []
    sessions: dict[str, dict[str, Any]] = {}
    outcome: str | None = None
    reason: str | None = None
    adapter_error = False

    try:
        seen_session_ids: set[str] = set()
        seen_profile_keys: set[tuple[str, int | str]] = set()
        for actor in actors:
            session = adapter.open_session(actor, spec["namespace"])
            if not isinstance(session, dict):
                outcome = "failed"
                reason = "invalid_session_handle"
                roles[actor]["ui"] = "failed"
                roles[actor]["store"] = "failed"
                roles[actor]["cleanup"] = "failed"
                break
            try:
                sid = identifier(session.get("session_id"))
                if contains_credential_literal(sid):
                    raise ValueError("credential-like session_id")
                raw_pid = session.get("profile_id")
                if raw_pid is not None:
                    pid = resource_key(raw_pid)
                    if isinstance(pid, str) and contains_credential_literal(pid):
                        raise ValueError("credential-like profile_id")
                    profile_key: tuple[str, int | str] | None = (type(pid).__name__, pid)
                else:
                    profile_key = None
            except ValueError:
                acquired.append((actor, session))
                outcome = "failed"
                reason = "invalid_session_handle"
                roles[actor]["ui"] = "failed"
                roles[actor]["store"] = "failed"
                break

            if sid in seen_session_ids:
                outcome = "failed"
                reason = "shared_session_identity"
                roles[actor]["ui"] = "failed"
                roles[actor]["store"] = "failed"
                roles[actor]["cleanup"] = "failed"
                break
            if profile_key is not None and profile_key in seen_profile_keys:
                # Distinct session_id still needs cleanup, but profile isolation failed.
                acquired.append((actor, session))
                outcome = "failed"
                reason = "shared_session_identity"
                roles[actor]["ui"] = "failed"
                roles[actor]["store"] = "failed"
                break
            acquired.append((actor, session))
            seen_session_ids.add(sid)
            if profile_key is not None:
                seen_profile_keys.add(profile_key)
            sessions[actor] = session

        if outcome is None:
            def run_phase(phase_name: str, rev: int) -> tuple[dict[str, dict[str, Any]], bool]:
                phase_error = False
                if spec["execution_mode"] == "concurrent_isolated" and len(readers) > 1:
                    results: dict[str, dict[str, Any]] = {}
                    with ThreadPoolExecutor(max_workers=len(readers)) as pool:
                        futures = {
                            reader: pool.submit(
                                _observe_reader_phase,
                                adapter,
                                reader,
                                sessions[reader],
                                spec["resource_key"],
                                rev,
                                spec["expected"][phase_name][reader],
                                spec["timeout_ms"],
                            )
                            for reader in readers
                        }
                        for reader in readers:
                            try:
                                results[reader] = futures[reader].result()
                            except Exception:
                                phase_error = True
                                results[reader] = {
                                    "actor": reader,
                                    "revision": None,
                                    "expected": list(spec["expected"][phase_name][reader]),
                                    "ui_observed": None,
                                    "store_observed": None,
                                    "ui": "inconclusive",
                                    "store": "inconclusive",
                                    "reason": "adapter_error",
                                }
                    return results, phase_error

                results = {}
                for reader in readers:
                    try:
                        results[reader] = _observe_reader_phase(
                            adapter,
                            reader,
                            sessions[reader],
                            spec["resource_key"],
                            rev,
                            spec["expected"][phase_name][reader],
                            spec["timeout_ms"],
                        )
                    except Exception:
                        phase_error = True
                        results[reader] = {
                            "actor": reader,
                            "revision": None,
                            "expected": list(spec["expected"][phase_name][reader]),
                            "ui_observed": None,
                            "store_observed": None,
                            "ui": "inconclusive",
                            "store": "inconclusive",
                            "reason": "adapter_error",
                        }
                return results, phase_error

            def record_phase(phase_name: str, results: dict[str, dict[str, Any]]) -> None:
                phases[phase_name] = results
                for reader, item in results.items():
                    if roles[reader]["ui"] == "inconclusive" and phase_name == "initial":
                        roles[reader]["ui"] = item["ui"]
                        roles[reader]["store"] = item["store"]
                    else:
                        roles[reader]["ui"] = _combine_status(roles[reader]["ui"], item["ui"])
                        roles[reader]["store"] = _combine_status(roles[reader]["store"], item["store"])
                    if phase_name in observed:
                        observed[phase_name][reader] = (
                            item["store_observed"]
                            if item["store_observed"] is not None
                            else item["ui_observed"]
                        )

            # Phase 1: baseline visibility at initial_revision
            initial_results, initial_err = run_phase("initial", spec["initial_revision"])
            record_phase("initial", initial_results)
            if initial_err:
                adapter_error = True

            # Phase 2: writer grants access once
            if not adapter_error:
                if not adapter.confirm_identity(sessions[writer], writer):
                    outcome = "failed"
                    reason = "identity_mismatch"
                    roles[writer]["ui"] = "failed"
                    roles[writer]["store"] = "failed"
                else:
                    grant_res = adapter.grant(
                        sessions[writer],
                        spec["resource_key"],
                        list(spec["grant_to"]),
                        spec["grant_revision"],
                    )
                    if not isinstance(grant_res, dict) or grant_res.get("status") != "passed":
                        roles[writer]["ui"] = "failed"
                        roles[writer]["store"] = "failed"
                        outcome = "failed"
                        reason = "grant_failed"
                    else:
                        roles[writer]["ui"] = "passed"
                        roles[writer]["store"] = "passed"
                        granted_results, granted_err = run_phase("granted", spec["grant_revision"])
                        record_phase("granted", granted_results)
                        if granted_err:
                            adapter_error = True

            # Phase 3: writer revokes access once
            if outcome is None and not adapter_error:
                if not adapter.confirm_identity(sessions[writer], writer):
                    outcome = "failed"
                    reason = "identity_mismatch"
                    roles[writer]["ui"] = "failed"
                    roles[writer]["store"] = "failed"
                else:
                    revoke_res = adapter.revoke(
                        sessions[writer],
                        spec["resource_key"],
                        list(spec["revoke_from"]),
                        spec["revoke_revision"],
                    )
                    if not isinstance(revoke_res, dict) or revoke_res.get("status") != "passed":
                        roles[writer]["ui"] = "failed"
                        roles[writer]["store"] = "failed"
                        outcome = "failed"
                        reason = "revoke_failed"
                    else:
                        revoked_results, revoked_err = run_phase("revoked", spec["revoke_revision"])
                        record_phase("revoked", revoked_results)
                        if revoked_err:
                            adapter_error = True
    except Exception:
        adapter_error = True
    finally:
        for actor, session in reversed(acquired):
            try:
                ok = bool(adapter.close_session(session))
                roles[actor]["cleanup"] = "verified" if ok else "failed"
            except Exception:
                roles[actor]["cleanup"] = "failed"

    cleanup_failed = any(roles[actor]["cleanup"] == "failed" for actor in actors)
    cleanup_all_verified = all(roles[actor]["cleanup"] == "verified" for actor in actors)
    role_statuses = [roles[actor][field] for actor in actors for field in ("ui", "store")]

    if outcome == "failed":
        pass
    elif "failed" in role_statuses or cleanup_failed:
        outcome = "failed"
        if reason is None:
            for phase_name in _PHASES:
                for item in phases.get(phase_name, {}).values():
                    if item.get("reason") in {"unauthorized_visibility", "visibility_mismatch", "identity_mismatch"}:
                        reason = item["reason"]
                        break
                if reason is not None:
                    break
            if reason is None and cleanup_failed:
                reason = "cleanup_failed"
    elif adapter_error:
        outcome = "inconclusive"
        reason = "adapter_error"
    elif all(status == "passed" for status in role_statuses) and cleanup_all_verified:
        outcome = "passed"
    else:
        outcome = "inconclusive"
        if reason is None:
            for phase_name in _PHASES:
                for item in phases.get(phase_name, {}).values():
                    if item.get("reason") is not None:
                        reason = item["reason"]
                        break
                if reason is not None:
                    break

    return {
        "schema": 1,
        "namespace": spec["namespace"],
        "writer": writer,
        "resource_key": spec["resource_key"],
        "execution_mode": spec["execution_mode"],
        "live_execution": "performed" if live else "not_performed",
        "outcome": outcome,
        "reason": reason,
        "roles": roles,
        "phases": phases,
        "observed": observed,
    }
