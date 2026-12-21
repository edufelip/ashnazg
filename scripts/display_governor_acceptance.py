#!/usr/bin/env python3
"""Bounded display-governor evidence formatter.

Offline mode consumes already-collected JSON dumps and never contacts a guest.
The live path is an explicit integration seam for the Rust lease owner; it is
refused unless the caller supplies all lease inputs and an opt-in environment
flag.  This keeps this helper from becoming an accidental device launcher.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

try:
    from .display_governor import GovernorError, verify_acceptance_receipt
except ImportError:  # pragma: no cover
    from display_governor import GovernorError, verify_acceptance_receipt


class AcceptanceError(RuntimeError):
    pass


def _read_json(path: Path) -> dict:
    if path.is_symlink() or not path.is_file():
        raise AcceptanceError("receipt input must be a regular file")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AcceptanceError(f"receipt input is invalid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise AcceptanceError("receipt input must be an object")
    return value


def validate_live_inputs(args) -> None:
    required = ("state_dir", "lease_proof", "session_id", "owner_id", "generation")
    if any(getattr(args, field, None) in (None, "") for field in required):
        raise AcceptanceError("live governor mode requires state, lease and generation inputs")
    if os.environ.get("ASHNAZG_ALLOW_LIVE_GOVERNOR") != "1":
        raise AcceptanceError("live governor mode is disabled without ASHNAZG_ALLOW_LIVE_GOVERNOR=1")


def verify_offline(receipt: dict) -> dict:
    result = verify_acceptance_receipt(receipt)
    if result["complete"] is not True:
        return result
    # ui_snapshot is intentionally evidence-neutral.  If a caller records one,
    # it must not imply an active display request.
    snapshot = receipt.get("ui_snapshot")
    if snapshot is not None and not isinstance(snapshot, dict):
        return {"complete": False, "status": "incomplete", "missing": ["snapshot_shape"]}
    if isinstance(snapshot, dict) and snapshot.get("mode_changed") is True:
        return {"complete": False, "status": "incomplete", "missing": ["snapshot_neutrality"]}
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path, help="offline HWC/pool receipt")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--live", action="store_true", help="reserved explicit integration path")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--lease-proof", type=Path)
    parser.add_argument("--session-id")
    parser.add_argument("--owner-id")
    parser.add_argument("--generation", type=int)
    args = parser.parse_args(argv)
    try:
        if args.live:
            validate_live_inputs(args)
            raise AcceptanceError("live guest orchestration belongs to the lease-owned CLI")
        if args.receipt is None:
            raise AcceptanceError("offline mode requires --receipt")
        result = verify_offline(_read_json(args.receipt))
        encoded = json.dumps(result, sort_keys=True)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(encoded + "\n", encoding="utf-8")
        print(encoded)
        return 0 if result.get("complete") else 2
    except (AcceptanceError, GovernorError) as exc:
        print(f"display-governor: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
