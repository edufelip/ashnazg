"""Deterministic, independently writable branches of a disposable mock checkpoint."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

from ..suite_io import decode, encode, persist, read, sha
from .contracts import is_relative_path

_CREDENTIAL_FILENAME = re.compile(
    r"(?i)(?:password|passwd|secret|token|credential|authorization|api[-_]?key|private[-_]?key|\.pem$|\.key$)"
)
_CREDENTIAL_CONTENT = re.compile(
    rb"""(?i)\b(?:password|passwd|secret|token|authorization|bearer|api[-_]?key)\b["']?\s*(?:=|:)"""
)
_HEX = re.compile(r"[0-9a-f]{64}")
MAX_SEED_FILE_BYTES = 8 * 1024 * 1024
MAX_SEED_BYTES = 32 * 1024 * 1024


def _reject_symlink_ancestors(path: Path, description: str) -> None:
    current = path if path.is_absolute() else Path.cwd() / path
    if any(parent.is_symlink() for parent in (current, *current.parents)):
        raise ValueError(f"{description} cannot contain symlinked path components")


def sha256(path: str | Path) -> str:
    return sha(read(Path(path), MAX_SEED_FILE_BYTES))


def digest_manifest(files: list[dict[str, str]]) -> str:
    encoded = json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _validate_name(value: str) -> None:
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", value) is None:
        raise ValueError("branch must be a safe identifier")


def _branch_digest(manifest: dict) -> str:
    fields = ("branch", "seed", "generation", "parent_sha256", "state_sha256", "starting_assertion")
    return sha(encode({k: manifest.get(k) for k in fields}))


def _load_seed(seed: Path) -> tuple[dict, str, dict[str, bytes]]:
    source = seed / "checkpoint.json"
    if source.is_symlink():
        raise ValueError("seed checkpoint manifest cannot be a symlink")
    try:
        raw = read(source)
        manifest = decode(raw)
    except (OSError, ValueError) as exc:
        raise ValueError("seed checkpoint manifest is missing or malformed") from exc
    if (not isinstance(manifest, dict) or type(manifest.get("schema")) is not int
            or manifest["schema"] != 1 or manifest.get("source_kind") != "disposable_mock"
            or not isinstance(manifest.get("files"), list) or not manifest["files"]):
        raise ValueError("seed checkpoint manifest is invalid")
    generation = manifest.get("generation", 0)
    if type(generation) is not int or generation < 0:
        raise ValueError("invalid parent generation")
    if generation or any(k in manifest for k in ("parent_sha256", "branch_sha256", "branch")):
        _validate_name(manifest.get("branch"))
        parent = manifest.get("parent_sha256")
        if (generation == 0 or type(manifest.get("seed")) is not int
                or not isinstance(parent, str) or not _HEX.fullmatch(parent)
                or manifest.get("branch_sha256") != _branch_digest(manifest)):
            raise ValueError("checkpoint branch identity mismatch")
    actual = set()
    for item in seed.rglob("*"):
        if item.is_symlink():
            raise ValueError("seed state cannot contain symlinks")
        if item.is_dir() or item == source:
            continue
        if not item.is_file() or item.stat().st_nlink != 1:
            raise ValueError("seed state requires independent regular files")
        actual.add(item.relative_to(seed).as_posix())

    # Keep only verified bytes. A second filesystem walk must never change
    # which files, or which version of a file, will be published.
    contents = {}
    total = 0
    for entry in manifest["files"]:
        if not isinstance(entry, dict) or set(entry) != {"path", "sha256"}:
            raise ValueError("invalid seed file entry")
        key = entry["path"]
        if not is_relative_path(key) or key not in actual or key in contents:
            raise ValueError("seed checkpoint manifest does not cover the seed")
        if any(_CREDENTIAL_FILENAME.search(part) for part in Path(key).parts):
            raise ValueError("seed state cannot contain credential files")
        data = read(seed / key, MAX_SEED_FILE_BYTES)
        total += len(data)
        if total > MAX_SEED_BYTES:
            raise ValueError("seed state exceeds size limit")
        if _CREDENTIAL_CONTENT.search(data):
            raise ValueError("seed state cannot contain credential material")
        if sha(data) != entry["sha256"]:
            raise ValueError("seed state was modified after its checkpoint")
        contents[key] = data
    files = sorted(manifest["files"], key=lambda row: row["path"])
    if actual != set(contents) or manifest.get("state_sha256") != digest_manifest(files):
        raise ValueError("seed checkpoint manifest does not cover the seed")
    return manifest, sha(raw), contents


def branch_from_seed(seed_root: str | Path, destination: str | Path, *, branch: str, seed_value: int,
                     expected_parent_sha256: str | None = None, expected_generation: int | None = None,
                     expected_screen: str | None = None, expected_visible: str | None = None) -> dict[str, Any]:
    if type(seed_value) is not int:
        raise ValueError("seed must be an integer")
    _validate_name(branch)
    seed_input = Path(seed_root)
    destination_path = Path(destination)
    _reject_symlink_ancestors(seed_input, "seed state")
    _reject_symlink_ancestors(destination_path, "branch destination")
    seed = seed_input.resolve()
    destination_path = destination_path.resolve()
    if not seed.is_dir():
        raise ValueError("seed state must be a regular directory")
    if destination_path.exists() or seed in destination_path.parents:
        raise ValueError("branch destination must be a fresh sibling")
    if any((seed / name).exists() for name in
           ("recordings", "workers.json", "summary.json", "junit.xml", "identity.json", "0.assigned")):
        raise ValueError("live session directory is not branchable")

    parent, pin, contents = _load_seed(seed)
    generation = parent.get("generation", 0)
    if expected_parent_sha256 is not None and expected_parent_sha256 != pin:
        raise ValueError("wrong parent checkpoint digest")
    if expected_generation is not None and (type(expected_generation) is not int or expected_generation != generation):
        raise ValueError("wrong parent generation")
    assertion = None
    if expected_screen is not None or expected_visible is not None:
        _validate_name(expected_screen)
        _validate_name(expected_visible)
        screen = decode(contents.get("screen.json", b"null"))
        if (not isinstance(screen, dict) or screen.get("screen") != expected_screen
                or not isinstance(screen.get("visible"), list) or screen["visible"].count(expected_visible) != 1):
            raise ValueError("seed does not satisfy the starting assertion")
        assertion = {"screen": expected_screen, "visible": expected_visible, "status": "passed"}
    manifest = {"schema": 1, "source_kind": "disposable_mock", "live_execution": "not_performed",
                "branch": branch, "seed": seed_value, "parent": seed.name, "parent_sha256": pin,
                "generation": generation + 1, "state_sha256": parent["state_sha256"],
                "starting_assertion": assertion, "files": parent["files"]}
    manifest["branch_sha256"] = _branch_digest(manifest)
    destination_path.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        for key, data in contents.items():
            target = destination_path / key
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            persist(target, data)
        if sha256(seed / "checkpoint.json") != pin:
            raise ValueError("parent changed during copy")
        persist(destination_path / "checkpoint.json", encode(manifest))
    except BaseException:
        shutil.rmtree(destination_path)
        raise
    return manifest
