"""Run a UI flow on one x86Sim phone and keep step evidence. Stdlib only.

    run_flow(call, bundle, steps, out, *, mdns_log=None, app_log_dir=None) -> list[dict]

- ``call(*args, timeout=30)`` runs ``x86sim --phone NAME`` with ``args``, for
  example ``call("snapshot", "--json")``, and returns its stdout. It raises
  ``RuntimeError`` on a nonzero exit. The phone is selected by ``call``.
- ``bundle`` is the app's bundle id. A UI target matches only an element whose
  ``app`` is exactly that bundle, whose ``id`` is exactly the step's id, and
  which is on screen (not offscreen, not covered, non-empty frame).
- ``steps`` is the ``steps`` list of a flow file (ET-632 / ET-634 flows). An
  unknown action is refused before anything is dispatched.
- ``out`` is a directory for screenshots and ``journey-evidence.json``.
- ``mdns_log`` is the launcher's DNS log (``services::dns`` debug lines: the
  ``getaddrinfo`` queries and their answers). Without it, no DNS step can pass.
- ``app_log_dir`` is the directory that holds the app's ``oslog.Meer.*.log``
  files. Without a non-empty one, the stream's Metal and ``Code=-1001`` counts
  are not taken.

Text is typed with numeric HID usages (``key N``), never with ``type``. The
next key is sent only after the field's value, casefolded, equals the typed
prefix, casefolded. Every wait is bounded by its step's timeout: each CLI call
is capped to the time left before that deadline, and a result received after
the deadline is rejected. When a wait expires the step fails and nothing after
it is dispatched.

Network checks read ``x86sim net log --json`` for the bundle. Only real
responses count: a mocked or pending entry never does.

DNS steps (``wait_dns``, ``assert_dns``) pass only with ``mdns_log``. For each
host, the log needs a ``getaddrinfo`` query for that exact host, a positive
answer after it, and the app must have got a real HTTP 2xx from the host. A
real DNS error fails the step. An HTTP 2xx alone is never DNS proof. Without
``mdns_log``, or with it absent, the step is ``inconclusive``.

Stream steps (``assert_stream``) count HTTP 200 responses from the net log only.
They count CAMetalLayer nil lines and ``Code=-1001`` lines only from the
non-empty ``oslog.Meer.*.log`` files in ``app_log_dir``. With no such file the
step is ``inconclusive`` for ``max_metal_nil``. Absence of a log is never
counted as zero.

Evidence keeps counts, statuses, host names, per-key elapsed time and casefold
results. Raw typed or read values are kept only for the public strings in
``PUBLIC_TEXTS``; any other flow keeps lengths. It never keeps URLs, paths,
headers, bodies, or launcher and app log lines.

A step that fails raises ``JourneyStepError``. Its ``evidence`` attribute, and
the evidence file, hold every step run so far with the failed one last.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

PASS = "pass"
FAIL = "fail"
INCONCLUSIVE = "inconclusive"

EVIDENCE_FILE = "journey-evidence.json"
DEFAULT_TIMEOUT_S = 15.0
DEFAULT_PREFIX_TIMEOUT_S = 2.0
CALL_TIMEOUT_S = 30.0
POLL_S = 0.2
SNAPSHOT_SCHEMA = 1
NET_SCHEMA = 1

# Typed or read text that evidence may hold as-is. Any other flow keeps lengths only.
PUBLIC_TEXTS = frozenset({"brecho"})

# The API host whose real HTTP 200 count is recorded on its own in stream evidence.
API_HOST = "api.dev.guiabrecho.com.br"
# The launcher's getaddrinfo status for "no such name" (mdns.rs ERR_NOSUCHNAME).
MDNS_NO_SUCH_NAME = -65538
# App os_log files that stream steps read: non-empty files matching this glob.
OSLOG_GLOB = "oslog.Meer.*.log"

DNS_LIMITATION = (
    "A real HTTP 2xx response from the host shows the host was reached. "
    "x86sim net log records no resolver queries, so DNS resolution itself is not shown."
)
DNS_PROOF_LIMITATION = (
    "The launcher DNS log does not say where a positive answer came from, so an "
    "/etc/hosts answer reads the same as a DNS answer."
)
REACHED_NOT_RESOLVED = "HTTP 2xx shows the host was reached; DNS resolution is not proven"
METAL_LIMITATION = (
    "A nil Metal device is not in x86sim net log, which records network requests only. "
    "It is counted only from non-empty app os_log files; none was found, so it is not checked."
)

# Launcher DNS log lines (mdns.rs debug output). A query names the host; the answers and
# negative replies for that host count only after its query.
_MDNS_QUERY = re.compile(r"getaddrinfo (\S+) flags=")
_MDNS_ANSWER = re.compile(r"-> (\S+) \d+ ([1-9]\d*) answers\b")
_MDNS_MULTICAST = re.compile(r"-> (\S+) multicast DNS: answered\b")
_MDNS_NEGATIVE = re.compile(r"-> (\S+) \d+ negative (-?\d+)\b")

# App os_log lines that stream steps count.
_METAL_NIL = re.compile(r"CAMetalLayer.*nil")
_OSLOG_TIMEOUT = "Code=-1001"

# Keyboard usage page (HID 0x07), US layout, unshifted keys only.
_CHAR_USAGE: dict[str, int] = {c: 4 + i for i, c in enumerate("abcdefghijklmnopqrstuvwxyz")}
_CHAR_USAGE.update({c: 30 + i for i, c in enumerate("123456789")})
_CHAR_USAGE.update(
    {"0": 39, " ": 44, "-": 45, "=": 46, "[": 47, "]": 48, "\\": 49, ";": 51,
     "'": 52, "`": 53, ",": 54, ".": 55, "/": 56}
)
_NAMED_USAGE = {"enter": 40, "return": 40, "escape": 41, "backspace": 42, "tab": 43}

_ACTION_FIELDS: dict[str, tuple[str, ...]] = {
    "assert_visible": ("id",),
    "assert_visible_any": ("ids",),
    "assert_absent": ("id",),
    "assert_text": ("id", "equals"),
    "tap_id": ("id",),
    "text": ("id", "text"),
    "key": ("key",),
    "screenshot": ("name",),
    "wait_dns": ("host",),
    "assert_dns": ("hosts",),
    "assert_stream": (),
}
_ID_ACTIONS = {"assert_visible", "assert_absent", "assert_text", "tap_id", "text"}
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

# Clocks, replaceable in tests.
_monotonic: Callable[[], float] = time.monotonic
_sleep: Callable[[float], None] = time.sleep


class JourneyStepError(RuntimeError):
    """A step failed. ``evidence`` holds every step run so far, the failed one last."""

    def __init__(self, message: str, *, index: int, evidence: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.index = index
        self.evidence = evidence


class _StepFailure(Exception):
    """A check failed. run_flow records it and raises JourneyStepError.

    ``details`` is evidence kept for the failed step, such as the keys sent so far.
    """

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.details = details or {}


class _Expired(_StepFailure):
    """The step's time budget is spent, so no further CLI call is made."""


# ---------------------------------------------------------------- validation


def _seconds(step: dict[str, Any], key: str, default: float | None) -> float:
    value = step.get(key, default)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"{key} must be a positive number of seconds, got {value!r}")
    return float(value)


def _nonnegative(step: dict[str, Any], key: str, default: int) -> int:
    value = step.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{key} must be a non-negative integer, got {value!r}")
    return value


def _usage_for_key(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("key must be a key name or a HID usage number")
    if isinstance(value, int):
        if 1 <= value <= 255:
            return value
        raise ValueError(f"HID usage {value} is outside 1..255")
    if isinstance(value, str) and value.lower() in _NAMED_USAGE:
        return _NAMED_USAGE[value.lower()]
    raise ValueError(
        f"unknown key {value!r}; use one of {', '.join(sorted(_NAMED_USAGE))} or a HID usage number"
    )


def _usage_for_char(char: str) -> int:
    usage = _CHAR_USAGE.get(char)
    if usage is None:
        raise ValueError(
            f"character {char!r} has no unshifted key; only lowercase letters, digits "
            "and unshifted punctuation can be sent"
        )
    return usage


def _text_field(step: dict[str, Any], key: str, where: str, *, allow_empty: bool = False) -> None:
    value = step.get(key)
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ValueError(f"{where}: {key} must be a non-empty string")


def _optional_path(value: Path | str | None, name: str) -> Path | None:
    if value is None:
        return None
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise ValueError(f"{name} must be a path, or None")
    return Path(value)


def _validate(steps: Any) -> None:
    """Refuse the whole flow before anything is dispatched."""
    if not isinstance(steps, list) or not steps:
        raise ValueError("steps must be a non-empty list")
    names: set[str] = set()
    for index, step in enumerate(steps):
        where = f"step {index}"
        if not isinstance(step, dict):
            raise ValueError(f"{where}: must be an object")
        action = step.get("action")
        if action not in _ACTION_FIELDS:
            raise ValueError(f"{where}: unknown action {action!r}")
        for field in _ACTION_FIELDS[action]:
            if field not in step:
                raise ValueError(f"{where} ({action}): missing {field!r}")
        for key in ("timeout_s", "prefix_timeout_s"):
            if key in step:
                _seconds(step, key, None)
        if "pace_ms" in step:
            _nonnegative(step, "pace_ms", 0)
        for flag in ("assert_changed", "ignore_case", "prefix_readback"):
            if flag in step and not isinstance(step[flag], bool):
                raise ValueError(f"{where}: {flag} must be true or false")
        if "name" in step and not isinstance(step["name"], str):
            raise ValueError(f"{where}: name must be a string")

        if action in _ID_ACTIONS:
            _text_field(step, "id", where)
        if action == "assert_visible_any":
            ids = step["ids"]
            if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i for i in ids):
                raise ValueError(f"{where}: ids must be a non-empty list of ids")
        if action == "assert_text":
            _text_field(step, "equals", where, allow_empty=True)
        if action == "text":
            _text_field(step, "text", where, allow_empty=True)
            for char in step["text"]:
                _usage_for_char(char)
        if action == "key":
            _usage_for_key(step["key"])
        if action == "screenshot":
            name = step["name"]
            if not _NAME_RE.fullmatch(name):
                raise ValueError(f"{where}: screenshot name {name!r} must be a plain file name")
            if name in names:
                raise ValueError(f"{where}: screenshot name {name!r} is used twice")
            names.add(name)
        if action == "wait_dns":
            _text_field(step, "host", where)
        if action == "assert_dns":
            hosts = step["hosts"]
            if not isinstance(hosts, list) or not hosts or not all(isinstance(h, str) and h.strip() for h in hosts):
                raise ValueError(f"{where}: hosts must be a non-empty list of host names")
        if action == "assert_stream":
            for key in ("min_http_200", "max_timeout_1001", "max_metal_nil"):
                if key in step:
                    _nonnegative(step, key, 0)


# ---------------------------------------------------------------- polling


def _budget(deadline: float) -> float:
    """Seconds the next CLI call may take: the time left before deadline, at most CALL_TIMEOUT_S."""
    remaining = deadline - _monotonic()
    if remaining <= 0:
        raise _Expired("step time budget spent before the next call")
    return min(CALL_TIMEOUT_S, remaining)


def _poll(
    deadline: float,
    probe: Callable[[], Any],
    satisfied: Callable[[Any], bool] | None = None,
) -> tuple[Any, str | None, bool]:
    """Run probe until satisfied(result) holds or the deadline passes.

    A RuntimeError (the CLI failed) or ValueError (its JSON did not parse) is
    transient and retried. _Expired ends the poll. Anything else, including
    other _StepFailure, propagates. A matching result received at or after the
    deadline is rejected: it is returned unsatisfied, with an error saying so.
    Returns (last result or None, last error or None, satisfied).
    """
    if satisfied is None:
        satisfied = lambda result: result is not None  # noqa: E731
    last: Any = None
    error: str | None = None
    while True:
        try:
            last = probe()
        except _Expired as exc:
            return last, _short(exc), False
        except (RuntimeError, ValueError) as exc:
            error = _short(exc)
        else:
            error = None
            if satisfied(last):
                if _monotonic() >= deadline:
                    return last, "result arrived after the deadline", False
                return last, None, True
        remaining = deadline - _monotonic()
        if remaining <= 0:
            return last, error, False
        _sleep(min(POLL_S, remaining))


def _snapshot(call: Callable[..., str], timeout: float, *, include_offscreen=False) -> dict[str, Any]:
    flags = ("--all", "--json") if include_offscreen else ("--json",)
    data = json.loads(call("snapshot", *flags, timeout=timeout))
    if (
        not isinstance(data, dict)
        or data.get("schema") != SNAPSHOT_SCHEMA
        or not isinstance(data.get("elements"), list)
    ):
        raise _StepFailure("snapshot JSON has an unsupported layout")
    return data


def _on_screen(element: dict[str, Any]) -> bool:
    frame = element.get("frame")
    return (
        isinstance(frame, list)
        and len(frame) == 4
        and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in frame)
        and frame[2] > 0
        and frame[3] > 0
        and not element.get("offscreen")
        and not element.get("covered")
    )


def _visible_matches(snap: dict[str, Any], bundle: str, ident: str) -> list[dict[str, Any]]:
    return [
        el
        for el in snap["elements"]
        if isinstance(el, dict)
        and el.get("app") == bundle
        and el.get("id") == ident
        and _on_screen(el)
    ]


def _single_visible(
    call: Callable[..., str], bundle: str, ident: str, deadline: float
) -> dict[str, Any] | None:
    found = _visible_matches(_snapshot(call, _budget(deadline)), bundle, ident)
    if len(found) > 1:
        raise _StepFailure(f"{ident}: {len(found)} visible matches, expected one")
    return found[0] if found else None


def _short(exc: BaseException) -> str:
    text = str(exc) if isinstance(exc, _StepFailure) else f"{type(exc).__name__}: {exc}"
    return text[:300]


def _not_seen(what: str, error: str | None) -> str:
    message = f"{what} not on screen before the timeout"
    return f"{message}; last error: {error}" if error else message


# ---------------------------------------------------------------- UI steps


# These two non-accessible RN wrappers can disappear entirely from the
# VoiceOver hierarchy. Prove the rendered guest content explicitly instead.
_GUEST_CONTENT = {
    "favorites-guest-state": ("favorites-login-cta", (
        ("Favorites", "Sign in to see your favorites"),
        ("Favoritos", "Inicia sesión para ver tus favoritos"),
        ("Favoritos", "Entre para ver seus favoritos"),
    )),
    "profile-header": ("profile-guest-login-cta", (
        ("Profile", "Guest"), ("Perfil", "Visitante"),
    )),
}


def _guest_content(snap, bundle, target):
    cta, titles = _GUEST_CONTENT[target]
    buttons = _visible_matches(snap, bundle, cta)
    if len(buttons) != 1:
        return None
    texts = [e for e in snap["elements"] if e.get("app") == bundle and
             e.get("role") == "text" and _on_screen(e)]
    for labels in titles:
        matches = [[e for e in texts if e.get("label") == label] for label in labels]
        if all(len(m) == 1 for m in matches):
            top, lower = [m[0]["frame"][1] for m in matches]
            if top < lower < buttons[0]["frame"][1]:
                return {"matched": [cta], "source": "visible guest content", "titles": list(labels)}
    return None


def _do_visible(
    call: Callable[..., str], bundle: str, ids: list[str], deadline: float
) -> tuple[str, dict[str, Any]]:
    via_container = False
    content = None

    def probe() -> list[str] | None:
        nonlocal via_container, content
        snap = _snapshot(call, _budget(deadline))
        matched = [i for i in ids if _visible_matches(snap, bundle, i)]
        if not matched and len(ids) == 1 and ids[0] in _GUEST_CONTENT:
            content = _guest_content(snap, bundle, ids[0])
            if content:
                return content["matched"]
        # VoiceOver can flatten RN containers to their children. Only an exact
        # ancestor on a still-visible child in this app proves the requested ID.
        containers = {"categories-list": "category-card-", "favorites-guest-state": "favorites-login-cta",
                      "profile-scroll": "profile-guest-login-cta", "profile-header": ""}
        if not matched and len(ids) == 1 and ids[0] in containers:
            target = ids[0]
            for el in snap["elements"]:
                if (el.get("app") != bundle or not _on_screen(el) or not el.get("ref")
                        or not (el.get("id") or "").startswith(containers[target])):
                    continue
                card = json.loads(call("ax-inspect", el["ref"], "--json", timeout=_budget(deadline)))
                path = (card.get("more") or {}).get("path", [])
                if (card.get("schema") == 1 and card.get("app") == bundle
                        and card.get("ref") == el["ref"] and card.get("id") == el.get("id")
                        and _on_screen(card) and any(part.endswith(" #" + target) for part in path)):
                    via_container = True
                    return [target]
                if target != "profile-header":
                    break
        return matched or None

    matched, error, ok = _poll(deadline, probe)
    if not ok:
        raise _StepFailure(_not_seen(" or ".join(ids), error))
    if content:
        return PASS, content
    details = {"matched": matched}
    if via_container:
        details["source"] = "ax-inspect container path"
    return PASS, details


def _do_absent(
    call: Callable[..., str], bundle: str, ident: str, deadline: float
) -> tuple[str, dict[str, Any]]:
    def probe() -> dict[str, bool] | None:
        snap = _snapshot(call, _budget(deadline), include_offscreen=True)
        if not any(el.get("app") == bundle for el in snap["elements"]):
            return None
        if any(el.get("app") == bundle and el.get("id") == ident for el in snap["elements"]):
            return None
        return {"absent": True}

    _, error, ok = _poll(deadline, probe)
    if not ok:
        message = f"{ident} still on screen before the timeout"
        raise _StepFailure(f"{message}; last error: {error}" if error else message)
    return PASS, {"id": ident, "absent_from_full_snapshot": True}


def _do_tap(
    call: Callable[..., str], bundle: str, ident: str, deadline: float, *, explicit_check=False
) -> tuple[str, dict[str, Any]]:
    element, error, ok = _poll(deadline, lambda: _single_visible(call, bundle, ident, deadline))
    if not ok:
        raise _StepFailure(_not_seen(ident, error))
    ref = element.get("ref")
    if not isinstance(ref, str) or not ref:
        raise _StepFailure(f"{ident}: element has no ref to tap")
    # A following visibility assertion polls the destination itself. Avoid the
    # redundant settle and snapshot while retaining x86Sim's fresh ref lookup.
    flags = ("--after", "none") if explicit_check else ()
    call("tap", ref, *flags, timeout=_budget(deadline))
    _budget(deadline)
    return PASS, {"id": ident, "ref": ref}


def _send_usage(call: Callable[..., str], usage: int, deadline: float) -> None:
    # v0.13.1 routes decimal arguments through simtouch, avoiding an implicit
    # UI-settle wait. key_named parses a lone digit as a character, so pad it.
    call("key", f"{usage:02d}", timeout=_budget(deadline))


def _do_key(call: Callable[..., str], step: dict[str, Any], deadline: float) -> tuple[str, dict[str, Any]]:
    usage = _usage_for_key(step["key"])
    _send_usage(call, usage, deadline)
    return PASS, {"usage": usage}


def _field_value(call: Callable[..., str], bundle: str, ident: str, deadline: float) -> str | None:
    """The field's string value, or None when no single visible field with one is found."""
    element = _single_visible(call, bundle, ident, deadline)
    if element is None:
        return None
    value = element.get("value")
    return value if isinstance(value, str) else None


def _do_text(
    call: Callable[..., str], bundle: str, step: dict[str, Any], deadline: float
) -> tuple[str, dict[str, Any]]:
    ident: str = step["id"]
    text: str = step["text"]
    readback = bool(step.get("prefix_readback", True))
    prefix_timeout = _seconds(step, "prefix_timeout_s", DEFAULT_PREFIX_TIMEOUT_S)
    pace_s = _nonnegative(step, "pace_ms", 0) / 1000.0
    public = text in PUBLIC_TEXTS
    keys: list[dict[str, Any]] = []

    def details() -> dict[str, Any]:
        return {"keys": len(text), "readback": readback, "raw_values_recorded": public, "per_key": keys}

    for index, char in enumerate(text):
        started = _monotonic()
        if started >= deadline:
            raise _StepFailure(f"{ident}: timeout before key {index + 1} of {len(text)}", details())
        try:
            _send_usage(call, _usage_for_char(char), deadline)
        except RuntimeError as exc:
            keys.append({"index": index, "elapsed_s": round(_monotonic() - started, 3),
                         "dispatch": "unconfirmed"})
            raise _StepFailure(f"{ident}: key {index + 1} dispatch failed", details()) from exc
        expected = text[: index + 1]
        record: dict[str, Any] = {"index": index}
        shown = True
        error: str | None = None
        if readback:
            limit = min(deadline, _monotonic() + prefix_timeout)
            # Use the configured pacing inside the readback budget, allowing
            # UIKit to consume the key before requesting a fresh tree.
            if pace_s:
                _sleep(max(0, min(pace_s, limit - _monotonic())))
            observed, error, shown = _poll(
                limit,
                lambda: _field_value(call, bundle, ident, limit),
                lambda value: value is not None and value.casefold() == expected.casefold(),
            )
            record["casefold_equal"] = observed is not None and observed.casefold() == expected.casefold()
            record["observed_length"] = None if observed is None else len(observed)
            if public:
                record["expected_prefix"] = expected
                record["observed_prefix"] = None if observed is None else observed[: index + 1]
        record["elapsed_s"] = round(_monotonic() - started, 3)
        keys.append(record)
        if not shown:
            message = (
                f"{ident}: field did not show the first {index + 1} of {len(text)} "
                f"characters within {prefix_timeout:g}s after key {index + 1}"
            )
            raise _StepFailure(f"{message}; last error: {error}" if error else message, details())
        if pace_s and not readback and index + 1 < len(text):
            _sleep(pace_s)
    return PASS, details()


def _do_assert_text(
    call: Callable[..., str], bundle: str, step: dict[str, Any], deadline: float
) -> tuple[str, dict[str, Any]]:
    ident: str = step["id"]
    expected: str = step["equals"]
    ignore_case = bool(step.get("ignore_case", False))
    public = expected in PUBLIC_TEXTS

    def same(value: str) -> bool:
        if ignore_case:
            return value.casefold() == expected.casefold()
        return value == expected

    def probe() -> str | None:
        element = _single_visible(call, bundle, ident, deadline)
        if element is None:
            return None
        value = element.get("value")
        return "" if value is None else str(value)

    observed, error, ok = _poll(deadline, probe, lambda value: value is not None and same(value))
    details: dict[str, Any] = {
        "id": ident,
        "ignore_case": ignore_case,
        "expected_length": len(expected),
        "observed_length": None if observed is None else len(observed),
        "casefold_equal": observed is not None and observed.casefold() == expected.casefold(),
        "raw_values_recorded": public,
    }
    if public:
        details["expected"] = expected
        details["observed"] = observed
    if not ok:
        message = f"{ident}: value did not equal the expected text before the timeout"
        raise _StepFailure(f"{message}; last error: {error}" if error else message, details)
    return PASS, details


def _do_screenshot(
    call: Callable[..., str], out: Path, step: dict[str, Any], state: dict[str, Any], deadline: float
) -> tuple[str, dict[str, Any]]:
    name: str = step["name"]
    path = out / f"{name}.png"
    call("screenshot", str(path), timeout=_budget(deadline))
    if not path.is_file():
        raise _StepFailure(f"{name}: screenshot was not written")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    previous = state["last_screenshot"]
    state["last_screenshot"] = digest
    changed = None if previous is None else digest != previous
    if step.get("assert_changed", False) and changed is not True:
        reason = (
            "no earlier screenshot to compare with"
            if previous is None
            else "identical to the previous screenshot"
        )
        raise _StepFailure(f"{name}: screen did not change ({reason})")
    return PASS, {"file": path.name, "sha256": digest, "changed": changed}


# ---------------------------------------------------------------- network steps


def _net_records(call: Callable[..., str], bundle: str, deadline: float) -> list[dict[str, Any]]:
    data = json.loads(call("net", "log", "--json", timeout=_budget(deadline)))
    if (
        not isinstance(data, dict)
        or data.get("schema") != NET_SCHEMA
        or not isinstance(data.get("requests"), list)
    ):
        raise _StepFailure("net log JSON has an unsupported layout")
    return [e for e in data["requests"] if isinstance(e, dict) and e.get("app") == bundle]


def _is_real(entry: dict[str, Any]) -> bool:
    return entry.get("mock") is None and not entry.get("pending")


def _status(entry: dict[str, Any]) -> int | None:
    status = entry.get("status")
    return status if isinstance(status, int) and not isinstance(status, bool) else None


def _error_text(entry: dict[str, Any]) -> str:
    error = entry.get("error")
    return error.lower() if isinstance(error, str) else ""


def _host(entry: dict[str, Any]) -> str | None:
    url = entry.get("url")
    if not isinstance(url, str):
        return None
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


def _is_success(entry: dict[str, Any]) -> bool:
    status = _status(entry)
    return _is_real(entry) and status is not None and 200 <= status < 300 and not entry.get("error")


def _is_http_200(entry: dict[str, Any]) -> bool:
    return _is_success(entry) and _status(entry) == 200


def _dev_config(records):
    """Only the app's real, completed configuration GET can prove startup connectivity."""
    matches = []
    for entry in records:
        if entry.get("method") != "GET" or _host(entry) != API_HOST:
            continue
        url = urlsplit(entry["url"])
        if url.scheme != "https" or url.path != "/mobile/config":
            continue
        ms = entry.get("duration_ms")
        timed = type(ms) in (int, float) and math.isfinite(ms) and ms >= 0
        matches.append({"http_200": _is_http_200(entry), "duration_ms": ms if timed else None})
    return {"requests": matches, "verified": bool(matches) and all(
        r["http_200"] and r["duration_ms"] is not None and r["duration_ms"] < 5000
        for r in matches)}


def verify_submission(call, bundle, expected):
    """Confirm what the fresh app actually requested. Retain no raw URLs."""
    deadline = _monotonic() + 10

    def search_requests():
        requests = []
        for entry in _net_records(call, bundle, deadline):
            if not _is_real(entry) or entry.get("method") != "GET" or _host(entry) != API_HOST:
                continue
            url = urlsplit(entry["url"])
            terms = parse_qs(url.query, keep_blank_values=True).get("q")
            if url.path.rstrip("/").endswith("/stores") and terms:
                requests.append({"exact_query": [term.casefold() for term in terms] == [expected.casefold()],
                                 "http_200": _is_http_200(entry)})
        return requests or None

    requests, _, ok = _poll(deadline, search_requests)
    return {"requests": requests or [], "verified": bool(ok and len(requests) == 1
            and requests[0]["exact_query"] and requests[0]["http_200"])}


def _is_timeout(entry: dict[str, Any]) -> bool:
    error = _error_text(entry)
    return _is_real(entry) and ("-1001" in error or "timed out" in error)


def _is_dns_failure(entry: dict[str, Any]) -> bool:
    error = _error_text(entry)
    return _is_real(entry) and _status(entry) is None and any(
        marker in error for marker in ("-1003", "-1006", "cannot find host", "could not be found", "dns")
    )


def _mdns_lines(path: Path) -> list[str] | None:
    """Lines of the launcher DNS log, or None when the file is absent.

    A read error fails the step. Its text is fixed, so it never carries the path or the log.
    """
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _StepFailure(f"launcher DNS log could not be read ({type(exc).__name__})") from None


def _mdns_facts(lines: list[str], hosts: list[str]) -> dict[str, dict[str, int]]:
    """Per host: getaddrinfo queries, positive answers and negative replies, counted in log order.

    A host matches only by its exact name. An answer or negative reply counts only after a
    query for that host, so a reply logged before its query never proves anything.
    """
    facts = {h: {"queries": 0, "answers": 0, "negative": 0, "no_such_name": 0} for h in hosts}

    def tally(name: str, key: str, amount: int = 1) -> None:
        host = facts.get(name.lower())
        if host is not None and host["queries"]:  # only after that host's query
            host[key] += amount

    for line in lines:
        query = _MDNS_QUERY.search(line)
        if query is not None:
            host = facts.get(query.group(1).lower())
            if host is not None:
                host["queries"] += 1
            continue
        positive = _MDNS_ANSWER.search(line)
        if positive is not None:
            tally(positive.group(1), "answers", int(positive.group(2)))
            continue
        multicast = _MDNS_MULTICAST.search(line)
        if multicast is not None:
            tally(multicast.group(1), "answers")
            continue
        negative = _MDNS_NEGATIVE.search(line)
        if negative is not None:
            tally(negative.group(1), "negative")
            if int(negative.group(2)) == MDNS_NO_SUCH_NAME:
                tally(negative.group(1), "no_such_name")
    return facts


def _dns_state(
    call: Callable[..., str], bundle: str, hosts: list[str], deadline: float, mdns_log: Path | None
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """One poll: the app's net records, and the launcher DNS log state (None when no log is given)."""
    records = _net_records(call, bundle, deadline)
    if mdns_log is None:
        return records, None
    lines = _mdns_lines(mdns_log)
    if lines is None:
        return records, {"present": False, "facts": {}}
    return records, {"present": True, "facts": _mdns_facts(lines, hosts)}


def _host_result(
    records: list[dict[str, Any]], host: str, dns: dict[str, Any] | None
) -> tuple[str, dict[str, Any]]:
    """Status for one host. ``dns`` is the launcher DNS log state, or None when no log is given.

    A real DNS error fails. With a launcher DNS log, a host passes only with a getaddrinfo
    query for the exact host, a positive answer after it, and a real 2xx from the host.
    Without one the result is inconclusive: a 2xx shows the host was reached, not how its
    name was resolved.
    """
    mine = [e for e in records if _host(e) == host]
    if any(_is_dns_failure(e) for e in mine):
        return FAIL, {"host": host, "dns_error": True}
    successes = sum(1 for e in mine if _is_success(e))
    if dns is None:
        if successes:
            return INCONCLUSIVE, {
                "host": host, "reachable": True, "http_2xx": successes, "reason": REACHED_NOT_RESOLVED,
            }
        if not records:
            return INCONCLUSIVE, {"host": host, "reason": "no requests recorded for this app"}
        if not mine:
            return INCONCLUSIVE, {"host": host, "reason": "no request to this host recorded"}
        return INCONCLUSIVE, {
            "host": host,
            "reason": "no successful response and no DNS error recorded; resolution not provable",
        }

    detail: dict[str, Any] = {"host": host, "http_2xx": successes, "reachable": successes > 0}
    if not dns["present"]:
        detail["reason"] = "launcher DNS log not found"
        return INCONCLUSIVE, detail
    fact = dns["facts"][host]
    detail["dns_queries"] = fact["queries"]
    detail["dns_answers"] = fact["answers"]
    if fact["no_such_name"] or (fact["negative"] and not fact["answers"]):
        return FAIL, {"host": host, "dns_error": True, "dns_queries": fact["queries"], "dns_negative": fact["negative"]}
    if not fact["queries"]:
        detail["reason"] = "no getaddrinfo query for this host in the launcher DNS log"
    elif not fact["answers"]:
        detail["reason"] = "no positive DNS answer for this host in the launcher DNS log"
    elif not successes:
        detail["reason"] = "DNS answered, but the app has no real 2xx response from this host"
    else:
        return PASS, detail
    return INCONCLUSIVE, detail


def _do_dns(
    call: Callable[..., str], bundle: str, hosts: list[str], deadline: float, mdns_log: Path | None = None
) -> tuple[str, dict[str, Any]]:
    wanted = [h.strip().lower() for h in hosts]

    def results_for(state: tuple[list[dict[str, Any]], dict[str, Any] | None]) -> list[tuple[str, dict[str, Any]]]:
        records, dns = state
        return [_host_result(records, h, dns) for h in wanted]

    def settled(state: tuple[list[dict[str, Any]], dict[str, Any] | None] | None) -> bool:
        if state is None:
            return False
        results = results_for(state)
        if any(status == FAIL for status, _ in results):
            return True
        if state[1] is None:
            return all(detail.get("reachable") for _, detail in results)
        return all(status == PASS for status, _ in results)

    state, error, ok = _poll(
        deadline, lambda: _dns_state(call, bundle, wanted, deadline, mdns_log), settled
    )
    if state is None:
        message = "net log could not be read"
        raise _StepFailure(f"{message}; last error: {error}" if error else message)

    results = results_for(state)
    dns = state[1]
    details: dict[str, Any] = {"hosts": [detail for _, detail in results]}
    if dns is not None:
        details["launcher_dns_log_present"] = dns["present"]
    failed = [detail["host"] for status, detail in results if status == FAIL]
    if failed:
        raise _StepFailure("DNS failure for " + ", ".join(failed), details)
    if dns is not None and all(status == PASS for status, _ in results):
        if not ok:
            raise _StepFailure("the DNS evidence arrived only after the deadline", details)
        details["limitations"] = [DNS_PROOF_LIMITATION]
        return PASS, details
    if dns is None and any(detail.get("reachable") for _, detail in results):
        details["limitations"] = [DNS_LIMITATION]
    # Without the launcher DNS log, nothing shows how a name was resolved: never PASS.
    return INCONCLUSIVE, details


def _oslog(app_log_dir: Path | None) -> tuple[int, list[str]] | None:
    """(file count, lines) of the app's non-empty os_log files, or None when there are none.

    None means the stream's Metal and Code=-1001 counts are not taken. It is never zero.
    A read error fails the step, with fixed text that carries no path.
    """
    if app_log_dir is None or not app_log_dir.is_dir():
        return None
    try:
        files = sorted(p for p in app_log_dir.glob(OSLOG_GLOB) if p.is_file() and p.stat().st_size > 0)
        if not files:
            return None
        lines: list[str] = []
        for path in files:
            lines.extend(path.read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError as exc:
        raise _StepFailure(f"app log could not be read ({type(exc).__name__})") from None
    return len(files), lines


def _do_stream(
    call: Callable[..., str], bundle: str, step: dict[str, Any], deadline: float, app_log_dir: Path | None = None
) -> tuple[str, dict[str, Any]]:
    want_200 = step.get("min_http_200")
    max_timeouts = step.get("max_timeout_1001")
    max_metal = step.get("max_metal_nil")

    def enough(records: list[dict[str, Any]] | None) -> bool:
        return records is not None and (want_200 is None or sum(map(_is_http_200, records)) >= want_200)

    records, error, ok = _poll(deadline, lambda: _net_records(call, bundle, deadline), enough)
    if records is None:
        message = "net log could not be read"
        raise _StepFailure(f"{message}; last error: {error}" if error else message)
    if not ok and enough(records):
        raise _StepFailure("the required HTTP 200 responses arrived only after the deadline")

    http_200 = sum(map(_is_http_200, records))
    timeouts = sum(map(_is_timeout, records))
    api_200 = sum(1 for e in records if _host(e) == API_HOST and _is_http_200(e))
    oslog = _oslog(app_log_dir)
    metal: int | None = None
    app_timeouts: int | None = None
    if oslog is not None:
        metal = sum(1 for line in oslog[1] if _METAL_NIL.search(line))
        app_timeouts = sum(1 for line in oslog[1] if _OSLOG_TIMEOUT in line)
    details: dict[str, Any] = {
        "records": len(records),
        "http_200": http_200,
        "api_host": {"host": API_HOST, "http_200": api_200},
        "dev_config": _dev_config(records),
        "timeouts_1001": timeouts,
        "mock_excluded": sum(1 for e in records if e.get("mock") is not None),
        "app_log_files": 0 if oslog is None else oslog[0],
        "metal_nil": metal,
        "app_timeouts_1001": app_timeouts,
    }
    if app_timeouts:
        # The saved log tail may begin after the failure. Retain only fixed categories.
        details["timeout_sources"] = [
            {"url_error": "NSURLErrorDomain" in line, "dev_api": API_HOST in line,
             "config": "/mobile/config" in line}
            for line in oslog[1] if _OSLOG_TIMEOUT in line
        ][:20]
    checks: dict[str, str] = {}
    net_failures: list[str] = []
    app_failures: list[str] = []
    if want_200 is not None:
        checks["min_http_200"] = PASS if http_200 >= want_200 else FAIL
        if http_200 < want_200:
            net_failures.append(f"{http_200} HTTP 200 responses, need {want_200}")
    if max_timeouts is not None:
        checks["max_timeout_1001"] = PASS
        if timeouts > max_timeouts:
            checks["max_timeout_1001"] = FAIL
            net_failures.append(f"{timeouts} timeouts (-1001), allowed {max_timeouts}")
        if app_timeouts is not None and app_timeouts > max_timeouts:
            checks["max_timeout_1001"] = FAIL
            app_failures.append(f"{app_timeouts} Code=-1001 in app log, allowed {max_timeouts}")
    if max_metal is not None:
        if metal is None:
            checks["max_metal_nil"] = INCONCLUSIVE
            details["limitations"] = [METAL_LIMITATION]
        else:
            checks["max_metal_nil"] = PASS if metal <= max_metal else FAIL
            if metal > max_metal:
                app_failures.append(f"{metal} CAMetalLayer nil lines in app log, allowed {max_metal}")
    if not records:
        # Nothing recorded for the app: net capture may be off, so net checks prove nothing either way.
        details["reason"] = "no requests recorded for this app; net capture may be off"
        net_failures = []
        if "min_http_200" in checks:
            checks["min_http_200"] = INCONCLUSIVE
        if checks.get("max_timeout_1001") == PASS:
            checks["max_timeout_1001"] = INCONCLUSIVE
    details["checks"] = checks
    if net_failures or app_failures:
        raise _StepFailure("; ".join(net_failures + app_failures), details)
    if not records:
        return INCONCLUSIVE, details
    if not checks or INCONCLUSIVE in checks.values():
        return INCONCLUSIVE, details
    return PASS, details


# ---------------------------------------------------------------- driver


def _run_step(
    call: Callable[..., str],
    bundle: str,
    step: dict[str, Any],
    deadline: float,
    out: Path,
    state: dict[str, Any],
    *,
    mdns_log: Path | None = None,
    app_log_dir: Path | None = None,
) -> tuple[str, dict[str, Any]]:
    action = step["action"]
    if action == "assert_visible":
        return _do_visible(call, bundle, [step["id"]], deadline)
    if action == "assert_visible_any":
        return _do_visible(call, bundle, list(step["ids"]), deadline)
    if action == "assert_absent":
        return _do_absent(call, bundle, step["id"], deadline)
    if action == "assert_text":
        return _do_assert_text(call, bundle, step, deadline)
    if action == "tap_id":
        return _do_tap(call, bundle, step["id"], deadline,
                       explicit_check=state.get("next_action") == "assert_visible")
    if action == "text":
        return _do_text(call, bundle, step, deadline)
    if action == "key":
        return _do_key(call, step, deadline)
    if action == "screenshot":
        return _do_screenshot(call, out, step, state, deadline)
    if action == "wait_dns":
        return _do_dns(call, bundle, [step["host"]], deadline, mdns_log)
    if action == "assert_dns":
        return _do_dns(call, bundle, step["hosts"], deadline, mdns_log)
    return _do_stream(call, bundle, step, deadline, app_log_dir)  # assert_stream


def _label(step: dict[str, Any]) -> str:
    if isinstance(step.get("name"), str) and step["name"]:
        return step["name"]
    target = step.get("id") or step.get("host") or ",".join(step.get("ids") or step.get("hosts") or [])
    return f"{step['action']}:{target}" if target else step["action"]


def _write_evidence(out: Path, evidence: list[dict[str, Any]]) -> None:
    path = out / EVIDENCE_FILE
    temp = out / (EVIDENCE_FILE + ".tmp")
    temp.write_text(json.dumps({"steps": evidence}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temp.replace(path)


def run_flow(
    call: Callable[..., str],
    bundle: str,
    steps: list[dict[str, Any]],
    out: Path | str,
    *,
    mdns_log: Path | str | None = None,
    app_log_dir: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Run every step in order and return one evidence dict per step.

    ``mdns_log`` is the launcher DNS log and ``app_log_dir`` the directory of the app's
    ``oslog.Meer.*.log`` files. Either may be None. A DNS or stream check that needs a
    missing source is ``inconclusive``, never a pass and never zero.

    Returns evidence in which each step's status is ``pass``, ``inconclusive`` or
    ``fail``. Raises ``JourneyStepError`` on the first failed step, after writing the
    evidence file. Nothing is dispatched if the flow fails validation.
    """
    if not isinstance(bundle, str) or not bundle.strip():
        raise ValueError("bundle must be a non-empty bundle id")
    _validate(steps)
    mdns_path = _optional_path(mdns_log, "mdns_log")
    logs_dir = _optional_path(app_log_dir, "app_log_dir")
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)

    evidence: list[dict[str, Any]] = []
    state: dict[str, Any] = {"last_screenshot": None}
    for index, step in enumerate(steps):
        state["next_action"] = steps[index + 1]["action"] if index + 1 < len(steps) else None
        record: dict[str, Any] = {
            "index": index,
            "action": step["action"],
            "name": _label(step),
            "status": None,
            "elapsed_s": 0.0,
            "details": {},
        }
        started = _monotonic()
        try:
            deadline = started + _seconds(step, "timeout_s", DEFAULT_TIMEOUT_S)
            status, details = _run_step(
                call, bundle, step, deadline, out_dir, state, mdns_log=mdns_path, app_log_dir=logs_dir
            )
        except Exception as exc:  # every failure becomes evidence, then one raise
            record["status"] = FAIL
            record["error"] = _short(exc)
            record["details"] = exc.details if isinstance(exc, _StepFailure) else {}
            record["elapsed_s"] = round(_monotonic() - started, 3)
            evidence.append(record)
            _write_evidence(out_dir, evidence)
            raise JourneyStepError(
                f"step {index} ({record['name']}) failed: {record['error']}",
                index=index,
                evidence=list(evidence),
            ) from exc
        record["status"] = status
        record["details"] = details
        record["elapsed_s"] = round(_monotonic() - started, 3)
        evidence.append(record)
        _write_evidence(out_dir, evidence)
    return evidence
