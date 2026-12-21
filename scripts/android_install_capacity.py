"""Offline admission rules for explicitly negotiated Android installs."""

from __future__ import annotations

from dataclasses import dataclass


NATIVE_LIMIT_BYTES = 128 * 1024 * 1024
HARD_CAP_BYTES = 512 * 1024 * 1024


class InstallCapacityError(ValueError):
    """An install is not admitted by the selected backend gate."""


@dataclass(frozen=True)
class InstallCapacity:
    backend_id: str
    session_id: str
    max_bytes: int
    protocol_version: int
    negotiated: bool


def legacy_capacity(max_bytes: int = NATIVE_LIMIT_BYTES) -> InstallCapacity:
    if max_bytes != NATIVE_LIMIT_BYTES:
        raise InstallCapacityError("legacy capacity is fixed at 128 MiB")
    return InstallCapacity("legacy", "legacy", max_bytes, 1, False)


def negotiated_capacity(backend_id: str, session_id: str, max_bytes: int) -> InstallCapacity:
    if not backend_id or not session_id or max_bytes <= 0:
        raise InstallCapacityError("invalid capacity negotiation")
    if max_bytes > HARD_CAP_BYTES:
        raise InstallCapacityError("negotiated capacity exceeds hard cap")
    return InstallCapacity(backend_id, session_id, max_bytes, 1, True)


def admit_install(
    capacity: InstallCapacity,
    bytes_count: int,
    backend_id: str | None = None,
    session_id: str | None = None,
    *,
    client_max_bytes: int | None = None,
) -> None:
    if bytes_count <= 0 or bytes_count > HARD_CAP_BYTES or bytes_count > capacity.max_bytes:
        raise InstallCapacityError("install too large")
    if not capacity.negotiated and bytes_count > NATIVE_LIMIT_BYTES:
        raise InstallCapacityError("install too large for legacy capacity")
    if capacity.negotiated and (backend_id != capacity.backend_id or session_id != capacity.session_id):
        raise InstallCapacityError("capacity gate does not match backend or session")
    if client_max_bytes is not None and (client_max_bytes <= 0 or bytes_count > client_max_bytes):
        raise InstallCapacityError("install exceeds client capacity")
