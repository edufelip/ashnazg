"""Compare complete fixture inventories without publishing field values."""

from __future__ import annotations

from ..frontier import identifier
from ..suite_io import encode
from .contracts import resource_key
from .replay import contains_credential_literal


def _path(row):
    if not isinstance(row, list) or len(row) != 5:
        raise ValueError("expected actor, collection, key, field and value or operation")
    actor, collection, key, field, _ = row
    if contains_credential_literal(row[:4]):
        raise ValueError("credential-like inventory identifier")
    return identifier(actor), identifier(collection), resource_key(key), identifier(field)


def _operations(rows):
    if not isinstance(rows, list):
        raise ValueError("expected a list of exact operations")
    operations = set()
    for row in rows:
        edit = (*_path(row), row[4])
        if edit[4] not in ("insert", "update", "delete") or edit in operations:
            raise ValueError("unknown or duplicate operation")
        operations.add(edit)
    return operations


def _inventory(snapshot):
    if snapshot is None:
        return None
    if not isinstance(snapshot, dict) or set(snapshot) != {"complete", "count", "rows"}:
        raise ValueError("expected complete, count and rows")
    rows = snapshot["rows"]
    if not isinstance(rows, list) or type(snapshot["count"]) is not int:
        raise ValueError("invalid inventory")
    if snapshot["complete"] is not True or snapshot["count"] != len(rows):
        return None
    result = {}
    for row in rows:
        path = _path(row)
        if path in result:
            raise ValueError("duplicate inventory key")
        # Canonical JSON distinguishes null, false and zero, including nested values.
        result[path] = encode(row[4])
    return result


def _ordered(edits):
    def order(edit):
        actor, collection, key, field, operation = edit
        return actor, collection, isinstance(key, str), key, field, operation

    return [list(edit) for edit in sorted(edits, key=order)]


def freeze(plan):
    """Capture the original inventory and policy before dispatching any action."""
    if not isinstance(plan, dict) or set(plan) != {"before", "allow", "required"}:
        raise ValueError("expected before, allow and required")
    before = _inventory(plan["before"])
    allowed = _operations(plan["allow"])
    required = _operations(plan["required"])
    if not required <= allowed:
        raise ValueError("required edits must also be allowed")

    def compare(snapshot):
        after = _inventory(snapshot)
        if before is None or after is None:
            return {"outcome": "inconclusive", "forbidden": None, "missing": None}
        edits = set()
        for path in before.keys() | after.keys():
            if path not in before:
                edits.add((*path, "insert"))
            elif path not in after:
                edits.add((*path, "delete"))
            elif before[path] != after[path]:
                edits.add((*path, "update"))
        forbidden = edits - allowed
        missing = required - edits
        return {"outcome": "failed" if forbidden or missing else "passed",
                "forbidden": _ordered(forbidden), "missing": _ordered(missing)}

    return compare


def evaluate(request: dict) -> dict:
    if not isinstance(request, dict):
        raise ValueError("expected change check")
    plan = dict(request)
    after = plan.pop("after", None)
    return freeze(plan)(after)
