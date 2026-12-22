"""Compare approved business fields on two isolated runs of a frozen tap flow."""

from __future__ import annotations

from copy import deepcopy

from ..flow_spec import parse_flow
from ..frontier import identifier
from ..suite_io import encode, sha
from .contracts import SHA256_RE
from .detour_fixture import Fixture
from .replay import contains_credential_literal


def _walks(request):
    flow, detour = request["flow"], request["detour"]
    if (not isinstance(flow, dict) or type(flow.get("schema")) is not int
            or not isinstance(detour, list) or len(detour) != 2):
        raise ValueError("expected a flow and an open/close pair")
    base = parse_flow(flow)
    ids = [step.id for step in base.steps]
    index = ids.index(identifier(request["insert_after"])) + 1
    steps = flow["steps"]
    variant = parse_flow(dict(flow, steps=steps[:index] + detour + steps[index:]))
    taps = []
    for step in variant.steps:
        if (step.op != "tap" or step.platforms or set(step.target) != {"testId"}
                or set(step.fields) != {"target"}):
            raise ValueError("detour checks require platform-neutral testId taps")
        taps.append((step.id, identifier(step.target["testId"])))
    return base.case_id, taps[:index], taps[index:index + 2], taps[index + 2:]


def _snapshot(guest):
    state = deepcopy(guest.snapshot())
    if (not isinstance(state, dict) or not isinstance(state.get("fields"), dict)
            or type(state.get("seed")) is not int or not isinstance(state.get("dataset_sha256"), str)
            or not SHA256_RE.fullmatch(state["dataset_sha256"])):
        raise ValueError("invalid branch observation")
    identifier(state.get("screen"))
    return state


def _run(guest, steps, log):
    for action_id, key in steps:
        guest.tap(key)
        log.append(action_id)
    return _snapshot(guest)


def evaluate(request: dict, *, fork=Fixture) -> dict:
    """The trusted offline factory must create fresh branches from the supplied seed."""
    keys = {"schema", "seed", "fixture", "flow", "insert_after", "detour", "approved_invariants", "invariant"}
    if (not isinstance(request, dict) or request.keys() != keys
            or type(request["schema"]) is not int or request["schema"] != 1
            or type(request["seed"]) is not int or not isinstance(request["approved_invariants"], dict)):
        raise ValueError("expected a schema-1 detour scenario")
    invariant = identifier(request["invariant"])
    approved = request["approved_invariants"].get(invariant)
    if not isinstance(approved, list):
        raise ValueError("unknown or malformed invariant")
    fields = [identifier(name) for name in approved]
    if not fields or len(fields) != len(set(fields)):
        raise ValueError("expected distinct comparison fields")
    if contains_credential_literal([request["flow"], request["detour"], invariant, fields]):
        raise ValueError("credential-like detour identifier")
    case, prefix, detour, suffix = _walks(request)
    seed = request["seed"]
    report = {"schema": 1, "case_id": case, "seed": seed, "invariant": invariant, "compared_fields": fields,
              "insert_after": prefix[-1][0], "inserted": deepcopy(request["detour"]),
              "scenario_sha256": sha(encode(request)), "baseline": [], "variant": [],
              "first_difference": None, "differences": None, "live_execution": "not_performed"}

    def incomparable(reason):
        return dict(report, outcome="inconclusive", reason=reason)

    left, right = (fork(deepcopy(request["fixture"]), seed) for _ in range(2))
    if left is right or any(getattr(g, "offline_only", False) is not True for g in (left, right)):
        raise ValueError("expected two independent offline fixtures")
    initial = _snapshot(left)
    if initial["seed"] != seed or encode(initial) != encode(_snapshot(right)):
        return incomparable("different_start")
    report["dataset_sha256"] = initial["dataset_sha256"]

    def drifted(*states):
        return any(s["dataset_sha256"] != initial["dataset_sha256"] or s["seed"] != seed for s in states)

    before = _run(left, prefix, report["baseline"])
    branch = _run(right, prefix, report["variant"])
    if drifted(before, branch):
        return incomparable("dataset_changed")
    if encode(before) != encode(branch):
        return incomparable("different_prefix")
    panel = identifier(right.read_only_panel(detour[0][1], detour[1][1]))
    if panel == branch["screen"]:
        raise ValueError("detour must leave the current screen")
    opened = _run(right, detour[:1], report["variant"])
    if opened["screen"] != panel:
        return incomparable("panel_not_observed")
    returned = _run(right, detour[1:], report["variant"])
    if returned["screen"] != before["screen"]:
        return incomparable("wrong_return_screen")
    if drifted(opened, returned):
        return incomparable("dataset_changed")
    base = _run(left, suffix, report["baseline"])
    variant = _run(right, suffix, report["variant"])
    if drifted(base, variant):
        return incomparable("dataset_changed")
    if base["screen"] != variant["screen"]:
        return incomparable("different_final_screen")
    if any(k not in s["fields"] for s in (base, variant) for k in fields):
        return incomparable("missing_field")
    differences = [k for k in fields if encode(base["fields"][k]) != encode(variant["fields"][k])]
    return dict(report, outcome="failed" if differences else "passed", differences=differences,
                first_difference=differences[0] if differences else None)
