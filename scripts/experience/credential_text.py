"""One check for text that may show a credential: a command, a build's output or a record an agent wrote."""

from __future__ import annotations

import re

from .duplicate_fetch import _TOKEN_PREFIX_RE
from .replay import contains_credential_literal

_OFF = "(?!--?(?:no|skip)-)"  # "--no-auth" and "--skip-auth" take no value.
_SECRET_FLAG = (_OFF + r"--?[\w-]{0,64}"
                r"(?:pass(?:word|wd|phrase|code)?|pwd|auth|secret|token|(?:access|api|private)-?key)")
# Every repeat is bounded, so a long text cannot make the search slow.
_NAMED = re.compile(
    # DB_PASSWORD=x, storePassword: x
    r"(?i)(?:pass(?:word|wd|phrase|code)|secret|token|(?:access|api|encryption|private|signing)[-_]?key|credentials?|bearer)"
    r"[\w-]{0,64}[\"']?\s{0,8}[=:]\s{0,64}\S"
    # _authToken x, but not the ordinary words "secretary" and "tokenizer"
    r"|(?:pass(?:word|wd|phrase|code)|(?:secret|token)s?(?-i:(?![a-z]))|(?:access|api|encryption|private|signing)[-_]?key"
    r"|credentials?|bearer)[\w-]{0,64}[\"']?[^\S\n]{1,8}\S"
    # storepass=x and auth: x, but not a count such as "Tests pass: 12", or $PWD:/work
    r"|(?!(?<![\w-])(?:pass|auth)\s{0,8}:\s{1,8}\d{1,4}(?:[\s,;)/]|$))"
    r"(?:pass|(?<!\$)pwd|auth|authorization)[\"']?\s{0,8}[=:]\s{0,64}\S"
    # -storepass x, --basic-auth x
    rf"|(?<![\w-]){_OFF}--?[\w-]{{0,64}}(?:pass|pwd|auth)[=\s]{{1,8}}[^\s-]"
    # '--password', 'x' in a printed list of arguments
    rf"|(?<![\w-]){_SECRET_FLAG}[\"'],\s{{0,8}}[\"'][^\s\"'-]"
    # the same in a list without quotes, as Java prints it, or with quotes around one of the two
    rf"|[\[,]\s{{0,8}}[\"']?{_SECRET_FLAG}[\"']?,\s{{0,8}}[\"']?[^\s\"',\]-]"
    r"|\b(?:sshpass|login)(?=\s)[^\n|;&]{0,200}?\s-p[=\s]{0,8}\S"
    r"|\b(?:sshpass|login)[\"']?,[^\n|;&]{0,200}?[\s\"',]-p(?:[\"']?,\s{0,8}[\"']?)?[^\s\"',\]-]"
    # -u name:x, but not the numeric -u 1000:1000
    r"|(?<!\S)(?:-u|--user|--proxy-user)[=\s]{0,8}[\"']?(?!\d{1,10}:\d{1,10}(?!\S))[^\s:\"']{1,256}:\S"
    r"|[\[,]\s{0,8}[\"']?(?:-u|(?:-u|--user|--proxy-user)(?:=|[\"']?,\s{0,8}[\"']?))(?!=|\d{1,10}:\d{1,10}[\s\"',\]])[^\s:\"',\]]{1,256}:[^\s\"',\]]"
    r"|://[^/\s:@]{1,256}:[^/\s@]{1,256}@")

# A parser that names a symbol, a word of the language or a position: Unexpected token '}' and Unexpected token (3:10)
_PARSER_ERROR = re.compile(
    r"(?i)\bunexpected token (?=(?:([\"'`])(?:[^\w\s]{1,3}|(?-i:async|await|case|catch|class|const|default|else|export|extends"
    r"|finally|for|function|if|import|in|let|new|return|static|this|throw|try|typeof|var|while|with|yield))\1"
    r"|[^\w\s=:]{1,3}|\(\d{1,6}:\d{1,6}\))(?:[\s,.]|$))")
_PRIVATE_KEY = re.compile(r"-----(BEGIN|END)[A-Z ]{0,40} PRIVATE KEY")
_OPEN_END = re.compile(r"[=:|>\\]\s{0,8}$")  # The value may follow on the next line.
WITHHELD = "[withheld: credential-like text]"


def shows_credential(text: str) -> bool:
    text = _PARSER_ERROR.sub("unexpected ", text)
    return bool(contains_credential_literal(text) or _TOKEN_PREFIX_RE.search(text) or _NAMED.search(text))


def withhold_lines(text: str) -> str:
    """Replace every line that may show a credential, so the rest of a build's output stays readable."""
    lines = text.split("\n")
    filled = [number for number, line in enumerate(lines) if line.strip()]
    hidden: set[int] = set()
    for number, after in zip(filled, filled[1:]):
        line, following = lines[number], lines[after]
        if shows_credential(line):
            hidden.add(number)
        if number in hidden:
            last = line.split()[-1]
            if _OPEN_END.search(line) or (not shows_credential(last) and shows_credential(f"{last}\n{following}")):
                hidden.add(after)
        elif shows_credential(f"{line}\n{following}") and not shows_credential(following):
            hidden.update((number, after))
    if filled and shows_credential(lines[filled[-1]]):
        hidden.add(filled[-1])
    marks = [(number, match[1]) for number, line in enumerate(lines) for match in _PRIVATE_KEY.finditer(line)]
    for at, (number, mark) in enumerate(marks):  # The other end of a key can be missing.
        if mark == "BEGIN":
            hidden.update(range(number, marks[at + 1][0] + 1 if at + 1 < len(marks) else len(lines)))
        elif at == 0:
            hidden.update(range(number + 1))
    return "\n".join(WITHHELD if number in hidden else line for number, line in enumerate(lines))
