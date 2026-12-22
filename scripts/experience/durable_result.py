"""Join an immutable runner receipt to an independent, post-reopen fixture read."""

from __future__ import annotations

from ..frontier import identifier
from ..suite_evidence import FIELDS, belongs
from ..suite_io import encode, sha
from . import forbidden_changes
from .contracts import resource_key, validate_record
from .replay import contains_credential_literal

_PLAN = {"assignment", "ui_assertion", "ui_source", "observer", "actor",
         "resource_key", "expected_revision", "expected_count"}
_READ = {"assignment", "source", "reopened", "actor", "resource_key", "revision", "count"}


def _natural(value):
    return type(value) is int and value >= 0


def _reason(read, assignment, source, cache, actor, key, revision):
    if read is None or read == {"unavailable": True}:
        return "unavailable"
    if not isinstance(read, dict) or read.keys() - _READ - {"after"}:
        raise ValueError("invalid observer response")
    if not _READ <= read.keys():
        return "incomplete_read"
    if not isinstance(read["assignment"], dict) or not belongs(assignment, read["assignment"]):
        return "wrong_assignment"
    if read["reopened"] is not True or read["source"] != source or source == cache:
        return "unverified_source"
    if read["actor"] != actor or type(read["resource_key"]) is not type(key) or read["resource_key"] != key:
        return "wrong_resource"
    if type(read["revision"]) is not int or read["revision"] != revision:
        return "wrong_revision"
    if not _natural(read["count"]):
        return "invalid_count"
    return None


def freeze(plan):
    """Return a read-only checker bound to this assignment and expectation."""
    if not isinstance(plan, dict) or not _PLAN <= plan.keys() or plan.keys() - _PLAN - {"changes"}:
        raise ValueError("invalid outcome plan")
    if not isinstance(plan["assignment"], dict) or plan["assignment"].keys() != set(FIELDS):
        raise ValueError("expected the suite assignment identity")
    assignment = dict(plan["assignment"])
    validate_record(dict(assignment, status="inconclusive"))
    if contains_credential_literal(assignment):
        raise ValueError("credential-like assignment identifier")
    assertion = identifier(plan["ui_assertion"])
    source, cache = identifier(plan["observer"]), identifier(plan["ui_source"])
    actor = identifier(plan["actor"])
    key = resource_key(plan["resource_key"])
    revision, count = plan["expected_revision"], plan["expected_count"]
    if not _natural(revision) or not _natural(count):
        raise ValueError("expected non-negative revision and count")
    compare = forbidden_changes.freeze(plan["changes"]) if "changes" in plan else None
    digest = sha(encode(plan))

    def check(receipt, observation=None):
        if not isinstance(receipt, dict) or not belongs(assignment, receipt):
            raise ValueError("receipt does not belong to the assigned attempt")
        validate_record(receipt)
        runner = receipt["status"]
        ui = next((a["status"] for a in receipt.get("assertions", []) if a["id"] == assertion),
                  "inconclusive")
        reason = _reason(observation, assignment, source, cache, actor, key, revision)
        rows = None if reason else observation["count"]
        persistence = "inconclusive" if reason else ("passed" if rows == count else "failed")
        report = {"schema": 1, "assignment": dict(assignment), "plan_sha256": digest,
                  "runner": runner, "ui": ui, "persistence": persistence, "matching_rows": rows,
                  "expected_revision": revision, "expected_count": count,
                  "reason": reason, "live_execution": "not_performed"}
        statuses = [runner, ui, persistence]
        if compare is not None:
            changes = compare(None if reason else observation.get("after"))
            report["changes"] = changes
            statuses.append(changes["outcome"])
        report["outcome"] = ("failed" if "failed" in statuses else
                             "passed" if all(s == "passed" for s in statuses) else "inconclusive")
        return report

    return check


def evaluate(request: dict) -> dict:
    required = {"schema", "plan", "receipt"}
    if (not isinstance(request, dict) or not required <= request.keys()
            or request.keys() - required - {"observation"}
            or type(request["schema"]) is not int or request["schema"] != 1):
        raise ValueError("expected schema-1 outcome request")
    return freeze(request["plan"])(request["receipt"], request.get("observation"))
