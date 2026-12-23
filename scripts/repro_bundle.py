"""Export, inspect, and import private, deterministic reproduction bundles."""

from __future__ import annotations

import hashlib
import io
import json
import os
import tarfile
import tempfile
from pathlib import Path
from typing import Any, Protocol

from .experience.contracts import SHA256_RE, identifier, is_relative_path
from .experience.flight_recorder import redact
from .experience.replay import contains_credential_literal

MANIFEST_NAME = "repro-manifest.json"
MAX_MEMBERS = 64
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_ARCHIVE_BYTES = 8 * 1024 * 1024
MAX_RAW_ARCHIVE_BYTES = MAX_ARCHIVE_BYTES + 2 * 1024 * 1024


class ArchiveLimitExceeded(ValueError):
    """Raised when an archive or member exceeds configured size/count bounds."""

_MODES = frozenset({"export", "inspect", "import"})
_SCOPES = frozenset({"read_only", "attended", "fixture"})
_EXPORT_KEYS = frozenset({
    "schema",
    "mode",
    "workspace_id",
    "archive_name",
    "case_id",
    "tool_revisions",
    "allow_files",
    "private_dependencies",
    "events",
    "expected_state",
    "source_run_id",
    "run_id",
    "scope",
})
_READ_KEYS = frozenset({
    "schema",
    "mode",
    "workspace_id",
    "archive_name",
    "provided_inputs",
    "offline_replay",
    "run_id",
    "source_run_id",
    "scope",
})
_ALLOW_FILE_KEYS = frozenset({"alias", "relpath"})
_PRIVATE_DEP_REQUIRED_KEYS = frozenset({"alias", "sha256"})
_PRIVATE_DEP_ALLOWED_KEYS = frozenset({"alias", "sha256", "kind"})
_MANIFEST_REQUIRED_KEYS = frozenset({
    "schema",
    "case_id",
    "tool_revisions",
    "members",
    "private_dependencies",
    "events",
    "expected_state",
})
_MANIFEST_ALLOWED_KEYS = _MANIFEST_REQUIRED_KEYS | {"source_run_id"}
_MANIFEST_MEMBER_KEYS = frozenset({"alias", "relpath", "bytes", "sha256"})


class ReproBundleAdapter(Protocol):
    offline_only: bool

    def open_workspace(self, workspace_id: str) -> dict[str, Any]: ...
    def read_member(self, workspace: dict[str, Any], relpath: str) -> bytes: ...
    def write_archive(self, workspace: dict[str, Any], archive_name: str, entries: list[tuple[str, bytes]]) -> str: ...
    def read_archive(self, workspace: dict[str, Any], archive_name: str) -> list[dict[str, Any]]: ...
    def extract_member(self, workspace: dict[str, Any], relpath: str, data: bytes) -> bool: ...
    def close_workspace(self, workspace: dict[str, Any]) -> bool: ...


def _safe_id(value: Any, name: str) -> str:
    safe = identifier(value)
    if contains_credential_literal(safe):
        raise ValueError(f"credential-like identifier in {name}")
    return safe


def _safe_sha256(value: Any, name: str) -> str:
    if not isinstance(value, str) or SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"{name} must be 64 lowercase hexadecimal characters")
    return value


def _safe_relpath(value: Any, name: str) -> str:
    if not is_relative_path(value):
        raise ValueError(f"{name} must be a safe relative path")
    return value


def _reject_symlink_ancestors(path: Path) -> None:
    current = path if path.is_absolute() else Path.cwd() / path
    while True:
        if current.is_symlink():
            raise ValueError("path must not contain symlinked components")
        if current == current.parent:
            return
        current = current.parent


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _strict_json_loads(raw: bytes) -> Any:
    def reject_constant(value: str) -> Any:
        raise ValueError(f"non-finite JSON value: {value}")

    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    return json.loads(
        raw.decode("utf-8"),
        parse_constant=reject_constant,
        object_pairs_hook=reject_duplicates,
    )


def _deterministic_json_bytes(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


class LocalArchiveAdapter:
    """Offline file-backed adapter using deterministic stdlib tar archives."""

    offline_only = True

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def _workspace_path(self, workspace: dict[str, Any]) -> Path:
        raw_path = workspace.get("path")
        if not isinstance(raw_path, str) or not raw_path:
            raise ValueError("workspace handle missing path")
        path = Path(raw_path)
        _reject_symlink_ancestors(path)
        return path

    def open_workspace(self, workspace_id: str) -> dict[str, Any]:
        safe_ws = _safe_id(workspace_id, "workspace_id")
        _reject_symlink_ancestors(self.root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.root.chmod(0o700)
        ws_path = self.root / safe_ws
        _reject_symlink_ancestors(ws_path)
        ws_path.mkdir(parents=True, exist_ok=True)
        ws_path.chmod(0o700)
        return {
            "workspace_id": safe_ws,
            "session_id": f"local-{safe_ws}",
            "path": str(ws_path),
        }

    def read_member(self, workspace: dict[str, Any], relpath: str) -> bytes:
        _safe_relpath(relpath, "relpath")
        ws_path = self._workspace_path(workspace)
        target = ws_path / relpath
        _reject_symlink_ancestors(target)
        if not target.is_file():
            raise FileNotFoundError(f"member not found: {relpath}")
        if target.stat().st_size > MAX_FILE_BYTES:
            raise ArchiveLimitExceeded("member exceeds MAX_FILE_BYTES")
        with target.open("rb") as stream:
            data = stream.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise ArchiveLimitExceeded("member exceeds MAX_FILE_BYTES")
        return data

    def write_archive(self, workspace: dict[str, Any], archive_name: str, entries: list[tuple[str, bytes]]) -> str:
        _safe_relpath(archive_name, "archive_name")
        ws_path = self._workspace_path(workspace)
        target = ws_path / archive_name
        _reject_symlink_ancestors(target.parent)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.parent.chmod(0o700)
        if target.is_symlink():
            raise ValueError("archive target must not be a symlink")

        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as archive:
            for name, data in entries:
                _safe_relpath(name, "archive entry")
                if not isinstance(data, bytes):
                    raise ValueError("archive entry data must be bytes")
                info = tarfile.TarInfo(name=name)
                info.size = len(data)
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                info.mode = 0o600
                info.type = tarfile.REGTYPE
                archive.addfile(info, io.BytesIO(data))

        archive_bytes = buffer.getvalue()
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix=f".{target.name}.",
                suffix=".tmp",
                dir=target.parent,
                delete=False,
            ) as stream:
                temporary = Path(stream.name)
                os.chmod(temporary, 0o600)
                stream.write(archive_bytes)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
            temporary = None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass
        return _sha256(archive_bytes)

    def read_archive(self, workspace: dict[str, Any], archive_name: str) -> list[dict[str, Any]]:
        _safe_relpath(archive_name, "archive_name")
        ws_path = self._workspace_path(workspace)
        target = ws_path / archive_name
        _reject_symlink_ancestors(target)
        if not target.is_file():
            raise FileNotFoundError(f"archive not found: {archive_name}")
        if target.stat().st_size > MAX_RAW_ARCHIVE_BYTES:
            raise ArchiveLimitExceeded("archive exceeds MAX_RAW_ARCHIVE_BYTES")
        with target.open("rb") as stream:
            raw = stream.read(MAX_RAW_ARCHIVE_BYTES + 1)
        if len(raw) > MAX_RAW_ARCHIVE_BYTES:
            raise ArchiveLimitExceeded("archive exceeds MAX_RAW_ARCHIVE_BYTES")
        descriptors: list[dict[str, Any]] = []
        count = 0
        total_bytes = 0
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
            while True:
                member = archive.next()
                if member is None:
                    break
                count += 1
                if count > MAX_MEMBERS:
                    raise ArchiveLimitExceeded("archive exceeds MAX_MEMBERS")
                is_link = member.issym() or member.islnk()
                is_regular = member.isreg()
                data = b""
                if is_regular:
                    if member.size > MAX_FILE_BYTES:
                        raise ArchiveLimitExceeded("member exceeds MAX_FILE_BYTES")
                    stream = archive.extractfile(member)
                    data = stream.read(MAX_FILE_BYTES + 1) if stream is not None else b""
                    if len(data) > MAX_FILE_BYTES:
                        raise ArchiveLimitExceeded("member exceeds MAX_FILE_BYTES")
                    total_bytes += len(data)
                    if total_bytes > MAX_ARCHIVE_BYTES:
                        raise ArchiveLimitExceeded("archive exceeds MAX_ARCHIVE_BYTES")
                descriptors.append({
                    "name": member.name,
                    "is_regular": is_regular,
                    "is_link": is_link,
                    "data": data,
                })
        return descriptors

    def extract_member(self, workspace: dict[str, Any], relpath: str, data: bytes) -> bool:
        _safe_relpath(relpath, "relpath")
        if not isinstance(data, bytes):
            raise ValueError("extracted data must be bytes")
        ws_path = self._workspace_path(workspace)
        target = ws_path / relpath
        _reject_symlink_ancestors(target.parent)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.parent.chmod(0o700)
        if target.is_symlink():
            raise ValueError("extraction target must not be a symlink")
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix=f".{target.name}.",
                suffix=".tmp",
                dir=target.parent,
                delete=False,
            ) as stream:
                temporary = Path(stream.name)
                os.chmod(temporary, 0o600)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
            temporary = None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass
        return True

    def close_workspace(self, workspace: dict[str, Any]) -> bool:
        _ = self._workspace_path(workspace)
        return True


def _validate_live_guards(request: dict[str, Any], *, live: bool) -> tuple[str | None, str | None, str | None]:
    raw_source = request.get("source_run_id")
    source_run_id = _safe_id(raw_source, "source_run_id") if raw_source is not None else None

    raw_run_id = request.get("run_id")
    run_id = _safe_id(raw_run_id, "run_id") if raw_run_id is not None else None

    raw_scope = request.get("scope")
    if raw_scope is not None:
        if not isinstance(raw_scope, str) or raw_scope not in _SCOPES:
            raise ValueError("scope must be read_only, attended, or fixture")
        scope: str | None = raw_scope
    else:
        scope = None

    if live:
        if run_id is None:
            raise ValueError("live execution requires a non-empty run_id")
        if source_run_id is not None and run_id == source_run_id:
            raise ValueError("live execution requires a fresh run_id distinct from source_run_id")
        if scope is None:
            raise ValueError("live execution requires an explicit scope")

    return run_id, source_run_id, scope


_EXTRA_SECRET_KEY_SUBSTRINGS = ("api_key", "passwd")


def _redact_bundle_data(value: Any) -> Any:
    def _walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                key: "<redacted>"
                if any(part in str(key).casefold() for part in _EXTRA_SECRET_KEY_SUBSTRINGS)
                else _walk(item)
                for key, item in node.items()
            }
        if isinstance(node, list):
            return [_walk(item) for item in node]
        return node

    return _walk(redact(value))


def _parse_export_request(request: dict[str, Any], *, live: bool) -> dict[str, Any]:
    if request.keys() - _EXPORT_KEYS:
        raise ValueError("invalid repro bundle export request keys")
    workspace_id = _safe_id(request.get("workspace_id"), "workspace_id")
    archive_name = _safe_relpath(request.get("archive_name"), "archive_name")
    case_id = _safe_id(request.get("case_id"), "case_id")

    raw_tools = request.get("tool_revisions")
    if not isinstance(raw_tools, dict):
        raise ValueError("tool_revisions must be a mapping")
    tool_revisions = {
        _safe_id(k, "tool_revisions key"): _safe_id(v, "tool_revisions value")
        for k, v in raw_tools.items()
    }

    raw_allow = request.get("allow_files")
    if not isinstance(raw_allow, list) or not raw_allow:
        raise ValueError("allow_files must be a non-empty list")
    allow_files: list[dict[str, str]] = []
    seen_aliases: set[str] = set()
    seen_relpaths: set[str] = set()
    for entry in raw_allow:
        if not isinstance(entry, dict) or set(entry.keys()) != _ALLOW_FILE_KEYS:
            raise ValueError("allow_files entries require alias and relpath")
        alias = _safe_id(entry["alias"], "allow_files.alias")
        relpath = _safe_relpath(entry["relpath"], "allow_files.relpath")
        if relpath == MANIFEST_NAME:
            raise ValueError(f"allow_files cannot use reserved name {MANIFEST_NAME}")
        if alias in seen_aliases or relpath in seen_relpaths:
            raise ValueError("allow_files aliases and relpaths must be unique")
        seen_aliases.add(alias)
        seen_relpaths.add(relpath)
        allow_files.append({"alias": alias, "relpath": relpath})

    raw_private = request.get("private_dependencies", [])
    if not isinstance(raw_private, list):
        raise ValueError("private_dependencies must be a list")
    private_deps: list[dict[str, str]] = []
    seen_dep_aliases: set[str] = set()
    for entry in raw_private:
        if (
            not isinstance(entry, dict)
            or not _PRIVATE_DEP_REQUIRED_KEYS.issubset(entry.keys())
            or entry.keys() - _PRIVATE_DEP_ALLOWED_KEYS
        ):
            raise ValueError("private_dependencies entries require alias and sha256 (optional kind)")
        alias = _safe_id(entry["alias"], "private_dependencies.alias")
        if alias in seen_aliases or alias in seen_dep_aliases:
            raise ValueError("private_dependencies aliases must be unique and distinct from allow_files")
        digest = _safe_sha256(entry["sha256"], "private_dependencies.sha256")
        item: dict[str, str] = {"alias": alias, "sha256": digest}
        if "kind" in entry and entry["kind"] is not None:
            item["kind"] = _safe_id(entry["kind"], "private_dependencies.kind")
        seen_dep_aliases.add(alias)
        private_deps.append(item)

    raw_events = request.get("events", [])
    if not isinstance(raw_events, list) or any(not isinstance(item, dict) for item in raw_events):
        raise ValueError("events must be a list of objects")
    redacted_events = _redact_bundle_data(raw_events)

    raw_expected = request.get("expected_state", {})
    if not isinstance(raw_expected, dict):
        raise ValueError("expected_state must be an object")
    redacted_expected = _redact_bundle_data(raw_expected)

    run_id, source_run_id, scope = _validate_live_guards(request, live=live)

    return {
        "mode": "export",
        "workspace_id": workspace_id,
        "archive_name": archive_name,
        "case_id": case_id,
        "tool_revisions": tool_revisions,
        "allow_files": allow_files,
        "private_dependencies": sorted(private_deps, key=lambda item: item["alias"]),
        "events": redacted_events,
        "expected_state": redacted_expected,
        "run_id": run_id,
        "source_run_id": source_run_id,
        "scope": scope,
    }


def _parse_read_request(request: dict[str, Any], mode: str, *, live: bool) -> dict[str, Any]:
    if request.keys() - _READ_KEYS:
        raise ValueError(f"invalid repro bundle {mode} request keys")
    workspace_id = _safe_id(request.get("workspace_id"), "workspace_id")
    archive_name = _safe_relpath(request.get("archive_name"), "archive_name")

    raw_provided = request.get("provided_inputs", {})
    if not isinstance(raw_provided, dict):
        raise ValueError("provided_inputs must be a mapping of alias to sha256")
    provided_inputs = {
        _safe_id(k, "provided_inputs alias"): _safe_sha256(v, "provided_inputs sha256")
        for k, v in raw_provided.items()
    }

    offline_replay = request.get("offline_replay", False)
    if type(offline_replay) is not bool:
        raise ValueError("offline_replay must be boolean")

    run_id, source_run_id, scope = _validate_live_guards(request, live=live)

    return {
        "mode": mode,
        "workspace_id": workspace_id,
        "archive_name": archive_name,
        "provided_inputs": provided_inputs,
        "offline_replay": offline_replay,
        "run_id": run_id,
        "source_run_id": source_run_id,
        "scope": scope,
    }


def _validate_manifest(manifest: Any) -> dict[str, Any]:
    if (
        not isinstance(manifest, dict)
        or not _MANIFEST_REQUIRED_KEYS.issubset(manifest.keys())
        or manifest.keys() - _MANIFEST_ALLOWED_KEYS
    ):
        raise ValueError("invalid manifest keys")
    if type(manifest["schema"]) is not int or manifest["schema"] != 1:
        raise ValueError("manifest requires schema 1")
    case_id = _safe_id(manifest["case_id"], "manifest.case_id")

    source_run_id = None
    if manifest.get("source_run_id") is not None:
        source_run_id = _safe_id(manifest["source_run_id"], "manifest.source_run_id")

    raw_tools = manifest["tool_revisions"]
    if not isinstance(raw_tools, dict):
        raise ValueError("manifest.tool_revisions must be an object")
    tool_revisions = {
        _safe_id(k, "manifest.tool_revisions key"): _safe_id(v, "manifest.tool_revisions value")
        for k, v in raw_tools.items()
    }

    raw_members = manifest["members"]
    if not isinstance(raw_members, list):
        raise ValueError("manifest.members must be a list")
    members: list[dict[str, Any]] = []
    seen_aliases: set[str] = set()
    seen_relpaths: set[str] = set()
    for item in raw_members:
        if not isinstance(item, dict) or set(item.keys()) != _MANIFEST_MEMBER_KEYS:
            raise ValueError("manifest member requires alias, relpath, bytes, and sha256")
        alias = _safe_id(item["alias"], "manifest.member.alias")
        relpath = _safe_relpath(item["relpath"], "manifest.member.relpath")
        size = item["bytes"]
        if relpath == MANIFEST_NAME or alias in seen_aliases or relpath in seen_relpaths:
            raise ValueError("manifest members must be unique and not use manifest name")
        if type(size) is not int or size < 0:
            raise ValueError("manifest member bytes must be a non-negative integer")
        digest = _safe_sha256(item["sha256"], "manifest.member.sha256")
        seen_aliases.add(alias)
        seen_relpaths.add(relpath)
        members.append({"alias": alias, "relpath": relpath, "bytes": size, "sha256": digest})

    raw_deps = manifest["private_dependencies"]
    if not isinstance(raw_deps, list):
        raise ValueError("manifest.private_dependencies must be a list")
    private_deps: list[dict[str, str]] = []
    seen_dep_aliases: set[str] = set()
    for item in raw_deps:
        if (
            not isinstance(item, dict)
            or not _PRIVATE_DEP_REQUIRED_KEYS.issubset(item.keys())
            or item.keys() - _PRIVATE_DEP_ALLOWED_KEYS
        ):
            raise ValueError("manifest private dependency requires alias and sha256")
        alias = _safe_id(item["alias"], "manifest.private_dependencies.alias")
        if alias in seen_aliases or alias in seen_dep_aliases:
            raise ValueError("manifest private dependency aliases must be unique")
        digest = _safe_sha256(item["sha256"], "manifest.private_dependencies.sha256")
        dep: dict[str, str] = {"alias": alias, "sha256": digest}
        if "kind" in item and item["kind"] is not None:
            dep["kind"] = _safe_id(item["kind"], "manifest.private_dependencies.kind")
        seen_dep_aliases.add(alias)
        private_deps.append(dep)

    if not isinstance(manifest["events"], list) or not isinstance(manifest["expected_state"], dict):
        raise ValueError("manifest events and expected_state have invalid types")

    return {
        "schema": 1,
        "case_id": case_id,
        "source_run_id": source_run_id,
        "tool_revisions": tool_revisions,
        "members": members,
        "private_dependencies": sorted(private_deps, key=lambda d: d["alias"]),
        "events": manifest["events"],
        "expected_state": manifest["expected_state"],
    }


def _acquire_workspace(adapter: ReproBundleAdapter, workspace_id: str) -> dict[str, Any] | None:
    handle = adapter.open_workspace(workspace_id)
    if not isinstance(handle, dict):
        return None
    # Verify workspace ownership BEFORE returning so a mismatched or sentinel
    # handle returned by a buggy adapter is never closed by finally:.
    try:
        _safe_id(handle.get("session_id"), "session_id")
        if handle.get("workspace_id") != workspace_id:
            return None
    except ValueError:
        return None
    return dict(handle)


def _finalize_outcome(
    outcome: str | None,
    reason: str | None,
    cleanup: str,
    adapter_error: bool,
) -> tuple[str, str | None]:
    if outcome == "failed":
        return outcome, reason
    if cleanup == "failed":
        return "failed", "cleanup_failed"
    if adapter_error:
        return "inconclusive", "adapter_error"
    if outcome == "passed" and cleanup != "verified":
        return "inconclusive", "cleanup_unverified"
    if outcome is None:
        return "inconclusive", "unknown_state"
    return outcome, reason


def run(
    request: dict[str, Any],
    adapter: ReproBundleAdapter,
    *,
    live: bool = False,
) -> dict[str, Any]:
    """Export, inspect, or import a private reproduction bundle through *adapter*."""

    if type(live) is not bool:
        raise ValueError("live must be boolean")
    if not live and getattr(adapter, "offline_only", False) is not True:
        raise ValueError("adapter must declare offline_only=True unless live=True is explicitly requested")

    if not isinstance(request, dict):
        raise ValueError("request must be an object")
    if type(request.get("schema")) is not int or request["schema"] != 1:
        raise ValueError("repro bundle request requires schema 1")

    mode = request.get("mode", "inspect")
    if not isinstance(mode, str) or mode not in _MODES:
        raise ValueError("mode must be export, inspect, or import")

    if mode == "export":
        spec = _parse_export_request(request, live=live)
        return _run_export(spec, adapter, live=live)

    spec = _parse_read_request(request, mode, live=live)
    return _run_read(spec, adapter, live=live)


def _run_export(
    spec: dict[str, Any],
    adapter: ReproBundleAdapter,
    *,
    live: bool,
) -> dict[str, Any]:
    workspace_id = spec["workspace_id"]
    archive_name = spec["archive_name"]
    case_id = spec["case_id"]
    allow_files = spec["allow_files"]
    private_deps = spec["private_dependencies"]

    acquired_workspace: dict[str, Any] | None = None
    cleanup = "unknown"
    outcome: str | None = None
    reason: str | None = None
    adapter_error = False
    archive_sha256: str | None = None
    bundled_aliases: list[str] = []
    member_count = 0

    try:
        acquired = _acquire_workspace(adapter, workspace_id)
        if acquired is None:
            outcome = "failed"
            reason = "invalid_workspace_handle"
            cleanup = "failed"
        else:
            acquired_workspace = acquired
            if len(allow_files) + 1 > MAX_MEMBERS:
                outcome = "failed"
                reason = "archive_limit_exceeded"
            else:
                members: list[dict[str, Any]] = []
                entries_data: list[tuple[str, bytes]] = []
                total_bytes = 0
                for item in allow_files:
                    data = adapter.read_member(acquired_workspace, item["relpath"])
                    if not isinstance(data, bytes):
                        outcome = "failed"
                        reason = "invalid_member_data"
                        break
                    total_bytes += len(data)
                    if len(data) > MAX_FILE_BYTES or total_bytes > MAX_ARCHIVE_BYTES:
                        outcome = "failed"
                        reason = "archive_limit_exceeded"
                        break
                    digest = _sha256(data)
                    members.append({
                        "alias": item["alias"],
                        "relpath": item["relpath"],
                        "bytes": len(data),
                        "sha256": digest,
                    })
                    entries_data.append((item["relpath"], data))

                if outcome is None:
                    manifest: dict[str, Any] = {
                        "schema": 1,
                        "case_id": case_id,
                        "tool_revisions": {k: spec["tool_revisions"][k] for k in sorted(spec["tool_revisions"])},
                        "members": members,
                        "private_dependencies": private_deps,
                        "events": spec["events"],
                        "expected_state": spec["expected_state"],
                    }
                    if spec["source_run_id"] is not None:
                        manifest["source_run_id"] = spec["source_run_id"]
                    manifest_bytes = _deterministic_json_bytes(manifest)
                    total_bytes += len(manifest_bytes)
                    if len(manifest_bytes) > MAX_FILE_BYTES or total_bytes > MAX_ARCHIVE_BYTES:
                        outcome = "failed"
                        reason = "archive_limit_exceeded"
                    else:
                        entries = [(MANIFEST_NAME, manifest_bytes), *entries_data]
                        digest = adapter.write_archive(acquired_workspace, archive_name, entries)
                        archive_sha256 = _safe_sha256(digest, "archive_sha256")
                        bundled_aliases = [item["alias"] for item in members]
                        member_count = len(entries)
                        outcome = "passed"
                        reason = None
    except ArchiveLimitExceeded:
        outcome = "failed"
        reason = "archive_limit_exceeded"
    except Exception:
        adapter_error = True
    finally:
        if acquired_workspace is not None:
            try:
                closed = adapter.close_workspace(acquired_workspace) is True
            except Exception:
                closed = False
            cleanup = "verified" if closed else "failed"

    final_outcome, final_reason = _finalize_outcome(outcome, reason, cleanup, adapter_error)
    return {
        "schema": 1,
        "mode": "export",
        "case_id": case_id,
        "archive_name": archive_name,
        "archive_sha256": archive_sha256,
        "bundled_aliases": bundled_aliases,
        "private_dependencies": [dict(dep) for dep in private_deps],
        "member_count": member_count,
        "cleanup": cleanup,
        "outcome": final_outcome,
        "reason": final_reason,
        "live_execution": "performed" if live else "not_performed",
    }


def _run_read(
    spec: dict[str, Any],
    adapter: ReproBundleAdapter,
    *,
    live: bool,
) -> dict[str, Any]:
    mode = spec["mode"]
    workspace_id = spec["workspace_id"]
    archive_name = spec["archive_name"]
    provided_inputs = spec["provided_inputs"]
    offline_replay = spec["offline_replay"]

    acquired_workspace: dict[str, Any] | None = None
    cleanup = "unknown"
    outcome: str | None = None
    reason: str | None = None
    adapter_error = False
    case_id: str | None = None
    verified: list[str] = []
    required_inputs: list[str] = []
    extracted: list[str] = []
    offline_replay_status = "not_performed"

    try:
        acquired = _acquire_workspace(adapter, workspace_id)
        if acquired is None:
            outcome = "failed"
            reason = "invalid_workspace_handle"
            cleanup = "failed"
        else:
            acquired_workspace = acquired
            raw_entries = adapter.read_archive(acquired_workspace, archive_name)
            if not isinstance(raw_entries, list):
                outcome = "failed"
                reason = "unsafe_archive_member"
            elif len(raw_entries) > MAX_MEMBERS:
                outcome = "failed"
                reason = "archive_limit_exceeded"
            else:
                entry_map: dict[str, bytes] = {}
                total_bytes = 0
                for desc in raw_entries:
                    if not isinstance(desc, dict):
                        outcome = "failed"
                        reason = "unsafe_archive_member"
                        break
                    name = desc.get("name")
                    is_regular = desc.get("is_regular")
                    is_link = desc.get("is_link")
                    data = desc.get("data")
                    if (
                        is_link is True
                        or is_regular is not True
                        or not is_relative_path(name)
                        or name in entry_map
                        or not isinstance(data, bytes)
                    ):
                        outcome = "failed"
                        reason = "unsafe_archive_member"
                        break
                    total_bytes += len(data)
                    if len(data) > MAX_FILE_BYTES or total_bytes > MAX_ARCHIVE_BYTES:
                        outcome = "failed"
                        reason = "archive_limit_exceeded"
                        break
                    entry_map[name] = data

                manifest: dict[str, Any] | None = None
                if outcome is None:
                    raw_manifest = entry_map.get(MANIFEST_NAME)
                    if raw_manifest is None:
                        outcome = "failed"
                        reason = "manifest_member_mismatch"
                    else:
                        try:
                            manifest = _validate_manifest(_strict_json_loads(raw_manifest))
                        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
                            outcome = "failed"
                            reason = "manifest_member_mismatch"

                if outcome is None and manifest is not None:
                    case_id = manifest["case_id"]
                    if live and manifest["source_run_id"] is not None and spec["run_id"] == manifest["source_run_id"]:
                        outcome = "failed"
                        reason = "reused_source_run_id"
                    else:
                        expected_relpaths = {m["relpath"] for m in manifest["members"]}
                        actual_relpaths = set(entry_map.keys()) - {MANIFEST_NAME}
                        if actual_relpaths != expected_relpaths:
                            outcome = "failed"
                            reason = "manifest_member_mismatch"

                if outcome is None and manifest is not None:
                    for member in manifest["members"]:
                        data = entry_map[member["relpath"]]
                        if len(data) != member["bytes"] or _sha256(data) != member["sha256"]:
                            outcome = "failed"
                            reason = "tampered_member"
                            break

                if outcome is None and manifest is not None:
                    verified = [member["alias"] for member in manifest["members"]]
                    digest_mismatch = False
                    missing: list[str] = []
                    for dep in manifest["private_dependencies"]:
                        alias = dep["alias"]
                        if alias not in provided_inputs:
                            missing.append(alias)
                        elif provided_inputs[alias] != dep["sha256"]:
                            digest_mismatch = True
                    required_inputs = sorted(missing)

                    if digest_mismatch:
                        outcome = "failed"
                        reason = "dependency_digest_mismatch"
                    elif mode == "inspect":
                        if required_inputs:
                            outcome = "inconclusive"
                            reason = "missing_required_inputs"
                        else:
                            outcome = "passed"
                            reason = None
                    else:
                        if required_inputs:
                            outcome = "inconclusive"
                            reason = "missing_required_inputs"
                        else:
                            for member in manifest["members"]:
                                ok = adapter.extract_member(
                                    acquired_workspace,
                                    member["relpath"],
                                    entry_map[member["relpath"]],
                                )
                                if ok is not True:
                                    outcome = "failed"
                                    reason = "extraction_failed"
                                    break
                                extracted.append(member["alias"])
                            if outcome is None:
                                outcome = "passed"
                                reason = None
                                if offline_replay and not live:
                                    offline_replay_status = "passed"
    except ArchiveLimitExceeded:
        outcome = "failed"
        reason = "archive_limit_exceeded"
    except Exception:
        adapter_error = True
    finally:
        if acquired_workspace is not None:
            try:
                closed = adapter.close_workspace(acquired_workspace) is True
            except Exception:
                closed = False
            cleanup = "verified" if closed else "failed"

    final_outcome, final_reason = _finalize_outcome(outcome, reason, cleanup, adapter_error)
    return {
        "schema": 1,
        "mode": mode,
        "case_id": case_id,
        "archive_name": archive_name,
        "verified": verified,
        "required_inputs": required_inputs,
        "extracted": extracted,
        "offline_replay": offline_replay_status,
        "cleanup": cleanup,
        "outcome": final_outcome,
        "reason": final_reason,
        "live_execution": "performed" if live else "not_performed",
    }
