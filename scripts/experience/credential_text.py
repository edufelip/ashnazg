"""One check for text that may show a credential: a command, a build's output or a record an agent wrote."""

from __future__ import annotations

import re

from .duplicate_fetch import _TOKEN_PREFIX_RE
from .replay import contains_credential_literal

# Every repeat is bounded, so a long text cannot make the search slow.
_NAMED = re.compile(
    # DB_PASSWORD=x, storePassword: x, _authToken x
    r"(?i)(?:pass(?:word|wd|phrase|code)|secret|token|(?:access|api|encryption|private|signing)[-_]?key|credentials?|bearer)"
    r"[\w-]{0,64}[\"']?(?:\s{0,8}[=:]\s{0,8}|[^\S\n]{1,8})\S"
    # storepass=x and auth: x, but not "pass: 12" or $PWD:/work
    r"|(?:pass|(?<!\$)pwd|auth|authorization)[\"']?\s{0,8}[=:]\s{0,8}(?!\d{1,4}\b)\S"
    # -storepass x, --basic-auth x
    r"|(?<![\w-])--?[\w-]{0,64}(?:pass|pwd|auth)[=\s]{1,8}[^\s-]"
    r"|\b(?:sshpass|login)\b[^\n|;&]{0,200}?\s-p[=\s]{0,8}\S"
    # -u name:x, but not the numeric -u 1000:1000
    r"|(?<!\S)(?:-u|--user|--proxy-user)[=\s]{0,8}[\"']?(?!\d{1,10}:\d{1,10}(?!\S))[^\s:\"']{1,256}:\S"
    r"|://[^/\s:@]{1,256}:[^/\s@]{1,256}@")


def shows_credential(text: str) -> bool:
    return bool(contains_credential_literal(text) or _TOKEN_PREFIX_RE.search(text) or _NAMED.search(text))
