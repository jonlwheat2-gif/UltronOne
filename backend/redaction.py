"""Bounded, pattern-based secret redaction for provider and tool trust boundaries.

This module deliberately does not read environment files, credential files, or the
process environment. Callers can supply exact credentials they already possess.
Pattern redaction is defense in depth, not a guarantee that every secret format is
recognized; sensitive tool arguments still require exact-review discipline.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

HIDDEN = "••••"
MAX_REDACTION_INPUT = 1_000_000
_REDACTION_LIMIT_MESSAGE = "[hidden: redaction input limit exceeded]"

# Common credential formats. These expressions use bounded character classes and
# no nested ambiguous repetition, so hostile long lines do not cause quadratic
# backtracking.
_CREDENTIAL_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    for pattern, ignore_case in (
        (r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", False),
        (r"\b(?:sk|rk|pk)-[A-Za-z0-9_-]{16,}", False),
        (r"\bnvapi-[A-Za-z0-9_-]{20,}", False),
        (r"\brm-[A-Za-z0-9_-]{16,}", False),
        (r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}", False),
        (r"\bAKIA[0-9A-Z]{16}\b", False),
        (r"\bAIza[0-9A-Za-z_-]{35}\b", False),
        (r"\bxox[abpr]-[A-Za-z0-9-]{10,}", False),
        (r"\b\d{8,10}:AA[A-Za-z0-9_-]{30,}", False),
        (r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}", False),
    )
)
# The private-key expression needs DOTALL; the other expressions deliberately do
# not, preventing a credential pattern from consuming unrelated following lines.
_CREDENTIAL_PATTERNS = (
    re.compile(_CREDENTIAL_PATTERNS[0].pattern, re.DOTALL),
    *_CREDENTIAL_PATTERNS[1:],
)

_STRONG_NAME_PARTS = frozenset({
    "PASSWORD", "PASSWD", "PASSPHRASE", "PASSCODE", "SECRET", "SECRETS",
    "TOKEN", "CREDENTIAL", "CREDENTIALS", "AUTHORIZATION", "BEARER",
    "APIKEY", "COOKIE",
})
_KEY_QUALIFIERS = frozenset({
    "API", "SECRET", "PRIVATE", "ACCESS", "CLIENT", "SIGNING",
    "ENCRYPTION", "MASTER", "AUTH", "ACCOUNT",
})
_NAME_SPLIT = re.compile(r"[^A-Za-z0-9]+|(?<=[a-z])(?=[A-Z])")


def _name_parts(name: str) -> list[str]:
    return [part.upper() for part in _NAME_SPLIT.split(name or "") if part]


def _secret_name(name: str) -> bool:
    """Match credential names by whole parts, not substrings such as monKEY."""
    parts = _name_parts(name)
    if any(part in _STRONG_NAME_PARTS for part in parts):
        return True
    for index, part in enumerate(parts):
        if part == "KEY" and index and parts[index - 1] in _KEY_QUALIFIERS:
            return True
        if part in {"ID", "COOKIE", "TOKEN"} and index and parts[index - 1] == "SESSION":
            return True
    return False


_JSON_FIELD = re.compile(
    r"(?P<prefix>\"(?P<name>[A-Za-z0-9_.-]+)\"\s*:\s*\")"
    r"(?P<value>(?:\\.|[^\"\\])*)(?P<suffix>\")"
)
_ENV_LINE = re.compile(
    r"^(?P<prefix>[ \t]*(?:export[ \t]+)?)(?P<name>[A-Za-z0-9_.-]+)"
    r"(?P<separator>[ \t]*=)(?P<value>[^\r\n]*)(?P<ending>\r?\n?)$"
)
_LABELLED = re.compile(
    r"(?i)\b(?P<name>password|passcode|passwd|pwd|pin|cvv|cvc|secret|token|"
    r"api[ _-]?key|access[ _-]?token|auth[ _-]?token|refresh[ _-]?token)"
    r"(?P<separator>\s*(?:is|:|=|-)\s*)(?P<value>[^\s&]+)"
)
_OTP = re.compile(
    r"(?i)\b(?P<name>otp|one[- ]time|verification|security|login|sign[- ]?in|"
    r"auth\w*|confirmation)\b(?P<middle>[^.\n\d]{0,40}?)\b(?P<value>\d{4,8})\b"
)
_COOKIE_HEADER = re.compile(r"(?im)^(?P<prefix>[ \t]*(?:set-)?cookie[ \t]*:[ \t]*).*$")
_COOKIE_PAIR = re.compile(
    r"(?i)\b(?P<name>sessionid|session_id|sid|hsid|ssid|apisid|sapisid|"
    r"__secure-[a-z0-9_-]+|xs|s|nid|launch_token|connect\.sid|csrf_token|"
    r"csrftoken|_gh_sess|__requestverificationtoken)"
    r"(?P<separator>\s*=\s*)(?P<value>[^;&\s\"']+)"
)
_COOKIE_TOKEN = re.compile(r"^[A-Za-z0-9._~+/=-]+$")
_BEARER = re.compile(r"(?i)\b(?P<prefix>bearer[ \t]+)(?P<value>[A-Za-z0-9._~+/=-]{8,})")
_AUTH_HEADER = re.compile(r"(?im)^(?P<prefix>[ \t]*authorization[ \t]*:[ \t]*).+$")
_QUERY_PARAM = re.compile(
    r"(?i)(?P<prefix>[?&](?:access_token|refresh_token|id_token|api_key|apikey|key|"
    r"token|password|passwd|secret|session|sessionid|auth|authorization|cookie)=)"
    r"(?P<value>[^&#\s]+)"
)
_URL_USERINFO = re.compile(r"(?i)(?P<prefix>\bhttps?://)[^/\s:@]+:[^/\s@]+@")
_CARD = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")


def _cookie_value(value: str) -> bool:
    if not _COOKIE_TOKEN.fullmatch(value):
        return False
    has_digit = any(character.isdigit() for character in value)
    has_alpha = any(character.isalpha() for character in value)
    return (has_digit and has_alpha) or len(value) >= 16


def _credential_value(value: str) -> bool:
    if any(character.isdigit() for character in value):
        return True
    if value != value.lower() and value != value.upper():
        return True
    return len(value) >= 32


def _luhn(digits: str) -> bool:
    total = 0
    alternate = False
    for character in reversed(digits):
        digit = int(character)
        if alternate:
            digit = digit * 2 - 9 if digit > 4 else digit * 2
        total += digit
        alternate = not alternate
    return total % 10 == 0


def _card(match: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", match.group(0))
    return HIDDEN if 13 <= len(digits) <= 19 and _luhn(digits) else match.group(0)


def _redact_environment_lines(text: str) -> str:
    if "=" not in text:
        return text
    output: list[str] = []
    for line in text.splitlines(keepends=True):
        match = _ENV_LINE.match(line)
        if match and _secret_name(match.group("name")):
            output.append(
                f"{match.group('prefix')}{match.group('name')}"
                f"{match.group('separator')}{HIDDEN}{match.group('ending')}"
            )
        else:
            output.append(line)
    # splitlines returns no item for an empty input, handled by the caller.
    return "".join(output)


def redact_text(
    value: str,
    *,
    secret_values: Iterable[str] = (),
    maximum: int | None = None,
) -> str:
    """Redact common secrets and optional exact values from untrusted text.

    Input above 1,000,000 characters is withheld in full rather than returning a
    truncated fragment that might contain part of a credential. ``maximum`` is
    applied only after redaction. No files or environment variables are read.
    """
    if not isinstance(value, str) or not value:
        return value if isinstance(value, str) else ""
    if len(value) > MAX_REDACTION_INPUT:
        return _REDACTION_LIMIT_MESSAGE

    exact_values = sorted(
        {item for item in secret_values if isinstance(item, str) and item},
        key=len,
        reverse=True,
    )
    text = value
    if exact_values:
        # One substitution pass never rescans its own replacement markers.
        exact = re.compile("|".join(re.escape(item) for item in exact_values))
        text = exact.sub(lambda _match: HIDDEN, text)
    for pattern in _CREDENTIAL_PATTERNS:
        text = pattern.sub(HIDDEN, text)

    def json_field(match: re.Match[str]) -> str:
        if not _secret_name(match.group("name")) or not match.group("value"):
            return match.group(0)
        return f"{match.group('prefix')}{HIDDEN}{match.group('suffix')}"

    text = _JSON_FIELD.sub(json_field, text)
    text = _redact_environment_lines(text)
    text = _COOKIE_HEADER.sub(lambda match: f"{match.group('prefix')}{HIDDEN}", text)
    text = _COOKIE_PAIR.sub(
        lambda match: (
            f"{match.group('name')}{match.group('separator')}{HIDDEN}"
            if _cookie_value(match.group("value")) else match.group(0)
        ),
        text,
    )
    text = _BEARER.sub(
        lambda match: (
            f"{match.group('prefix')}{HIDDEN}"
            if _credential_value(match.group("value")) else match.group(0)
        ),
        text,
    )
    text = _LABELLED.sub(
        lambda match: f"{match.group('name')}{match.group('separator')}{HIDDEN}",
        text,
    )
    text = _OTP.sub(
        lambda match: f"{match.group('name')}{match.group('middle')}{HIDDEN}",
        text,
    )
    # Headers and query values run last so earlier labelled-value matching cannot
    # consume the remainder of an Authorization header or URL.
    text = _AUTH_HEADER.sub(lambda match: f"{match.group('prefix')}{HIDDEN}", text)
    text = _QUERY_PARAM.sub(lambda match: f"{match.group('prefix')}{HIDDEN}", text)
    text = _URL_USERINFO.sub(lambda match: f"{match.group('prefix')}{HIDDEN}@", text)
    text = _CARD.sub(_card, text)

    if maximum is not None:
        if maximum < 0:
            raise ValueError("maximum must not be negative")
        if len(text) > maximum:
            suffix = "…[truncated]"
            return text[:max(0, maximum - len(suffix))] + suffix if maximum >= len(suffix) else text[:maximum]
    return text
