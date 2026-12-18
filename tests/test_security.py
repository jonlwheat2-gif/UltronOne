from __future__ import annotations

import pytest
from fastapi import HTTPException, Request

import backend.main as main
from backend.security import CredentialVault


def request_with_authorization(value: str) -> Request:
    return Request({
        "type": "http",
        "method": "GET",
        "path": "/api/health",
        "headers": [(b"authorization", value.encode())],
    })


@pytest.mark.asyncio
async def test_native_api_token_is_required_when_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "API_TOKEN", "expected-test-token")
    with pytest.raises(HTTPException) as missing:
        await main.require_api_token(request_with_authorization(""))
    assert missing.value.status_code == 401
    with pytest.raises(HTTPException) as wrong:
        await main.require_api_token(request_with_authorization("Bearer wrong"))
    assert wrong.value.status_code == 401
    await main.require_api_token(request_with_authorization("Bearer expected-test-token"))


def test_local_credential_key_survives_runtime_restart(tmp_path) -> None:
    first = CredentialVault(tmp_path)
    ciphertext = first.encrypt("persisted-provider-key")
    second = CredentialVault(tmp_path)
    assert second.decrypt(ciphertext) == "persisted-provider-key"


def test_native_cors_preflight(client) -> None:
    response = client.options(
        "/api/chat",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type,x-ultron-native",
        },
    )
    assert response.status_code == 200, response.text
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"

    rejected = client.options(
        "/api/chat",
        headers={"Origin": "https://untrusted.invalid", "Access-Control-Request-Method": "POST"},
    )
    assert rejected.headers.get("access-control-allow-origin") != "https://untrusted.invalid"
