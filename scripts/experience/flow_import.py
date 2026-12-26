"""Import a small literal subset of foreign UI flows, or say exactly what is lost (O06).

``evaluate(request)`` reads flow text as data. It never runs, resolves or includes
anything. One rule decides every mapping: the imported step must not be able to pass
where the source step would have failed. A stricter step is allowed and listed as a
difference. Anything else is a loss, and one loss withholds the whole flow.

The Maestro rules follow its documentation and the source at the pinned version. The
agent-device rules follow its documentation and the ``.ad`` parser at the pinned version.
"""

from __future__ import annotations

import json
import re
import unicodedata
from json.decoder import scanstring
from pathlib import Path
from typing import Any

from scripts.flow_spec import _OP_CAPABILITY, FlowError, parse_flow, resolve_flow
from scripts.suite_io import encode, persist, read, sha

from .contracts import SCHEMA_VERSION, identifier
from .duplicate_fetch import _TOKEN_PREFIX_RE
from .credential_text import shows_credential
from .replay import contains_credential_literal

SOURCE_VERSIONS = {"maestro-yaml": "2.14.0", "agent-device-ad": "0.22.13"}
MAX_SOURCE_BYTES = 256 * 1024
MAX_LINES = 4096

# Maestro documents 7 seconds for both assertions. Its source starts from 17 seconds and
# subtracts the time since the last interaction. The shorter documented bound is used.
ASSERT_MS = 7_000
# The element lookup before a Maestro tap. Only the source states this value.
TAP_MS = 17_000

ABSENCE = "absence_is_weaker"
DIFFERENCES = {
    "exact_match": "The source also accepts other letter case, and may accept several matches or an ID behind a "
                   "package prefix. The flow needs one element with exactly this value.",
    ABSENCE: "The source also fails when only the letter case differs, when the ID sits behind a package prefix, "
             "(Maestro) when the text is only a hint, an accessibility text or an error text, or (agent-device) when "
             "the element is hidden or off screen. The flow looks only for the exact value on screen, so it can pass "
             "where the source fails.",
    "tap_wait": "The source waits for the target before it taps. The step carries that wait as timeout_ms. A runner "
                "that taps at once reports a missing target instead of waiting.",
    "no_tap_wait": "The source does not wait for the target. The step carries 1 ms, the smallest timeout_ms.",
    "prefixed_id": "The Android agent also finds this bare ID behind a package prefix when it taps. The source does not.",
    "visible_not_present": "The source accepts a covered or off-screen element. The flow needs a visible one.",
    "typing_without_tap": "The tap and the typing become one text step, which adds the text without a separate tap.",
}
REASONS = {
    ABSENCE: "This check would be weaker in the flow. Accept absence_is_weaker to import it anyway.",
    "combined_selector": "A flow step cannot select by ID and text together here.",
    "control_character": "The value contains a control, invisible or invalid character.",
    "credential_like_value": "The step looks like it types or shows a credential.",
    "flow_contract": "The step or flow does not satisfy the flow format limits.",
    "hidden_line_break": "The line holds a character that YAML reads as a line break and an editor may not show. "
                         "A step can hide behind it.",
    "interpolation": "The value is computed when the source runs.",
    "invalid_app_id": "appId must be one literal application ID.",
    "missing_app_id": "The source names no literal appId.",
    "missing_header": "The source has no configuration section that ends with ---.",
    "multiple_documents": "Only one --- after the configuration section is supported.",
    "no_known_target": "Text is typed into whatever has focus. Only a literal tapOn directly before it names the field.",
    "no_steps": "The source contains no steps.",
    "recorded_target_guard": "The recorded element identity guard cannot be kept.",
    "regex_selector": "The source reads this selector as a regular expression, not as this literal text.",
    "script_directive": "Variables, platform, timeout and retry settings cannot be kept.",
    "script_syntax": "The line is outside the supported script syntax.",
    "unexpected_text": "The line does not belong to a step.",
    "unsupported_command": "There is no flow step with the same meaning.",
    "unsupported_header": "This configuration has no equivalent in a flow.",
    "unsupported_option": "This option changes how the step behaves and has no equivalent.",
    "unsupported_path": "Only a plain screenshot name is supported.",
    "unsupported_selector": "Only one literal id= selector without spaces is supported.",
    "unsupported_wait": "Only a wait for one id= selector with its own timeout can be kept.",
    "unverified_version": "The meaning of this source version was not checked.",
    "yaml_alias": "YAML aliases are not supported.",
    "yaml_ambiguous_scalar": "YAML reads this unquoted value as a number, date, boolean or null. Quote it.",
    "yaml_anchor": "YAML anchors are not supported.",
    "yaml_block_scalar": "YAML block scalars are not supported.",
    "yaml_duplicate_key": "The same key appears twice.",
    "yaml_flow_collection": "YAML flow collections are not supported.",
    "yaml_nested_value": "A nested or empty value is not supported here.",
    "yaml_syntax": "The text is outside the supported YAML subset.",
    "yaml_tag": "YAML tags are not supported.",
}

_KEYS = {"schema", "format", "version", "case_id", "source", "accept"}
_APP_ID = re.compile(r"[A-Za-z0-9_.-]+")
_PLAIN_INDICATORS = {"&": "yaml_anchor", "*": "yaml_alias", "!": "yaml_tag", "|": "yaml_block_scalar",
                     ">": "yaml_block_scalar", "{": "yaml_flow_collection", "[": "yaml_flow_collection",
                     **dict.fromkeys("%@`]},?:-#", "yaml_syntax")}
_NOT_A_STRING = re.compile(
    r"(?i:~|null|true|false|yes|no|on|off|y|n|=|<<|[-+]?\.(?:inf|nan))"
    r"|[-+]?\.?[0-9][0-9a-fA-FxXoOTZ_.,:+ -]*")
# A dot between two word characters also matches itself, so the literal reading is only stricter.
_REGEX = re.compile(r"[\\^$|?*+()\[\]{}]|(?<![\w-])\.|\.(?![\w-])")
_HIDDEN_BREAK = re.compile("[\r\x85\u2028\u2029]")
_NOT_YAML = re.compile("[^\t\x20-\x7e\xa0-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_ID_SELECTOR = re.compile(r"""id=(?:"([^\s"'\\|]+)"|'([^\s"'\\|]+)'|([^\s"'\\|=]+))""")
_SCRIPT_TOKEN = re.compile(r"""'([^'\\]*)'|([^\s"'\\]+(?:"[^\s"'\\]*")?)""")
# "secretary" and "tokenizer" are ordinary words. "secretKey" is not.
_CREDENTIAL_WORD = re.compile(
    r"(?i)pass(?:word|wd|code|phrase)|pwd|(?:secret|token)(?:s|(?-i:(?![a-z])))|authoriz|credential"
    r"|(?:access|api|private|signing)[-_ ]?key|(?<![a-z])(?:pin|otp|cvv)(?![a-z])")
# As the name of a field these are clear. In a typed text such as "Buy a bus pass" they are not.
_WORD_END = r"(?-i:(?![a-z])(?!(?<=[A-Z])[A-Z](?![a-z])))"  # "mfaInput" and "MFAInput", but not "NEWPASSENGER"
_FIELD = (r"(?:(?:(?<![a-z])(?:pass|auth|pin|otp)|Pass|Auth|Pin|Otp|Mfa|Totp)(?![a-z])"
          r"|(?<![A-Z])(?:PASS|AUTH|PIN|OTP|MFA|TOTP)(?![A-Z](?![a-z]))"
          # Joined, as in "userpin" and "pinfield". "Shipping" and "compass" are ordinary words.
          r"|(?i:cvv|cvc|(?:pin|otp|pass)code|(?<![a-z])(?:(?:mfa|totp|2fa)" + _WORD_END +
          r"|(?:pin|otp|pass|mfa|totp|2fa)(?:box|digit|entry|field|input|number|pad|text|value|view)"
          r"|(?:account|app|atm|card|change|confirm|create|current|device|edt|email|enter|input|login|m|my|new|old|phone|repeat|reset|set|sim|sms"
          r"|txt|unlock|user|verify|wallet)"
          r"(?:pin|otp|pass)" + _WORD_END + ")"
          r"|(?:2fa|access|activation|auth(?:entication|enticator)?|backup|confirm(?:ation)?|digit|email|login|mfa|one[-_ ]?time|recovery"
          r"|(?<!p)reset|security|sign[-_ ]?in|sms|temporary|(?:2|two)[-_ ]?(?:factor|step)|unlock|validation|verification|verify)[-_ ]?code))")
_SECRET_FIELD = re.compile(_FIELD)
# The same as the name of a value: pinCode: "4821", ?userPin=4821, output["pin"] = "4821", setPin("4821") and --pin 4821
_SECRET_VALUE = re.compile(rf"{_FIELD}[\w.-]{{0,64}}[\"']?\]?\s{{0,8}}[:=(]|(?<![\w-])--?[\w-]{{0,64}}{_FIELD}[\w-]{{0,64}}\s")
_WAIT_TIMEOUT = re.compile(r"(?<=\S)\s+\d{1,9}\s*$")  # In "wait id=password 5000" it is not the password.
_TYPING = {"inputText", "pasteText", "setClipboard", "type", "fill"}
_TYPED = re.compile(rf"(?i)(?<![a-z])(?:{'|'.join(sorted(_TYPING))})(?![a-z])")
_FOCUSING = re.compile(r"(?i)tap|press(?!_?key)|click|focus|find|fill")
# These commands name a control or a text on the screen. Every other command can carry a value.
_NAMING = {"tapOn", "doubleTapOn", "longPressOn", "assertVisible", "assertNotVisible", "scrollUntilVisible",
           "extendedWaitUntil", "copyTextFrom", "takeScreenshot", "press", "click", "wait", "is", "get", "screenshot"}


class _Loss(Exception):
    def __init__(self, reason: str, option: str | None = None):
        super().__init__(reason)
        self.reason, self.option = reason, option


def _clean(value: str) -> str:
    """Refuse characters that a reader cannot see or a flow cannot store."""
    if any(unicodedata.category(char) in {"Cc", "Cs", "Zl", "Zp"} or char in "\u200e\u200f\u061c"
           or "\u202a" <= char <= "\u202e" or "\u2066" <= char <= "\u2069" for char in value):
        raise _Loss("control_character")
    return value


# --- YAML subset -----------------------------------------------------------

def _scalar(text: str) -> str:
    """Read one single-line YAML string, with an optional trailing comment."""
    text = text.strip(" ")
    if "${" in text:
        raise _Loss("interpolation")
    if text[:1] == '"':
        try:
            value, end = scanstring(text, 1, True)
        except ValueError:
            raise _Loss("yaml_syntax") from None
        tail = text[end:]
    elif text[:1] == "'":
        match = re.match(r"'((?:[^']|'')*)'(?!')", text)
        if match is None:
            raise _Loss("yaml_syntax")
        value, tail = match[1].replace("''", "'"), text[match.end():]
    else:
        value, tail = text.split(" #", 1)[0].rstrip(" "), ""
        if value[:1] in _PLAIN_INDICATORS:
            raise _Loss(_PLAIN_INDICATORS[value[:1]])
        if ": " in value or value.endswith(":"):
            raise _Loss("yaml_syntax")
        if _NOT_A_STRING.fullmatch(value):
            raise _Loss("yaml_ambiguous_scalar")
    if not re.fullmatch(r" *(?: #.*)?", tail):
        raise _Loss("yaml_syntax")
    return _clean(value)


def _entry(text: str) -> tuple[str, str]:
    """Split ``key: value``. The value is empty when only a comment follows."""
    match = re.fullmatch(r"([A-Za-z][A-Za-z0-9]*):(?: (.*))?", text)
    if match is None:
        raise _Loss("yaml_syntax")
    value = (match[2] or "").strip(" ")
    return match[1], "" if value.startswith("#") else value


def _yaml_step(lines: list[tuple[int, str]]) -> str | dict[str, str]:
    """Return a command's string argument, or its literal ``id`` and ``text``."""
    used = [text for _, text in lines if text.strip(" ") and not text.lstrip(" ").startswith("#")]
    first = used[0]
    _clean("".join(used).replace("\t", ""))
    column = len(first) - len(first[1:].lstrip(" "))
    _, value = _entry(first[column:])
    if value:
        parsed = _scalar(value)
        if len(used) > 1:
            raise _Loss("yaml_syntax")
        return parsed
    result: dict[str, str] = {}
    indent = None
    for text in used[1:]:
        depth = len(text) - len(text.lstrip(" "))
        indent = depth if indent is None else indent
        if depth <= column or depth != indent:
            raise _Loss("yaml_syntax")
        key, value = _entry(text[depth:])
        if key not in {"id", "text"}:
            raise _Loss("unsupported_option", key)
        if key in result:
            raise _Loss("yaml_duplicate_key")
        if not value:
            raise _Loss("yaml_nested_value")
        result[key] = _scalar(value)
    if not result:
        raise _Loss("yaml_syntax")
    return result


# --- Maestro ----------------------------------------------------------------

def _one_target(fields: dict[str, str]) -> dict[str, str]:
    if len(fields) != 1:
        raise _Loss("combined_selector")
    return {"testId": fields["id"]} if "id" in fields else {"text": fields["text"]}


def _maestro_step(row: dict[str, Any], tapped: dict[str, Any] | None) -> tuple[dict[str, Any], list[str]]:
    """Translate one source step. ``tapped`` is the tap step directly before it."""
    command = row["command"]
    if command is None:
        raise _Loss("yaml_syntax")
    if command not in {"tapOn", "assertVisible", "assertNotVisible", "inputText", "takeScreenshot"}:
        raise _Loss("unsupported_command")
    argument = _yaml_step(row["raw"])
    if command in {"inputText", "takeScreenshot"}:
        if not isinstance(argument, str):
            raise _Loss("unsupported_option", next(iter(argument)))
        if command == "takeScreenshot":
            return {"op": "screenshot", "name": _screenshot_name(argument)}, []
        if tapped is None:
            raise _Loss("no_known_target")
        return {**tapped, "op": "text", "value": argument}, ["exact_match", "tap_wait", "typing_without_tap"]
    fields = {"text": argument} if isinstance(argument, str) else argument
    if any(_REGEX.search(value) for value in fields.values()):
        raise _Loss("regex_selector")
    if command == "tapOn":
        return {"op": "tap", "target": _one_target(fields), "timeout_ms": TAP_MS}, ["exact_match", "tap_wait"]
    if command == "assertNotVisible":
        return {"op": "assert_absent", "target": _one_target(fields), "timeout_ms": ASSERT_MS}, [ABSENCE]
    if len(fields) == 2:
        return {"op": "assert_text", "target": {"testId": fields["id"]}, "equals": fields["text"],
                "timeout_ms": ASSERT_MS}, ["exact_match"]
    return {"op": "assert_visible", "target": _one_target(fields), "timeout_ms": ASSERT_MS}, ["exact_match"]


def _screenshot_name(value: str) -> str:
    if value.strip() in {"", ".", ".."} or "/" in value or "\\" in value:
        raise _Loss("unsupported_path")
    return value


def _read_maestro(lines: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], str | None]:
    """Split a flow into header lines and top-level steps without guessing at nested content."""
    header: list[dict[str, Any]] = []
    losses = []
    for number, text in enumerate(lines, 1):
        if _HIDDEN_BREAK.search(text):
            losses.append(_loss(None, number, _Loss("hidden_line_break")))
        elif "#" in text and _NOT_YAML.search(text):  # Steps are checked again, but comments are not.
            losses.append(_loss(None, number, _Loss("control_character")))
    package_id = None
    keys: set[str] = set()
    start = next((number for number, text in enumerate(lines)
                  if text.rstrip(" ") == "---" or text.startswith("- ")), len(lines))
    for number, text in enumerate(lines[:start], 1):
        if not text.strip(" ") or text.lstrip(" ").startswith("#"):
            continue
        key = (re.match(r"[A-Za-z][A-Za-z0-9]{0,63}(?=:)", text) or [""])[0]
        shown = "[value not shown]"
        try:
            if key in keys:
                raise _Loss("yaml_duplicate_key")
            keys.add(key)
            if key != "appId":
                raise _Loss("unsupported_header")
            value = _scalar(_entry(text)[1])
            if not _APP_ID.fullmatch(value):
                raise _Loss("invalid_app_id")
            package_id = shown = value
        except _Loss as loss:
            losses.append(_loss(None, number, loss))
        header.append({"line": number, "text": f"{key or '?'}: {shown}"})
    if start == len(lines) or lines[start].rstrip(" ") != "---":
        losses.append(_loss(None, None, _Loss("missing_header")))
        start -= 1
    elif "appId" not in keys:
        losses.append(_loss(None, None, _Loss("missing_app_id")))
    rows: list[dict[str, Any]] = []
    current: list[tuple[int, str]] | None = None
    for number, text in enumerate(lines[start + 1:], start + 2):
        if text.startswith(("---", "...")):
            losses.append(_loss(None, number, _Loss("multiple_documents")))
            current = None
        elif text == "-" or text.startswith("- "):
            current = [(number, text)]
            command = re.match(r"- +([A-Za-z][A-Za-z0-9]{0,63})(?=:| *$| +#)", text)
            rows.append({"command": command[1] if command else None, "raw": current})
        elif not text.strip(" ") or text.lstrip(" ").startswith("#"):
            if current is not None:
                current.append((number, text))
        elif current is not None and text[0] in " \t":
            current.append((number, text))
        else:
            losses.append(_loss(None, number, _Loss("unexpected_text")))
            header.append({"line": number, "text": "[text not shown]"})
            current = None
    for row in rows:
        while len(row["raw"]) > 1 and (not row["raw"][-1][1].strip(" ") or row["raw"][-1][1].startswith("#")):
            row["raw"].pop()
    return header, rows, losses, package_id


# --- agent-device -------------------------------------------------------------

def _script_tokens(line: str) -> list[str]:
    tokens, position = [], 0
    while position < len(line):
        if line[position] in " \t":
            position += 1
            continue
        if line[position] == '"':
            try:
                value, position = scanstring(line, position + 1, True)
            except ValueError:
                raise _Loss("script_syntax") from None
        else:
            match = _SCRIPT_TOKEN.match(line, position)
            if match is None:
                raise _Loss("script_syntax")
            value, position = match[1] if match[1] is not None else match[2], match.end()
        if position < len(line) and line[position] not in " \t":
            raise _Loss("script_syntax")
        tokens.append(_clean(value))
    return tokens


def _script_target(tokens: list[str]) -> dict[str, str]:
    match = _ID_SELECTOR.fullmatch(tokens[0]) if len(tokens) == 1 else None
    if match is None:
        raise _Loss("unsupported_selector")
    return {"testId": match[1] or match[2] or match[3]}


def _agent_device_step(row: dict[str, Any], _tapped: Any) -> tuple[dict[str, Any], list[str]]:
    # ``fill`` replaces a field's text and a flow's ``text`` step adds to it. ``is`` reads the
    # screen once and a flow assertion polls. Neither has a step with the same meaning.
    if row["command"] not in {"press", "click", "wait", "screenshot"}:
        raise _Loss("unsupported_command")
    line = row["raw"][0][1]
    if "${" in line:
        raise _Loss("interpolation")
    _, *tokens = _script_tokens(line)
    for token in tokens:
        if token.startswith("-"):
            option = re.fullmatch(r"--?([a-z][a-z-]{0,63})", token)
            raise _Loss("unsupported_option", option[1] if option else None)
    if row["command"] == "screenshot":
        if len(tokens) != 1 or not tokens[0].endswith(".png"):
            raise _Loss("unsupported_path")
        return {"op": "screenshot", "name": _screenshot_name(tokens[0].removesuffix(".png"))}, []
    if row["command"] != "wait":
        target = _script_target(tokens)
        return {"op": "tap", "target": target, "timeout_ms": 1}, [
            "exact_match", "no_tap_wait", *([] if ":id/" in target["testId"] else ["prefixed_id"])]
    absent = tokens[:1] == ["absent"]
    tokens = tokens[1:] if absent else tokens
    if len(tokens) != 2 or not tokens[0].startswith("id=") or not re.fullmatch(r"[1-9][0-9]{0,8}", tokens[1]):
        raise _Loss("unsupported_wait")
    step = {"op": "assert_absent" if absent else "assert_visible", "target": _script_target(tokens[:1]),
            "timeout_ms": int(tokens[1])}
    return step, [ABSENCE] if absent else ["exact_match", "visible_not_present"]


def _read_agent_device(lines: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], None]:
    header: list[dict[str, Any]] = []
    losses: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    for number, text in enumerate(lines, 1):
        words = text.split()
        guard = re.match(r"\s*#\s*agent-device:targets?-v", text)
        if not words or (words[0].startswith("#") and guard is None):
            continue
        if guard is not None or words[0] in {"env", "context"}:
            losses.append(_loss(None, number, _Loss("recorded_target_guard" if guard else "script_directive")))
            header.append({"line": number, "text": f"{words[0]} [value not shown]"})
            continue
        command = re.fullmatch(r"[a-z][a-z-]{0,63}", words[0])
        rows.append({"command": command[0] if command else None, "raw": [(number, text)]})
    return header, rows, losses, None


# --- Shared -------------------------------------------------------------------

def _loss(index: int | None, line: int | None, loss: _Loss) -> dict[str, Any]:
    return {"index": index, "line": line, "reason": loss.reason, "detail": REASONS[loss.reason],
            **({"option": loss.option} if loss.option else {})}


def _shown_lines(row: dict[str, Any], *, secret: bool) -> list[dict[str, Any]]:
    """Keep the source readable, but never repeat something that looks like a credential."""
    result = []
    for position, (number, text) in enumerate(row["raw"]):
        if secret:
            text = f"{row['command'] or '?'}: [redacted]" if position == 0 else "[redacted]"
        result.append({"line": number, "text": text})
    return result


def _check_step(step: dict[str, Any]) -> None:
    spoken = " ".join([*step.get("target", {}).values(), step["value"]]) if step["op"] == "text" else ""
    if contains_credential_literal(step) or _TOKEN_PREFIX_RE.search(json.dumps(step)) or _CREDENTIAL_WORD.search(spoken):
        raise _Loss("credential_like_value")
    try:
        parse_flow({"schema": 1, "case_id": "step", "requires": [_OP_CAPABILITY[step["op"]]], "steps": [step]})
    except FlowError:
        raise _Loss("flow_contract") from None


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Translate one foreign flow. The result holds a flow only when nothing was lost."""
    if not isinstance(request, dict) or set(request) - _KEYS or _KEYS - {"accept"} - set(request):
        raise ValueError("request needs schema, format, version, case_id and source")
    if type(request["schema"]) is not int or request["schema"] != SCHEMA_VERSION:
        raise ValueError("schema must be integer 1")
    source_format, version, source = request["format"], request["version"], request["source"]
    if not isinstance(source_format, str) or source_format not in SOURCE_VERSIONS:
        raise ValueError(f"format must be one of {', '.join(sorted(SOURCE_VERSIONS))}")
    if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9.+-]{1,64}", version):
        raise ValueError("version must be a short version string")
    case_id = identifier(request["case_id"])
    accept = request.get("accept", [])
    if not isinstance(accept, list) or any(item != ABSENCE for item in accept):
        raise ValueError(f"accept may contain only {ABSENCE}")
    if not isinstance(source, str) or source.startswith("\ufeff"):
        raise ValueError("source must be text without a byte order mark")
    encoded = source.encode("utf-8", "strict")
    lines = [line.removesuffix("\r") for line in source.split("\n")]
    if len(encoded) > MAX_SOURCE_BYTES or len(lines) > MAX_LINES:
        raise ValueError("source exceeds the size limit")

    maestro = source_format == "maestro-yaml"
    header, rows, losses, package_id = (_read_maestro if maestro else _read_agent_device)(lines)
    if version != SOURCE_VERSIONS[source_format]:
        losses.append(_loss(None, None, _Loss("unverified_version")))
    if not rows:
        losses.append(_loss(None, None, _Loss("no_steps")))

    steps: list[dict[str, Any]] = []
    source_map: list[dict[str, Any]] = []
    preview: list[dict[str, Any]] = []
    used: set[str] = set()
    tapped = None
    secret_focus = False
    for index, row in enumerate(rows):
        raw = "\n".join(text for _, text in row["raw"])
        naming = row["command"] in _NAMING
        typing = row["command"] in _TYPING or (not naming and _TYPED.search(raw) is not None)
        words = _CREDENTIAL_WORD.search(raw) is not None
        names_a_secret = words or _SECRET_FIELD.search(raw) is not None
        only_types = row["command"] in _TYPING - {"fill"}  # Unlike "fill", it does not name the field itself.
        # Text typed after a tap on a password field is a secret even when nothing else says so.
        if _FOCUSING.search(row["command"] or ""):
            secret_focus = names_a_secret
        elif names_a_secret and not naming and not only_types and _FOCUSING.search(raw):
            secret_focus = True  # A nested or oddly written step can move the focus too.
        typed = typing and (secret_focus or (names_a_secret and not only_types))
        carried = not naming and (words or (not only_types and _SECRET_VALUE.search(raw) is not None))
        secret = typed or carried or any(
            map(shows_credential, [_WAIT_TIMEOUT.sub("", text) if row["command"] == "wait" else text for _, text in row["raw"]]
                if naming else [raw]))
        shown = {"index": index, "line": row["raw"][0][0], "end_line": row["raw"][-1][0], "command": row["command"],
                 "status": "supported", "step_ids": [], "differences": [], "lines": _shown_lines(row, secret=secret)}
        preview.append(shown)
        try:
            step, differences = (_maestro_step if maestro else _agent_device_step)(row, tapped)
            merged = step["op"] == "text"
            step = {"id": tapped["id"] if merged else f"step-{index + 1:03d}", **{k: v for k, v in step.items() if k != "id"}}
            _check_step(step)
            if secret:  # The flow would show what the preview hides.
                raise _Loss("credential_like_value")
            shown["differences"] = differences
            if ABSENCE in differences and ABSENCE not in accept:
                raise _Loss(ABSENCE)
        except _Loss as loss:
            shown["status"] = "unsupported"
            losses.append(_loss(index, shown["line"], loss))
            tapped = None
            continue
        if merged:
            steps[-1] = step
            source_map[-1]["lines"].append(shown["line"])
            source_map[-1]["source_indices"].append(index)
        else:
            steps.append(step)
            source_map.append({"step_id": step["id"], "lines": [shown["line"]], "source_indices": [index]})
        shown["step_ids"] = [step["id"]]
        used.update(differences)
        tapped = step if step["op"] == "tap" else None

    needs = {_OP_CAPABILITY[step["op"]] for step in steps}
    flow = {"schema": 1, "case_id": case_id, "steps": steps,
            "requires": [item for item in ("ui.tree", "ui.tap", "ui.text", "ui.screenshot") if item in needs]}
    if not losses:
        try:
            parsed = parse_flow(flow)
            for platform in ("android", "ios"):
                resolve_flow(parsed, platform)
        except FlowError:
            losses.append(_loss(None, None, _Loss("flow_contract")))
    runnable = not losses
    losses.sort(key=lambda item: (item["line"] is None, item["line"] or 0))
    return {
        "schema": SCHEMA_VERSION,
        "format": source_format,
        "source_version": version,
        "source_sha256": sha(encoded),
        "case_id": case_id,
        "package_id": package_id,
        "runnable": runnable,
        "outcome": "passed" if runnable else "blocked",
        "flow": flow if runnable else None,
        "losses": losses,
        "unsupported_indices": sorted({item["index"] for item in losses if item["index"] is not None}),
        "header": header,
        "preview": preview,
        "source_map": source_map if runnable else [],
        "differences": {code: DIFFERENCES[code] for code in sorted(used)},
        "accepted": sorted(used & set(accept)),
        "live_execution": "not_performed",
    }


def render_text(report: dict[str, Any]) -> str:
    """Show every source step with its line numbers and what happened to it."""
    count = len(report["losses"])
    lines = [f"{report['case_id']}: " + ("READY" if report["runnable"] else f"BLOCKED by {count} problem(s), no flow")]
    lines += [f"{item['line']:>4}  {item['text']}" for item in report["header"]]
    problems: dict[Any, list[str]] = {}
    for item in report["losses"]:
        where = "" if item["index"] is not None or item["line"] is None else f"line {item['line']}: "
        option = f" ({item['option']})" if "option" in item else ""
        problems.setdefault(item["index"], []).append(f"{where}{item['reason']}{option}. {item['detail']}")
    lines += [f"  !!  {text}" for text in problems.get(None, [])]
    for row in report["preview"]:
        lines += [f"{item['line']:>4}  {item['text']}" for item in row["lines"]]
        lines += [f"  !!  {text}" for text in problems.get(row["index"], [])]
        if row["step_ids"]:
            lines.append(f"  =>  {', '.join(row['step_ids'])}" + "".join(f" [{code}]" for code in row["differences"]))
    lines += [f"[{code}] {text}" for code, text in report["differences"].items()]
    # Source text can hold terminal escapes or direction marks.
    return "\n".join("".join(char if char.isprintable() else f"\\u{ord(char):04x}" for char in line)
                     for line in lines) + "\n"


def load_request(path: str | Path, *, source_format: str, version: str, case_id: str,
                 accept: tuple[str, ...] | list[str] = ()) -> dict[str, Any]:
    """Read one bounded flow file. Links and special files are refused."""
    return {"schema": SCHEMA_VERSION, "format": source_format, "version": version, "case_id": case_id,
            "source": read(path, MAX_SOURCE_BYTES).decode("utf-8"), "accept": list(accept)}


def save_flow(path: str | Path, report: dict[str, Any]) -> None:
    """Write the flow of a lossless import to a new file."""
    if not report["runnable"]:
        raise ValueError("a blocked import has no flow to save")
    persist(path, encode(report["flow"]))
