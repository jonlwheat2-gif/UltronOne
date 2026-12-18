from __future__ import annotations

import pytest
from fastapi import HTTPException, Request, WebSocketDisconnect

import backend.main as main
from backend.runtime_security import host_allowed, origin_allowed, validate_bind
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
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert response.status_code == 200, response.text
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"

    rejected = client.options(
        "/api/chat",
        headers={"Origin": "https://untrusted.invalid", "Access-Control-Request-Method": "POST"},
    )
    assert rejected.headers.get("access-control-allow-origin") != "https://untrusted.invalid"


def test_host_origin_guards_and_security_headers(client) -> None:
    hostile_host = client.get("/api/health", headers={"Host": "attacker.invalid"})
    assert hostile_host.status_code == 403
    hostile_origin = client.get("/api/health", headers={"Origin": "https://attacker.invalid"})
    assert hostile_origin.status_code == 403

    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["cache-control"] == "no-store"
    assert host_allowed("127.0.0.1:8765")
    assert host_allowed("[::1]:8765")
    assert not host_allowed("attacker.invalid")
    assert not origin_allowed("https://attacker.invalid", "127.0.0.1:8765")


def test_browser_header_cannot_impersonate_native_shell(client) -> None:
    response = client.get("/api/desktop/status", headers={"X-Ultron-Native": "1"})
    assert response.status_code == 200
    assert response.json()["native_shell"] is False


def test_websocket_authenticates_before_manager_registration(client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "API_TOKEN", "expected-test-token")
    baseline = len(main.manager.connections)
    local_headers = {"Host": "127.0.0.1:8765"}
    with client.websocket_connect("/ws", headers=local_headers) as socket:
        assert len(main.manager.connections) == baseline
        socket.send_json({"type": "auth", "token": "wrong"})
        with pytest.raises(WebSocketDisconnect):
            socket.receive_json()
        assert len(main.manager.connections) == baseline

    with client.websocket_connect("/ws", headers=local_headers) as socket:
        socket.send_json({"type": "auth", "token": "expected-test-token"})
        assert socket.receive_json()["type"] == "connected"
        assert len(main.manager.connections) == baseline + 1
    assert len(main.manager.connections) == baseline


def test_websocket_accepts_authorization_handshake_header(client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "API_TOKEN", "expected-test-token")
    with client.websocket_connect(
        "/ws",
        headers={"Host": "127.0.0.1:8765", "Authorization": "Bearer expected-test-token"},
    ) as socket:
        assert socket.receive_json()["type"] == "connected"


def test_websocket_rejects_untrusted_origin_before_accept(client) -> None:
    with pytest.raises(WebSocketDisconnect) as rejected:
        with client.websocket_connect(
            "/ws",
            headers={"Host": "127.0.0.1:8765", "Origin": "https://attacker.invalid"},
        ):
            pass
    assert rejected.value.code == 1008


def test_non_loopback_bind_requires_token_and_host_allowlist() -> None:
    validate_bind("127.0.0.1", "", frozenset())
    with pytest.raises(ValueError, match="API_TOKEN"):
        validate_bind("0.0.0.0", "", frozenset())
    with pytest.raises(ValueError, match="ALLOWED_HOSTS"):
        validate_bind("0.0.0.0", "x" * 32, frozenset())
    validate_bind("0.0.0.0", "x" * 32, frozenset({"assistant.example.com"}))
