"""Strict, platform-neutral UI flow definitions.

The flow parser is intentionally independent of a backend.  It validates a
small JSON-compatible contract and returns immutable values that recorders can
consume without dispatching an action or writing evidence.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping


class FlowError(ValueError):
    """A flow is malformed or cannot be resolved for a platform."""


PLATFORMS = frozenset({"ios", "android"})
CAPABILITIES = frozenset({"ui.tree", "ui.tap", "ui.text", "ui.screenshot"})
ALLOWED_OVERRIDE_KEYS = frozenset({"target", "value", "equals", "direction", "timeout_ms"})
DEFAULT_TIMEOUT_MS = 15_000
MAX_TIMEOUT_MS = 120_000
MAX_TEXT_LENGTH = 1_024
MAX_SELECTOR_LENGTH = 256
MAX_ID_LENGTH = 128
MAX_CASE_ID_LENGTH = 128
MAX_STEPS = 256

_CASE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_STEP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_SELECTOR_KEYS = frozenset({"testId", "text"})
_DIRECTIONS = frozenset({"up", "down", "left", "right"})

# These are the operations shared by the recorder and offline replay.  The
# two assertion operations deliberately remain separate: an absent assertion
# is not interchangeable with a visible assertion in a result manifest.
_OP_CAPABILITY = {
    "tap": "ui.tap",
    "swipe": "ui.tap",
    "assert_visible": "ui.tree",
    "assert_absent": "ui.tree",
    "assert_text": "ui.tree",
    "assert_state": "ui.tree",
    "text": "ui.text",
    "screenshot": "ui.screenshot",
}
_TARGET_OPERATIONS = frozenset(
    {"tap", "swipe", "assert_visible", "assert_absent", "assert_text", "assert_state", "text"}
)
_FIELD_NAMES = frozenset({"target", "value", "equals", "direction", "timeout_ms", "name"})


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        # FlowSpec owns a deep copy of caller input.  The public immutable
        # boundary is the FlowSpec.steps tuple; plain dictionaries keep the
        # canonical fields JSON-compatible for recorder handoff.
        return {key: _freeze(item) for key, item in value.items()}
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


@dataclass(frozen=True)
class FlowStep:
    """One immutable flow action/assertion and its platform overrides."""

    id: str
    op: str
    fields: Mapping[str, Any] = field(default_factory=dict)
    platforms: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    @property
    def target(self) -> Mapping[str, str] | None:
        """Return the selector, if this operation has one, without a setter."""

        value = self.fields.get("target")
        return value if isinstance(value, Mapping) else None

    @property
    def timeout_ms(self) -> int:
        value = self.fields.get("timeout_ms", DEFAULT_TIMEOUT_MS)
        return int(value)


@dataclass(frozen=True)
class FlowSpec:
    case_id: str
    requires: tuple[str, ...]
    steps: tuple[FlowStep, ...]


def _bounded_text(value: Any, name: str, *, allow_empty: bool = False, credential_safe: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()) or len(value) > MAX_TEXT_LENGTH:
        raise FlowError(f"{name} must be a non-empty bounded string")
    if credential_safe and _looks_like_credential(value):
        raise FlowError(f"credential-like {name} is not allowed in a flow")
    return value


def _looks_like_credential(value: str) -> bool:
    # Text payloads are the only values sent to an app.  Selector names such
    # as ``passwordInput`` are safe and never reach this check.
    return bool(re.search(
        r"(?i)(?:password|passwd|secret|token|bearer|authorization|api[-_ ]?key)"
        r"(?:\s*[:=]|\s+\S)", value))


def _selector(value: Any) -> dict[str, str]:
    if not isinstance(value, Mapping) or len(value) != 1:
        raise FlowError("selector must contain exactly one selector field")
    key, selected = next(iter(value.items()))
    if key not in _SELECTOR_KEYS:
        raise FlowError("selector field is not supported; coordinates are not allowed")
    if not isinstance(selected, str) or not selected.strip() or len(selected) > MAX_SELECTOR_LENGTH:
        raise FlowError("selector value must be a non-empty bounded string")
    return {key: selected}


def _timeout(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= MAX_TIMEOUT_MS:
        raise FlowError(f"timeout_ms must be an integer in 1..{MAX_TIMEOUT_MS}")
    return value


def _validate_override(value: Any, *, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise FlowError(f"{where} override must be an object")
    unknown = set(value) - ALLOWED_OVERRIDE_KEYS
    if unknown:
        raise FlowError(f"platform override contains a forbidden field: {sorted(unknown)[0]}")
    result: dict[str, Any] = {}
    for key, item in value.items():
        if key == "target":
            result[key] = _selector(item)
        elif key in {"value", "equals"}:
            result[key] = _bounded_text(item, key, credential_safe=key == "value")
        elif key == "direction":
            if not isinstance(item, str) or item not in _DIRECTIONS:
                raise FlowError("direction must be up, down, left, or right")
            result[key] = item
        elif key == "timeout_ms":
            result[key] = _timeout(item)
    return result


def validate_step_fields(step_id: str, op: str, fields: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and return canonical fields for a known operation."""

    if op not in _OP_CAPABILITY:
        raise FlowError(f"unknown operation {op!r}")
    if not isinstance(fields, Mapping):
        raise FlowError(f"step {step_id!r} fields must be an object")
    unknown = set(fields) - _FIELD_NAMES
    if unknown:
        raise FlowError(f"step {step_id!r} contains an unknown field {sorted(unknown)[0]!r}")
    result: dict[str, Any] = {}
    for key, value in fields.items():
        if key == "target":
            result[key] = _selector(value)
        elif key in {"value", "equals"}:
            result[key] = _bounded_text(value, key, credential_safe=key == "value")
        elif key == "direction":
            if not isinstance(value, str) or value not in _DIRECTIONS:
                raise FlowError("direction must be up, down, left, or right")
            result[key] = value
        elif key == "timeout_ms":
            result[key] = _timeout(value)
        elif key == "name":
            result[key] = _bounded_text(value, "name", credential_safe=False)

    if op in _TARGET_OPERATIONS and "target" not in result:
        raise FlowError(f"operation {op!r} requires a selector target")
    if op == "text" and "value" not in result:
        raise FlowError("text operation requires a value")
    if op == "text" and isinstance(result.get("target"), Mapping):
        selector_text = " ".join(str(item) for item in result["target"].values())
        if re.search(r"(?i)(password|passwd|secret|token|authorization)", selector_text):
            raise FlowError("credential target cannot receive a text payload")
    if op in {"assert_text", "assert_state"} and "equals" not in result:
        raise FlowError(f"operation {op!r} requires equals")
    if op == "swipe" and "direction" not in result:
        raise FlowError("swipe operation requires direction")
    if op == "screenshot" and "target" in result:
        raise FlowError("screenshot does not accept a selector target")
    if op != "screenshot" and "name" in result:
        raise FlowError(f"operation {op!r} does not accept name")
    return result


def _step(value: Any, requires: tuple[str, ...], seen: set[str]) -> FlowStep:
    if not isinstance(value, dict):
        raise FlowError("each step must be an object")
    allowed = frozenset({"id", "op", *_FIELD_NAMES, "platforms"})
    unknown = set(value) - allowed
    if unknown:
        raise FlowError(f"step contains an unknown field {sorted(unknown)[0]!r}")
    step_id = value.get("id")
    op = value.get("op")
    if not isinstance(step_id, str) or not _STEP_ID.fullmatch(step_id) or len(step_id) > MAX_ID_LENGTH:
        raise FlowError("step id must be a bounded identifier")
    if step_id in seen:
        raise FlowError(f"duplicate step id {step_id!r}")
    seen.add(step_id)
    if not isinstance(op, str) or op not in _OP_CAPABILITY:
        raise FlowError(f"unknown operation {op!r}")
    capability = _OP_CAPABILITY[op]
    if capability not in requires:
        raise FlowError(f"missing capability {capability!r} for operation {op!r}")
    fields = validate_step_fields(step_id, op, {key: value[key] for key in _FIELD_NAMES if key in value})
    raw_platforms = value.get("platforms", {})
    if not isinstance(raw_platforms, dict):
        raise FlowError("platforms must be an object")
    platforms: dict[str, Mapping[str, Any]] = {}
    for platform, override in raw_platforms.items():
        if platform not in PLATFORMS:
            raise FlowError(f"unknown platform {platform!r}")
        platforms[platform] = _freeze(_validate_override(override, where=platform))
        # Applying the override here catches a target/value incompatible with
        # the operation before a recorder ever sees the flow.
        validate_step_fields(step_id, op, {**fields, **dict(platforms[platform])})
    return FlowStep(step_id, op, _freeze(fields), platforms)


def parse_flow(value: dict[str, Any]) -> FlowSpec:
    """Parse one schema-1 flow object into immutable canonical values."""

    if not isinstance(value, dict):
        raise FlowError("flow must be an object")
    allowed = frozenset({"schema", "case_id", "requires", "steps"})
    unknown = set(value) - allowed
    if unknown:
        raise FlowError(f"flow contains an unknown field {sorted(unknown)[0]!r}")
    if value.get("schema") != 1:
        raise FlowError("schema must be 1")
    case_id = value.get("case_id")
    if not isinstance(case_id, str) or not _CASE_ID.fullmatch(case_id) or len(case_id) > MAX_CASE_ID_LENGTH:
        raise FlowError("case_id must be a bounded identifier")
    requires_value = value.get("requires")
    if not isinstance(requires_value, list) or not requires_value:
        raise FlowError("requires must be a non-empty list")
    requires: list[str] = []
    for capability in requires_value:
        if not isinstance(capability, str) or capability not in CAPABILITIES:
            raise FlowError(f"unknown capability {capability!r}")
        if capability in requires:
            raise FlowError(f"duplicate capability {capability!r}")
        requires.append(capability)
    steps_value = value.get("steps")
    if not isinstance(steps_value, list) or not steps_value:
        raise FlowError("steps must be a non-empty list")
    if len(steps_value) > MAX_STEPS:
        raise FlowError(f"steps exceeds the limit of {MAX_STEPS}")
    seen: set[str] = set()
    steps = tuple(_step(item, tuple(requires), seen) for item in steps_value)
    return FlowSpec(case_id, tuple(requires), steps)


def resolve_flow(flow: FlowSpec, platform: str) -> FlowSpec:
    """Apply one platform's allowlisted field overrides without side effects."""

    if platform not in PLATFORMS:
        raise FlowError(f"unknown platform {platform!r}")
    if not isinstance(flow, FlowSpec):
        if isinstance(flow, dict):
            flow = parse_flow(flow)
        else:
            raise FlowError("flow must be a FlowSpec")
    resolved: list[FlowStep] = []
    for step in flow.steps:
        override = step.platforms.get(platform, {})
        if any(key not in ALLOWED_OVERRIDE_KEYS for key in override):
            raise FlowError("platform override contains a forbidden field")
        fields = validate_step_fields(step.id, step.op, {**dict(step.fields), **dict(override)})
        resolved.append(replace(step, fields=_freeze(fields)))
    return replace(flow, steps=tuple(resolved))


def _profile(case_id: str, steps: list[dict[str, Any]]) -> FlowSpec:
    return parse_flow({"schema": 1, "case_id": case_id, "requires": ["ui.tree", "ui.tap"], "steps": steps})


PROFILE_BUNDLES = {
    "profile.housegains.signed_out": "com.housegains.app.dev",
    "profile.mychampions.signed_out": "com.edufelip.mychampions.dev",
    "profile.comradia.signed_out": "com.edufelip.comradia.dev",
    "profile.easypolitics.signed_out": "com.edufelip.easypolitics.dev",
}


SIGNED_OUT_PROFILES = (
    _profile(
        "profile.housegains.signed_out",
        [
            {"id": "theme-choose.sticker", "op": "assert_visible", "target": {"testId": "theme-choose.sticker"}},
            {"id": "housegains.auth.choose_sticker", "op": "tap", "target": {"testId": "theme-choose.sticker"}},
            {"id": "housegains.auth.email", "op": "assert_visible", "target": {"testId": "housegains.auth.email"}},
            {"id": "housegains.auth.open_forgot", "op": "tap", "target": {"testId": "housegains.auth.forgot"}},
            {"id": "housegains.auth.back", "op": "assert_visible", "target": {"testId": "housegains.auth.back"}},
            {"id": "housegains.auth.return", "op": "tap", "target": {"testId": "housegains.auth.back"}},
            {"id": "housegains.auth.password", "op": "assert_visible", "target": {"testId": "housegains.auth.password"}},
        ],
    ),
    _profile(
        "profile.mychampions.signed_out",
        [
            {"id": "auth.signIn.emailInput", "op": "assert_visible", "target": {"testId": "auth.signIn.emailInput"}},
            {"id": "auth.signIn.open_forgot", "op": "tap", "target": {"testId": "auth.signIn.forgotPasswordLink"}},
            {"id": "auth.forgotPassword.emailInput", "op": "assert_visible", "target": {"testId": "auth.forgotPassword.emailInput"}},
            {"id": "auth.forgotPassword.return", "op": "tap", "target": {"testId": "auth.forgotPassword.backToSignInButton"}},
            {"id": "auth.signIn.passwordInput", "op": "assert_visible", "target": {"testId": "auth.signIn.passwordInput"}},
        ],
    ),
    _profile(
        "profile.comradia.signed_out",
        [
            {"id": "welcome.initial", "op": "assert_visible", "target": {"testId": "welcome-cta-start"}},
            {"id": "welcome-cta-login", "op": "tap", "target": {"testId": "welcome-cta-login"}},
            {"id": "register-phone-input", "op": "assert_visible", "target": {"testId": "register-phone-input"}},
            {"id": "register-back", "op": "tap", "target": {"testId": "register-back"}},
            {"id": "welcome-cta-start", "op": "assert_visible", "target": {"testId": "welcome-cta-start"}},
        ],
    ),
    _profile(
        "profile.easypolitics.signed_out",
        [
            {"id": "nav-metodologia", "op": "assert_visible", "target": {"testId": "nav-metodologia"}},
            {"id": "nav-metodologia.open", "op": "tap", "target": {"testId": "nav-metodologia"}},
            {"id": "budget-stage-methodology", "op": "assert_visible", "target": {"testId": "budget-stage-initial"}},
            {"id": "nav-sources", "op": "tap", "target": {"testId": "nav-sources"}},
            {"id": "sheet-close", "op": "tap", "target": {"testId": "sheet-close"}},
            {"id": "budget-stage-initial", "op": "assert_visible", "target": {"testId": "budget-stage-initial"}},
        ],
    ),
)


def _json_blocks(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    blocks: list[dict[str, Any]] = []
    marker = "```json"
    start = 0
    while True:
        opening = text.find(marker, start)
        if opening < 0:
            break
        body_start = opening + len(marker)
        body_end = text.find("```", body_start)
        if body_end < 0:
            raise FlowError("unterminated JSON flow block")
        try:
            value = json.loads(text[body_start:body_end])
        except json.JSONDecodeError as exc:
            raise FlowError(f"malformed JSON flow block: {exc.msg}") from exc
        if not isinstance(value, dict):
            raise FlowError("JSON flow block must be an object")
        blocks.append(value)
        start = body_end + 3
    if not blocks:
        raise FlowError("no JSON flow blocks found")
    return blocks


def _check(path: Path) -> int:
    for raw in _json_blocks(path):
        flow = parse_flow(raw)
        for platform in ("ios", "android"):
            resolved = resolve_flow(flow, platform)
            print(f"{platform} {resolved.case_id} {len(resolved.steps)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="validate and resolve normalized flow definitions")
    parser.add_argument("--check", type=Path, metavar="DOCS", help="check JSON flow blocks in a Markdown file")
    args = parser.parse_args(argv)
    if args.check is None:
        parser.error("--check is required")
    return _check(args.check)


if __name__ == "__main__":
    raise SystemExit(main())

