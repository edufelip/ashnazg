"""Qualification mode gates and an append-only private attempt ledger.

The fresh-device denominator is deliberately strict.  Relaunch and reuse are
useful supplemental measurements, but neither can be recorded as a fresh
attempt or replace the existing consecutive fresh gate.
"""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
from typing import Any, Mapping


class QualificationError(ValueError):
    """A receipt cannot contribute to the requested qualification cohort."""


MODES = frozenset({"fresh", "relaunch", "reuse"})
_SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_DIGEST = re.compile(r"[0-9a-fA-F]{64}\Z")
_LIFECYCLE_FIELDS = frozenset({"event", "name", "action", "selector", "target", "bundle_id"})


def _required_text(mapping: Mapping[str, Any], key: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise QualificationError(f"{key} is required")
    return value


def _required_bool(mapping: Mapping[str, Any], key: str, expected: bool | None = None) -> bool:
    value = mapping.get(key)
    if not isinstance(value, bool) or (expected is not None and value is not expected):
        suffix = f" must be {expected}" if expected is not None else " must be boolean"
        raise QualificationError(f"{key}{suffix}")
    return value


def _required_bool_alias(mapping: Mapping[str, Any], keys: tuple[str, ...], expected: bool = True) -> bool:
    """Require one explicitly observed spelling of a boolean evidence field."""

    for key in keys:
        if key in mapping:
            return _required_bool(mapping, key, expected)
    raise QualificationError(f"{keys[0]} is required")


def _validate_digest(value: Any, key: str) -> str:
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise QualificationError(f"{key} must be a SHA-256 digest")
    return value.lower()


def _cleanup_verified(receipt: Mapping[str, Any]) -> None:
    cleanup = receipt.get("cleanup")
    if isinstance(cleanup, str):
        if cleanup != "verified":
            raise QualificationError("attempt lacks verified cleanup")
    elif isinstance(cleanup, Mapping):
        if set(cleanup) - {"state", "device_list_checked", "device_empty"}:
            raise QualificationError("cleanup contains an unknown field")
        if cleanup.get("state") != "verified":
            raise QualificationError("attempt lacks verified cleanup")
    else:
        raise QualificationError("attempt lacks verified cleanup")
    if "cleanup_device_list_checked" in receipt:
        _required_bool(receipt, "cleanup_device_list_checked", True)
    elif "device_list_checked" in receipt:
        _required_bool(receipt, "device_list_checked", True)
    elif isinstance(cleanup, Mapping) and cleanup.get("device_list_checked") is True:
        pass
    else:
        raise QualificationError("cleanup device-list check is required")
    if "device_empty_after" in receipt:
        _required_bool(receipt, "device_empty_after", True)
    elif isinstance(cleanup, Mapping) and cleanup.get("device_empty") is True:
        pass
    else:
        raise QualificationError("empty device check is required")


def _lifecycle_events(receipt: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    events = receipt.get("lifecycle", receipt.get("lifecycle_receipts", receipt.get("events")))
    if not isinstance(events, (list, tuple)) or not events or len(events) > 128:
        raise QualificationError("ordered lifecycle receipts are required")
    normalized: list[Mapping[str, Any]] = []
    for event in events:
        if not isinstance(event, Mapping):
            raise QualificationError("lifecycle receipt must be an object")
        if set(event) - _LIFECYCLE_FIELDS:
            raise QualificationError("lifecycle receipt contains an unknown field")
        name = event.get("event", event.get("name", event.get("action")))
        if not isinstance(name, str) or not name.strip() or len(name) > 64:
            raise QualificationError("lifecycle event name is required")
        aliases = [event[key] for key in ("event", "name", "action") if key in event]
        if any(not isinstance(alias, str) or not alias.strip() or len(alias) > 64 for alias in aliases):
            raise QualificationError("lifecycle event name is required")
        if len({_event_name({"event": alias}) for alias in aliases}) != 1:
            raise QualificationError("lifecycle event aliases disagree")
        if "selector" in event and "target" in event and event["selector"] != event["target"]:
            raise QualificationError("lifecycle selector aliases disagree")
        if "selector" in event and (not isinstance(event["selector"], str) or not event["selector"].strip()):
            raise QualificationError("lifecycle selector must be non-empty text")
        if "target" in event and (not isinstance(event["target"], str) or not event["target"].strip()):
            raise QualificationError("lifecycle target must be non-empty text")
        if "bundle_id" in event and (not isinstance(event["bundle_id"], str) or not event["bundle_id"].strip()):
            raise QualificationError("lifecycle bundle_id must be non-empty text")
        normalized.append(event)
    return normalized


def _event_name(event: Mapping[str, Any]) -> str:
    value = event.get("event", event.get("name", event.get("action", "")))
    return value.strip().lower().replace("-", "_") if isinstance(value, str) else ""


def _observed_ready_selector(events: list[Mapping[str, Any]]) -> str | None:
    selectors = [event.get("selector", event.get("target")) for event in events if _event_name(event) in {"ready", "ready_selector", "home_ready"}]
    selectors = [value for value in selectors if isinstance(value, str) and value.strip()]
    if not selectors:
        return None
    if len(set(selectors)) != 1:
        raise QualificationError("lifecycle readiness selectors disagree")
    return selectors[0]


def _validate_lifecycle(receipt: Mapping[str, Any], mode: str, cohort: Mapping[str, Any]) -> str:
    events = _lifecycle_events(receipt)
    selector = cohort.get("ready_selector")
    if selector is not None:
        selector = _required_text(cohort, "ready_selector")
    observed_selector = _observed_ready_selector(events)
    receipt_selector = receipt.get("ready_selector")
    if receipt_selector is not None:
        receipt_selector = _required_text({"ready_selector": receipt_selector}, "ready_selector")
        if observed_selector is not None and receipt_selector != observed_selector:
            raise QualificationError("receipt readiness selector disagrees with lifecycle")
        observed_selector = observed_selector or receipt_selector
    if observed_selector is None:
        raise QualificationError("ready selector receipt is required")
    if selector is not None and observed_selector != selector:
        raise QualificationError("lifecycle reached a different readiness selector")
    selector = selector or observed_selector
    ready_indices = [index for index, event in enumerate(events) if _event_name(event) in {"ready", "ready_selector", "home_ready"}]
    if not ready_indices:
        raise QualificationError("ready lifecycle event is required")
    install_indices = [index for index, event in enumerate(events) if _event_name(event) in {"install", "app_install", "app_installed", "installed"}]
    if mode == "fresh":
        if not install_indices:
            raise QualificationError("fresh lifecycle lacks install event")
        if not any(install < ready for install in install_indices for ready in ready_indices):
            raise QualificationError("fresh install must precede readiness")
    elif mode == "relaunch":
        exits = [index for index, event in enumerate(events) if _event_name(event) in {"process_exit", "exit", "stopped"}]
        launches = [index for index, event in enumerate(events) if _event_name(event) in {"launch", "app_launch", "relaunched"}]
        if not exits or not launches:
            raise QualificationError("relaunch lifecycle requires process exit and launch receipts")
        if not any(exit_index < launch < ready for exit_index in exits for launch in launches for ready in ready_indices):
            raise QualificationError("relaunch must exit before launch and reach readiness")
        for launch in launches:
            launch_selector = events[launch].get("selector", events[launch].get("target"))
            if launch_selector is not None and launch_selector != selector:
                raise QualificationError("relaunch launch selector differs from ready selector")
    else:
        launches = [index for index, event in enumerate(events) if _event_name(event) in {"launch", "app_launch", "relaunched"}]
        if not launches or not any(launch < ready for launch in launches for ready in ready_indices):
            raise QualificationError("reuse lifecycle requires launch before readiness")
    return selector


def validate_attempt(receipt: Mapping[str, Any], mode: str, cohort: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one receipt against a mode-specific cohort and return a copy.

    No field is defaulted: omitted evidence is rejected so a missing device or
    cleanup observation cannot accidentally improve a denominator.
    """

    if not isinstance(receipt, Mapping):
        raise QualificationError("receipt must be an object")
    if mode not in MODES:
        raise QualificationError(f"unknown qualification mode {mode!r}")
    if not isinstance(cohort, Mapping):
        raise QualificationError("cohort must be an object")
    cohort_id = _required_text(cohort, "id")
    expected_digest = _validate_digest(cohort.get("app_sha256"), "cohort app_sha256")
    if _required_text(receipt, "mode") != mode:
        raise QualificationError("attempt belongs to another qualification mode")
    if _required_text(receipt, "cohort") != cohort_id:
        raise QualificationError("attempt belongs to another qualification cohort")
    if _required_text(receipt, "device") == "":
        raise QualificationError("device is required")
    if _validate_digest(receipt.get("app_sha256"), "app_sha256") != expected_digest:
        raise QualificationError("attempt did not reuse the pinned app digest")
    _cleanup_verified(receipt)
    _validate_lifecycle(receipt, mode, cohort)

    if mode == "fresh":
        _required_bool(receipt, "device_reused", False)
        _required_bool(receipt, "device_existed_before", False)
        _required_bool(receipt, "app_present_before", False)
        _required_bool_alias(receipt, ("app_absent_after", "app_absent"), True)
    else:
        _required_bool(receipt, "same_device", True)
        _required_bool(receipt, "device_reused", True)
        _required_bool(receipt, "device_existed_before", True)
        _required_bool(receipt, "app_present_before", True)
        _required_bool_alias(receipt, ("app_data_retained", "retained_data"), True)
        if mode == "relaunch":
            _required_bool_alias(receipt, ("process_exited", "process_exit_observed"), True)

    # Preserve the complete failed receipt for investigation, but ensure the
    # caller cannot mutate the validated object behind the ledger's back.
    return copy.deepcopy(dict(receipt))


def _safe_segment(value: str, name: str) -> str:
    if not isinstance(value, str) or not _SEGMENT.fullmatch(value):
        raise QualificationError(f"{name} is not a safe ledger segment")
    return value


def ledger_attempt_path(root: Path, cohort: str, mode: str, attempt: int) -> Path:
    root = Path(root)
    if mode not in MODES:
        raise QualificationError(f"unknown qualification mode {mode!r}")
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        raise QualificationError("attempt must be a positive integer")
    return root / "cohorts" / _safe_segment(cohort, "cohort") / mode / str(attempt)


def _ensure_private_directory(path: Path, *, create: bool = False) -> None:
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise QualificationError(f"ledger path is not a private directory: {path}")
    if create and not path.exists():
        path.mkdir(mode=0o700, parents=True)
    if not path.is_dir():
        raise QualificationError(f"ledger directory is missing: {path}")
    info = os.stat(path)
    if info.st_uid != os.getuid() or (info.st_mode & 0o777) != 0o700:
        raise QualificationError(f"ledger directory is not owned privately: {path}")


def _ensure_private_chain(root: Path, relative: tuple[str, ...]) -> Path:
    """Create each ledger component after checking it is not a symlink."""

    current = root
    for component in relative:
        current = current / component
        _ensure_private_directory(current, create=True)
    return current


class QualificationLedger:
    """Append-only attempts beneath ``cohorts/<id>/<mode>/<attempt>/``."""

    def __init__(self, root: Path, cohort_id: str, mode: str, *, app_sha256: str | None = None, ready_selector: str | None = None):
        if mode not in MODES:
            raise QualificationError(f"unknown qualification mode {mode!r}")
        self.root = Path(root)
        self.cohort_id = _safe_segment(cohort_id, "cohort")
        self.mode = mode
        _ensure_private_directory(self.root, create=True)
        self.directory = _ensure_private_chain(self.root, ("cohorts", self.cohort_id, self.mode))
        self.cohort_directory = self.directory.parent
        self.cohort_marker = self.cohort_directory / "cohort.json"
        self.app_sha256 = _validate_digest(app_sha256, "cohort app_sha256") if app_sha256 is not None else None
        self.ready_selector = _required_text({"ready_selector": ready_selector}, "ready_selector") if ready_selector is not None else None
        if self.cohort_marker.exists() or self.cohort_marker.is_symlink():
            if self.cohort_marker.is_symlink() or not self.cohort_marker.is_file():
                raise QualificationError("cohort marker is not a regular file")
            marker_info = self.cohort_marker.stat()
            if marker_info.st_uid != os.getuid() or marker_info.st_mode & 0o022:
                raise QualificationError("cohort marker is not privately owned")
            try:
                marker = json.loads(self.cohort_marker.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise QualificationError("cohort marker is malformed") from exc
            valid_marker_shape = isinstance(marker, Mapping) and set(marker) in ({"id", "app_sha256"}, {"id", "app_sha256", "ready_selector"})
            if not valid_marker_shape or marker.get("id") != self.cohort_id:
                raise QualificationError("cohort marker identity mismatch")
            stored_digest = _validate_digest(marker.get("app_sha256"), "cohort app_sha256")
            if self.app_sha256 is not None and stored_digest != self.app_sha256:
                raise QualificationError("cohort app digest mismatch")
            self.app_sha256 = stored_digest
            if "ready_selector" in marker:
                stored_selector = _required_text(marker, "ready_selector")
                if self.ready_selector is not None and stored_selector != self.ready_selector:
                    raise QualificationError("cohort readiness selector mismatch")
                self.ready_selector = stored_selector

    def record(self, attempt: int, receipt: Mapping[str, Any]) -> Path:
        expected_digest = self.app_sha256 or receipt.get("app_sha256")
        cohort = {"id": self.cohort_id, "app_sha256": expected_digest}
        if self.ready_selector is not None:
            cohort["ready_selector"] = self.ready_selector
        validated = validate_attempt(receipt, self.mode, cohort)
        destination = ledger_attempt_path(self.root, self.cohort_id, self.mode, attempt)
        if destination.exists() or destination.is_symlink():
            raise QualificationError("attempt already exists; failed attempts are retained")
        if self.app_sha256 is None:
            self.app_sha256 = validated["app_sha256"]
            self.ready_selector = _validate_lifecycle(validated, self.mode, {"id": self.cohort_id, "app_sha256": self.app_sha256})
            marker_payload = json.dumps({"id": self.cohort_id, "app_sha256": self.app_sha256, "ready_selector": self.ready_selector}, sort_keys=True) + "\n"
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            fd = os.open(self.cohort_marker, flags, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    stream.write(marker_payload)
                    stream.flush()
                    os.fsync(stream.fileno())
            except Exception:
                raise
        destination.mkdir(mode=0o700)
        path = destination / "receipt.json"
        payload = json.dumps(validated, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode() + b"\n"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        fd = os.open(path, flags, 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
        except Exception:
            # Keep the attempt directory and any partial receipt for diagnosis;
            # never silently reuse this attempt number.
            raise
        return destination

    def attempts(self) -> tuple[Path, ...]:
        entries = []
        for path in self.directory.iterdir():
            if path.is_symlink() or not path.is_dir() or not path.name.isdigit() or int(path.name) < 1:
                raise QualificationError("ledger contains an unsafe attempt entry")
            receipt = path / "receipt.json"
            if receipt.is_symlink() or not receipt.is_file():
                raise QualificationError("ledger attempt lacks a regular receipt")
            info = receipt.stat()
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise QualificationError("ledger receipt is not privately owned")
            entries.append(path)
        return tuple(sorted(entries, key=lambda item: int(item.name)))

