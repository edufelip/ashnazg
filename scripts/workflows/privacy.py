"""Common credential detection for lab inputs, receipt keys and display text."""

import base64
import binascii
import re


# A header may contain multiple credentials separated by whitespace or
# semicolons. Withhold the whole field instead of trying to parse its value.
_NAMED = re.compile(
    r"""(?ix)\b(?:(?:proxy[-_]?)?authorization|(?:set[-_]?)?cookie|bearer|
        (?:access|refresh|session|auth|id)?[-_]?token|(?:client[-_]?)?secret|
        password|passwd|passphrase|passcode|(?:api|private|access)[-_]?key|
        credentials?|otp|mfa)\b["']?(?:\s*[:=]\s*|\s+)\S"""
)
# Consume only the scheme. In "Basic: Basic <value>" the first candidate
# is itself a scheme, so the search must also examine that second occurrence.
_BASIC = re.compile(
    r"""(?i)\bbasic\b(?=["']?(?:\s*[:=]\s*|\s+)["']?((?a:[a-z0-9+/_-]+={0,2})))"""
)


def credential_key(name: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", name.casefold())
    return normalized.endswith((
        "authorization", "cookie", "bearer", "token", "secret", "password", "passwd",
        "passphrase", "passcode", "apikey", "privatekey", "accesskey", "credential",
        "credentials", "otp", "mfa",
    ))


def credential_text(text: str) -> bool:
    if _NAMED.search(text):
        return True
    # A standalone label such as "Basic plan" is ordinary UI copy. Recognize
    # encoded user:password pairs and opaque token shapes separately. Explicit
    # Authorization headers above are sensitive regardless of encoding.
    for match in _BASIC.finditer(text):
        value = match[1]
        if len(value) >= 8 and any(ch.isdigit() or ch in "+/=" for ch in value):
            return True
        try:
            decoded = base64.b64decode(value + "=" * (-len(value) % 4), validate=True)
        except (binascii.Error, ValueError):
            continue
        if b":" in decoded:
            return True
    return False
