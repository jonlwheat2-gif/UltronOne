from __future__ import annotations

import asyncio
import json

import httpcore
import pytest
from fastapi.testclient import TestClient

import backend.network as network
from backend.network import (
    NetworkPolicyError,
    OutboundTarget,
    PinnedNetworkBackend,
    validate_outbound_url,
    validate_url_syntax,
)
from backend.providers import ProviderConfig, adapter_for


@pytest.mark.asyncio
async def test_loopback_model_endpoint_is_allowed_without_lan_opt_in() -> None:
    url = "http://127.0.0.1:11434/v1"
    validate_url_syntax(url)
    await validate_outbound_url(url)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/v1",
        "http://192.168.1.20:1234/v1",
        "https://192.168.1.20:1234/v1",
        "http://169.254.169.254/latest/meta-data",
        "http://[::ffff:169.254.169.254]/latest/meta-data",
        "https://user:password@example.com/v1",
        "https://example.com\\@127.0.0.1/v1",
        "https://example.com/\n@v1",
        "https://[64:ff9b::169.254.169.254]/v1",
        "https://[64:ff9b:1::1]/v1",
        "https://[2001::1]/v1",
        "https://[2002::1]/v1",
        "https://[fd00:ec2::254]/v1",
    ],
)
async def test_unsafe_provider_destinations_are_rejected(url: str) -> None:
    with pytest.raises(NetworkPolicyError):
        await validate_outbound_url(url)


@pytest.mark.asyncio
async def test_private_lan_endpoint_requires_and_honors_explicit_opt_in() -> None:
    url = "https://192.168.1.20:1234/v1"
    with pytest.raises(NetworkPolicyError, match="private-network"):
        await validate_outbound_url(url)
    await validate_outbound_url(url, allow_private=True)


@pytest.mark.asyncio
async def test_metadata_address_is_blocked_even_with_private_opt_in() -> None:
    with pytest.raises(NetworkPolicyError, match="blocked"):
        await validate_outbound_url("http://169.254.169.254", allow_private=True)


@pytest.mark.asyncio
async def test_dns_results_are_classified_before_a_request(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve_private(hostname: str, port: int) -> set[str]:
        return {"192.168.1.44"}

    monkeypatch.setattr(network, "_resolve_addresses", resolve_private)
    with pytest.raises(NetworkPolicyError, match="private-network"):
        await validate_outbound_url("https://models.example.com/v1")
    await validate_outbound_url("https://models.example.com/v1", allow_private=True)


@pytest.mark.asyncio
async def test_localhost_name_cannot_resolve_to_a_public_address(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve_public(hostname: str, port: int) -> set[str]:
        return {"93.184.216.34"}

    monkeypatch.setattr(network, "_resolve_addresses", resolve_public)
    with pytest.raises(NetworkPolicyError):
        await validate_outbound_url("http://localhost:11434/v1")


def test_private_network_choice_is_validated_and_returned_without_a_key(client: TestClient) -> None:
    payload = {
        "name": "Owned LAN model policy test",
        "kind": "openai_compatible",
        "base_url": "https://192.168.1.20:1234/v1",
        "model": "local-model",
        "allow_private_network": False,
    }
    rejected = client.post("/api/providers", json=payload)
    assert rejected.status_code == 400

    payload["allow_private_network"] = True
    created = client.post("/api/providers", json=payload)
    assert created.status_code == 201, created.text
    provider = created.json()["provider"]
    assert provider["allow_private_network"] is True
    assert provider["has_key"] is False
    assert client.delete(f"/api/providers/{provider['id']}").status_code == 200


@pytest.mark.asyncio
async def test_dns_validation_returns_only_the_validated_connection_target(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve(hostname: str, port: int) -> set[str]:
        assert (hostname, port) == ("models.example.com", 443)
        return {"93.184.216.35", "93.184.216.34"}

    monkeypatch.setattr(network, "_resolve_addresses", resolve)
    target = await validate_outbound_url("https://models.example.com/v1")
    assert target == OutboundTarget("models.example.com", 443, ("93.184.216.34", "93.184.216.35"))


@pytest.mark.asyncio
async def test_dns_rejects_a_mixed_public_and_private_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve(hostname: str, port: int) -> set[str]:
        return {"93.184.216.34", "10.0.0.8"}

    monkeypatch.setattr(network, "_resolve_addresses", resolve)
    with pytest.raises(NetworkPolicyError, match="private-network"):
        await validate_outbound_url("https://models.example.com/v1")


class _RecordingBackend(httpcore.AsyncNetworkBackend):
    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    async def connect_tcp(self, host: str, port: int, **kwargs):
        self.calls.append((host, port))
        if len(self.calls) == 1:
            raise httpcore.ConnectError("first validated address unavailable")
        return _RecordingStream()

    async def connect_unix_socket(self, path: str, **kwargs):
        raise AssertionError("Unix sockets must not be used")

    async def sleep(self, seconds: float) -> None:
        return None


class _RecordingStream(httpcore.AsyncNetworkStream):
    def __init__(self) -> None:
        self.tls_hostname: str | None = None

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        self.tls_hostname = server_hostname
        return self


@pytest.mark.asyncio
async def test_pinned_backend_uses_validated_ips_and_never_resolves_again() -> None:
    recorder = _RecordingBackend()
    target = OutboundTarget("models.example.com", 443, ("93.184.216.34", "93.184.216.35"))
    backend = PinnedNetworkBackend(target, recorder)
    stream = await backend.connect_tcp("models.example.com", 443, timeout=2)
    assert isinstance(stream, _RecordingStream)
    assert recorder.calls == [("93.184.216.34", 443), ("93.184.216.35", 443)]

    with pytest.raises(httpcore.ConnectError, match="does not match"):
        await backend.connect_tcp("rebind.example.com", 443, timeout=2)
    assert len(recorder.calls) == 2


@pytest.mark.asyncio
async def test_pinned_tls_connection_preserves_original_sni_hostname() -> None:
    stream = _RecordingStream()

    class SuccessfulBackend(_RecordingBackend):
        async def connect_tcp(self, host: str, port: int, **kwargs):
            self.calls.append((host, port))
            return stream

    successful = SuccessfulBackend()
    target = OutboundTarget("models.example.com", 443, ("93.184.216.34",))
    connection = httpcore.AsyncHTTPConnection(
        origin=httpcore.URL(scheme=b"https", host=b"models.example.com", port=443, target=b"/v1"),
        network_backend=PinnedNetworkBackend(target, successful),
    )
    request = httpcore.Request(
        method=b"POST",
        url=httpcore.URL(scheme=b"https", host=b"models.example.com", port=443, target=b"/v1"),
        headers=[(b"Host", b"models.example.com")],
        content=b"{}",
        extensions={"timeout": {"connect": 2}},
    )
    await connection._connect(request)
    assert stream.tls_hostname == "models.example.com"
    assert successful.calls == [("93.184.216.34", 443)]
    await connection.aclose()


@pytest.mark.asyncio
async def test_real_provider_uses_pinned_loopback_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[bytes] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        requests.append(head)
        length = 0
        for line in head.split(b"\r\n"):
            if line.lower().startswith(b"content-length:"):
                length = int(line.split(b":", 1)[1])
        if length:
            await reader.readexactly(length)
        body = json.dumps({"choices": [{"message": {"content": "Pinned OK"}}]}).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
            + str(len(body)).encode()
            + b"\r\nConnection: close\r\n\r\n"
            + body
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    config = ProviderConfig(
        id="loopback",
        name="Loopback",
        kind="openai_compatible",
        base_url=f"http://localhost:{port}/v1",
        model="test-model",
        api_key="loopback-test-key",
    )
    try:
        response = await adapter_for(config).complete([{"role": "user", "content": "hello"}], [], timeout=5)
    finally:
        server.close()
        await server.wait_closed()
    assert response.content == "Pinned OK"
    assert len(requests) == 1
    assert requests[0].startswith(b"POST /v1/chat/completions HTTP/1.1\r\n")
    assert f"Host: localhost:{port}\r\n".encode() in requests[0]
    assert b"Authorization: Bearer loopback-test-key\r\n" in requests[0]
