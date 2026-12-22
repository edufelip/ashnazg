"""Compare two independently verified runs while preserving the first divergence.

The comparator is deliberately conservative: a paired run may describe a
candidate, but only a fully identified comparison can promote a route.  A
candidate pass that disagrees with its reference is suspended immediately and
kept visible in the result.
"""
import argparse
import json
from pathlib import Path

from .suite_evidence import check_manifest, verify
from .suite_io import read
from .suite_plan import MAX_MANIFEST


_OPTIONAL_CONTROLS = (
    "comparison_id",
    "workload_digest",
    "app_package",
    "app_sha256",
    "bundle_sha256",
    "mock_responses_sha256",
    "seed",
    "initial_state",
    "locale",
    "orientation",
    "timeout_policy",
    "expected_predicates",
    "os",
    "runtime_version",
    "graphics",
    "host_arch",
    "renderer",
)


def decide(fast, reference, matched):
    if matched is not True:
        return "unmatched"
    fast = _status(fast)
    reference = _status(reference)
    if fast == "passed" and reference == "failed":
        return "suspend"
    if reference != "passed":
        return "investigate"
    return "candidate" if fast == "passed" else "reference_only"


def _controls(manifest):
    inputs = {k: v for k, v in manifest["inputs"].items() if k not in ("backend", "mode")}
    controls = {key: manifest[key] for key in ("strategy", "platform", "entries", "cases")} | {"inputs": inputs}
    # These fields are optional for old manifests.  If a newer manifest emits
    # one, both arms must emit the same value; silently comparing a richer arm
    # with an older arm would create a false promotion.
    for key in _OPTIONAL_CONTROLS:
        if key in manifest:
            controls[key] = manifest[key]
        elif key in manifest.get("inputs", {}):
            controls[f"inputs.{key}"] = manifest["inputs"][key]
    return controls


def _status(value):
    """Read a terminal status from either the old string or receipt mapping."""

    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        status = value.get("status")
        return status if isinstance(status, str) else "inconclusive"
    return "inconclusive"


def _assertion_decisions(fast_value, reference_value):
    """Return assertion-level decisions when both receipts expose them."""

    if not isinstance(fast_value, dict) or not isinstance(reference_value, dict):
        return {}
    fast_assertions = fast_value.get("assertions")
    reference_assertions = reference_value.get("assertions")
    if not isinstance(fast_assertions, dict) or not isinstance(reference_assertions, dict):
        return {}
    if set(fast_assertions) != set(reference_assertions):
        return {"__identity__": "unmatched"}
    return {
        assertion: decide(
            _status(fast_assertions[assertion]),
            _status(reference_assertions[assertion]),
            True,
        )
        for assertion in fast_assertions
    }


def can_promote(result):
    """Whether a comparison result is eligible for automatic promotion.

    A legacy result can still be useful diagnostically, but promotion requires
    an explicit comparison identity and a candidate decision with no hidden
    assertion mismatch.
    """

    return bool(
        isinstance(result, dict)
        and result.get("decision") == "candidate"
        and result.get("promotion_eligible") is True
        and result.get("suspended") is not True
    )


def compare(fast_manifest, fast, reference_manifest, reference):
    inputs = fast_manifest["inputs"]
    matched = (_controls(fast_manifest) == _controls(reference_manifest)
               and all(inputs.get(f) for f in ("agent", "fixture", "profile"))
               and fast["cases"].keys() == reference["cases"].keys()
               and bool(reference["cases"]))
    if not matched:
        return {"decision": "unmatched", "cases": {}, "promotion_eligible": False,
                "suspended": False, "reason": "controls_or_case_identity_mismatch"}
    decisions = {
        k: decide(_status(fast["cases"][k]), _status(ref), True)
        for k, ref in reference["cases"].items()
    }
    assertion_decisions = {
        k: _assertion_decisions(fast["cases"][k], reference["cases"][k])
        for k in reference["cases"]
        if isinstance(fast["cases"][k], dict) and isinstance(reference["cases"][k], dict)
    }
    overall = decide(_status(fast["status"]), _status(reference["status"]), True)
    all_decisions = [overall, *decisions.values()]
    all_decisions.extend(value for group in assertion_decisions.values() for value in group.values())
    order = ("suspend", "unmatched", "investigate", "reference_only", "candidate")
    decision = min(all_decisions, key=order.index)
    first_divergence = next(
        (k for k in decisions if _status(fast["cases"][k]) != _status(reference["cases"][k])),
        None,
    )
    if first_divergence is None:
        first_divergence = next(
            (
                f"{case}.{assertion}"
                for case, group in assertion_decisions.items()
                for assertion, value in group.items()
                if value != "candidate"
            ),
            None,
        )
    comparison_id = fast_manifest.get("comparison_id", fast_manifest.get("inputs", {}).get("comparison_id"))
    # The old manifest format remains comparable, but is diagnostic-only.  A
    # versioned pair must carry an explicit comparison_id before promotion.
    promotion_eligible = bool(comparison_id) and decision == "candidate"
    suspended = decision == "suspend"
    return {
        "decision": decision,
        "cases": decisions,
        "assertions": assertion_decisions,
        "first_divergence": first_divergence,
        "comparison_id": comparison_id,
        "promotion_eligible": promotion_eligible,
        "suspended": suspended,
        "reason": "reference_disagreement" if suspended else None,
    }


def load(args):
    path, run_id, digest = args
    manifest = check_manifest(read(Path(path) / "manifest.json", MAX_MANIFEST), digest)
    if manifest["run_id"] != run_id:
        raise ValueError("unexpected run")
    return manifest, verify(path, run_id, digest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for role in ("fast", "reference"):
        parser.add_argument("--" + role, required=True, nargs=3, metavar=("DIR", "RUN_ID", "DIGEST"))
    args = parser.parse_args()
    try:
        if args.fast[1] == args.reference[1]:
            raise ValueError("same run")
        result = compare(*load(args.fast), *load(args.reference))
    except (ValueError, TypeError, KeyError, AttributeError, OSError):
        result = {"decision": "unmatched", "cases": {}}
    print(json.dumps(result))
    return 0 if can_promote(result) else 2


if __name__ == "__main__":
    raise SystemExit(main())
