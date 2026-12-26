from __future__ import annotations

import json
import time

import pytest

from backend.redaction import HIDDEN, MAX_REDACTION_INPUT, redact_text
from backend.tools import serialize_tool_result


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Meeting at 10:30 on 12 March 2026",
        "s = 5",
        "xs = [1,2,3]",
        "keyboard=US layout",
        "author=Jane Austen",
        "monkey=3 bananas",
        "primary_key=order_id",
        "sort_key=name",
        "sid: 7",
        "nid = 2",
        "bearer certificates are bonds",
        "The author of the keynote wrote a monkey story",
        "Order 1234567812345678 shipped",
    ],
)
def test_ordinary_text_is_not_over_redacted(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize(
    "secret",
    [
        "sk-or-v1-abcdefghijklmnopqrstuvwx",
        "nvapi-AbCdEfGhIjKlMnOpQrStUvWx12",
        "1234567890:AAHabcdefghijklmnopqrstuvwxyz0123456",
        "ghp_abcdefghijklmnopqrstuvwxyz0123",
        "AKIAABCDEFGHIJKLMNOP",
        "xoxb-abcdefghijklmnop",
        "eyJabcdefghijk.abcdefghijk.abcdefghijk",
        "-----BEGIN PRIVATE KEY-----\nabc123\n-----END PRIVATE KEY-----",
    ],
)
def test_common_credential_formats_are_hidden(secret: str) -> None:
    result = redact_text(f"before {secret} after")
    assert secret not in result
    assert HIDDEN in result


def test_labelled_otp_and_luhn_card_values_are_hidden() -> None:
    result = redact_text(
        "password: hunter2! OTP is 482913 card 4111 1111 1111 1111"
    )
    assert "hunter2" not in result
    assert "482913" not in result
    assert "4111 1111" not in result


def test_json_env_cookie_bearer_and_url_secrets_are_hidden() -> None:
    source = (
        '{"api_key":"secret-val-123","username":"admin","launch_token":"token-12345"}\n'
        "OPENAI_API_KEY=sk-123456789\nULTRON_PROVIDER=custom\n"
        "Cookie: a=b; sessionid=abc123def456; c=d\n"
        "Set-Cookie: SID=xyz789abc; Path=/; HttpOnly\n"
        "xs=abc123def456\n"
        "Authorization: Bearer abc123def456ghi\n"
        "https://api.example.com/data?access_token=secret123&key=abc456&user=bob\n"
        "https://user:password@example.com/private"
    )
    result = redact_text(source)
    for secret in (
        "secret-val-123", "token-12345", "sk-123456789", "abc123def456",
        "xyz789abc", "abc123def456ghi", "secret123", "abc456", "user:password",
    ):
        assert secret not in result
    assert '"username":"admin"' in result
    assert "ULTRON_PROVIDER=custom" in result
    assert "user=bob" in result
    assert "https://••••@example.com/private" in result


def test_short_or_ordinary_cookie_and_bearer_values_remain_readable() -> None:
    assert redact_text("Bearer abc") == "Bearer abc"
    assert redact_text("Bearer certificates") == "Bearer certificates"
    assert redact_text("xs=abc123def456") == f"xs={HIDDEN}"
    assert redact_text("xs=5") == "xs=5"


def test_exact_supplied_credentials_are_hidden_without_reading_files() -> None:
    secret = "short"
    other = "value.with[regex]-characters-123"
    result = redact_text(
        f"short and {other}", secret_values=(secret, other)
    )
    assert secret not in result.replace(HIDDEN, "")
    assert other not in result
    assert result.count(HIDDEN) == 2


def test_redaction_limit_fails_closed_and_output_cap_follows_redaction() -> None:
    assert redact_text("x" * (MAX_REDACTION_INPUT + 1)) == "[hidden: redaction input limit exceeded]"
    result = redact_text("prefix api_key=abc123def456 " + "x" * 100, maximum=40)
    assert "abc123def456" not in result
    assert len(result) <= 40


def test_long_hostile_line_is_bounded_and_real_secret_is_still_hidden() -> None:
    line = "KEYa" * 10_000 + "\nAPI_KEY=abcd1234efgh5678\n" + "y" * 20_000
    started = time.monotonic()
    result = redact_text(line)
    assert time.monotonic() - started < 2.0
    assert "abcd1234efgh5678" not in result
    assert f"API_KEY={HIDDEN}" in result


def test_tool_serialization_redacts_before_storage_and_truncation() -> None:
    secret = "vault-secret-with-+-characters"
    result = serialize_tool_result(
        {"token": "json-token-123", "nested": f"key {secret}", "ok": True},
        secret_values=(secret,),
    )
    assert secret not in result
    assert "json-token-123" not in result
    assert json.loads(result)["ok"] is True
    long_result = serialize_tool_result("x" * 20_000)
    assert len(long_result) == 16_000 + len("…[truncated]")
    assert long_result.endswith("…[truncated]")
