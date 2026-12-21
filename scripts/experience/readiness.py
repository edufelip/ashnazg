"""Trusted app bundle and exact ready-screen verification."""

from __future__ import annotations

import hashlib
import plistlib
import stat
from pathlib import Path
from typing import Any, Mapping


def _regular(path: Path, description: str) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError as exc:
        raise ValueError(f"trusted {description} is missing") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) and description == "Info.plist":
        raise ValueError(f"trusted app bundle is missing a regular {description}")


def _visible_target(tree: Mapping[str, Any], ready_target: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(tree, Mapping) or tree.get("schema") != 1 or not isinstance(tree.get("nodes"), list):
        raise ValueError("ready tree is missing or malformed")
    test_id = ready_target.get("testId") if isinstance(ready_target, Mapping) else None
    if not isinstance(test_id, str) or not test_id:
        raise ValueError("ready target must contain a testId")
    nodes = [node for node in tree["nodes"] if isinstance(node, Mapping)
             and node.get("testId") == test_id and node.get("visible") is True
             and node.get("enabled", True) is True]
    if len(nodes) != 1:
        raise ValueError("ready target must match exactly one visible enabled node")
    return dict(nodes[0])


def verify_app_and_ready(app: str | Path, *, expected_bundle: str, tree: Mapping[str, Any],
                         ready_target: Mapping[str, Any], expected_plist_sha256: str | None = None,
                         expected_generation: int | None = None, observed_generation: int | None = None,
                         app_launch_ok: bool = True, backend_ready: bool = True) -> dict[str, Any]:
    """Verify a trusted bundle and the exact semantic node requested by a flow.

    This function observes only already-produced backend state.  It does not
    launch an app, retry an action, or infer readiness from a banner.
    """

    if not isinstance(expected_bundle, str) or not expected_bundle or "/" in expected_bundle:
        raise ValueError("expected bundle identifier is invalid")
    app_path = Path(app)
    try:
        app_info = app_path.lstat()
    except FileNotFoundError as exc:
        raise ValueError("trusted app bundle is missing") from exc
    if stat.S_ISLNK(app_info.st_mode) or not stat.S_ISDIR(app_info.st_mode):
        raise ValueError("trusted app bundle must be a regular directory")
    info = app_path / "Info.plist"
    _regular(info, "Info.plist")
    try:
        data = info.read_bytes()
        plist = plistlib.loads(data)
    except (OSError, plistlib.InvalidFileException, ValueError) as exc:
        raise ValueError("trusted Info.plist is malformed") from exc
    if not isinstance(plist, dict):
        raise ValueError("trusted Info.plist must contain a dictionary")
    bundle_id = plist.get("CFBundleIdentifier")
    if bundle_id != expected_bundle:
        raise ValueError("app bundle identifier does not match the flow")
    plist_sha256 = hashlib.sha256(data).hexdigest()
    if expected_plist_sha256 is not None and plist_sha256 != expected_plist_sha256:
        raise ValueError("Info.plist digest does not match the trusted input")
    if app_launch_ok is not True:
        raise ValueError("app launch failed")
    if backend_ready is not True:
        raise ValueError("backend is not ready")
    if ((expected_generation is not None or observed_generation is not None)
            and (type(expected_generation) is not int or type(observed_generation) is not int
                 or expected_generation < 1 or observed_generation != expected_generation)):
        raise ValueError("session generation mismatch")
    target = _visible_target(tree, ready_target)
    return {"schema": 1, "bundle_id": bundle_id, "ready": True,
            "target": target["testId"], "plist_sha256": plist_sha256,
            "evidence_kind": "observed_inputs", "live_execution": "not_performed",
            "backend_started": False, "external_calls": 0}

