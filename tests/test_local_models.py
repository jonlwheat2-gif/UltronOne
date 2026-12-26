from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

import backend.providers.local_models as local_models
from backend.network import OutboundTarget
from backend.providers.local_models import (
    MAX_JSON_DEPTH,
    MAX_RESPONSE_BYTES,
    LocalModelError,
    inspect_local_runtime,
    normalize_compatible_inventory,
    normalize_ollama_inventory,
)


def ollama_tags() -> dict:
    return {
        "models": [
            {
                "name": "alpha:7b",
                "model": "alpha:7b",
                "size": 1024,
                "modified_at": "2026-01-02T03:04:05Z",
                "details": {
                    "family": "alpha",
                    "parameter_size": "7B",
                    "quantization_level": "Q4_K_M",
                },
            },
            {
                "name": "beta",
                "model": "beta-long",
                "size": "2048",
                "details": {"family": "beta"},
            },
            {"name": "bad\nidentity", "size": 1},
        ]
    }


def ollama_running() -> dict:
    return {
        "models": [
            {
                "name": "alpha:7b",
                "size_vram": 512,
                "expires_at": "2026-01-02T04:04:05Z",
                "details": {"parameter_size": "7B"},
            },
            {"name": "running-only"},
        ]
    }


def test_ollama_inventory_normalizes_installed_and_running_metadata() -> None:
    result = normalize_ollama_inventory(ollama_tags(), ollama_running())
    assert result["model_count"] == 2
    assert result["running_count"] == 2
    assert result["running_state"] == "reported"
    assert [item["id"] for item in result["models"]] == ["alpha:7b", "beta"]
    alpha, beta = result["models"]
    assert alpha["running"] is True
    assert alpha["size_bytes"] == 1024
    assert alpha["size_vram_bytes"] == 512
    assert alpha["expires_at"] == "2026-01-02T04:04:05Z"
    assert alpha["parameter_size"] == "7B"
    assert alpha["quantization_level"] == "Q4_K_M"
    assert beta["running"] is False
    assert beta["size_bytes"] == 2048
    assert all(value is None for value in alpha["capabilities"].values())
    assert alpha["capability_source"] == "unknown"
    assert "running-only" in result["warnings"][0]


def test_inventory_bounds_and_unknown_running_state() -> None:
    tags = {"models": [{"name": f"model-{index}"} for index in range(205)]}
    result = normalize_ollama_inventory(tags, None)
    assert result["model_count"] == 200
    assert result["running_count"] is None
    assert result["running_state"] == "unavailable"
    assert result["truncated"] is True
    assert all(item["running"] is None for item in result["models"])

    compatible = normalize_compatible_inventory({
        "data": [{
            "id": "local-model",
            "context_length": 4096,
            "capabilities": {"tools": True},
        }]
    })
    assert compatible["scope"] == "openai_compatible_catalog"
    assert compatible["running_count"] is None
    assert compatible["models"][0]["running"] is None
    assert compatible["models"][0]["context_length"] == 4096
    assert compatible["models"][0]["capabilities"]["tools"] is True
    assert compatible["models"][0]["capabilities"]["vision"] is None
    assert "unknown" in compatible["warnings"][0]


class FakeResponse:
    def __init__(self, body, *, status_code: int = 200, chunks: list[bytes] | None = None) -> None:
        self.body = body
        self.status_code = status_code
        self.chunks = chunks

    async def aiter_bytes(self):
        if self.chunks is not None:
            for chunk in self.chunks:
                yield chunk
        elif isinstance(self.body, bytes):
            yield self.body
        else:
            yield json.dumps(self.body).encode()


class FakeStream:
    def __init__(self, response: FakeResponse | Exception) -> None:
        self.response = response

    async def __aenter__(self) -> FakeResponse:
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    async def __aexit__(self, *args) -> None:
        return None


def fake_client(monkeypatch: pytest.MonkeyPatch, responses: dict[str, FakeResponse | Exception]):
    calls: list[dict] = []

    class FakeClient:
        def __init__(self, **kwargs) -> None:
            calls.append({"kind": "init", **kwargs})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            return None

        def stream(self, method: str, url: str, headers: dict[str, str]) -> FakeStream:
            calls.append({"kind": "request", "method": method, "url": url, "headers": headers})
            return FakeStream(responses[url])

    monkeypatch.setattr(local_models.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(local_models, "PinnedHTTPTransport", lambda target: target)
    return calls


def loopback_target(monkeypatch: pytest.MonkeyPatch) -> None:
    async def target(url: str, *, allow_private: bool = False) -> OutboundTarget:
        return OutboundTarget("127.0.0.1", 11434, ("127.0.0.1",))

    monkeypatch.setattr(local_models, "validate_outbound_url", target)


@pytest.mark.asyncio
async def test_ollama_http_inspection_is_pinned_read_only_and_redacted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loopback_target(monkeypatch)
    calls = fake_client(monkeypatch, {
        "http://127.0.0.1:11434/api/tags": FakeResponse(ollama_tags()),
        "http://127.0.0.1:11434/api/ps": FakeResponse(ollama_running()),
    })
    result = await inspect_local_runtime(
        runtime="ollama",
        base_url="http://127.0.0.1:11434/v1",
        api_key="inventory-secret",
    )
    requests = [call for call in calls if call["kind"] == "request"]
    assert [call["method"] for call in requests] == ["GET", "GET"]
    assert [call["url"] for call in requests] == [
        "http://127.0.0.1:11434/api/tags",
        "http://127.0.0.1:11434/api/ps",
    ]
    assert all(call["headers"]["Authorization"] == "Bearer inventory-secret" for call in requests)
    assert all(call["headers"]["Accept-Encoding"] == "identity" for call in requests)
    init = next(call for call in calls if call["kind"] == "init")
    assert init["follow_redirects"] is False
    assert init["trust_env"] is False
    assert init["timeout"].connect == 8.0
    assert result["running_count"] == 2
    assert "inventory-secret" not in json.dumps(result)
    assert "No automatic scan, startup, pull, deletion, or model call" in result["note"]


@pytest.mark.asyncio
async def test_ollama_short_inventory_address_uses_the_same_normalized_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loopback_target(monkeypatch)
    calls = fake_client(monkeypatch, {
        "http://localhost:11434/api/tags": FakeResponse(ollama_tags()),
        "http://localhost:11434/api/ps": FakeResponse(ollama_running()),
    })
    result = await inspect_local_runtime(
        runtime="ollama",
        base_url="localhost:11434",
    )
    requests = [call for call in calls if call["kind"] == "request"]
    assert [call["url"] for call in requests] == [
        "http://localhost:11434/api/tags",
        "http://localhost:11434/api/ps",
    ]
    assert result["model_count"] == 2
    assert "startup" in result["note"]


@pytest.mark.asyncio
async def test_running_state_failure_degrades_without_false_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loopback_target(monkeypatch)
    fake_client(monkeypatch, {
        "http://127.0.0.1:11434/api/tags": FakeResponse(ollama_tags()),
        "http://127.0.0.1:11434/api/ps": FakeResponse({}, status_code=404),
    })
    result = await inspect_local_runtime(
        runtime="ollama",
        base_url="http://127.0.0.1:11434/v1",
    )
    assert result["model_count"] == 2
    assert result["running_count"] is None
    assert result["running_state"] == "unavailable"
    assert all(item["running"] is None for item in result["models"])
    assert "Running-model state unavailable" in result["warnings"][-1]
    assert "not found" in result["warnings"][-1]

    fake_client(monkeypatch, {
        "http://127.0.0.1:11434/api/tags": FakeResponse(ollama_tags()),
        "http://127.0.0.1:11434/api/ps": httpx.TimeoutException("timeout"),
    })
    timed_out = await inspect_local_runtime(
        runtime="ollama",
        base_url="http://127.0.0.1:11434/v1",
    )
    assert timed_out["model_count"] == 2
    assert timed_out["running_count"] is None
    assert "timed out" in timed_out["warnings"][-1]

    fake_client(monkeypatch, {
        "http://127.0.0.1:11434/api/tags": FakeResponse(ollama_tags()),
        "http://127.0.0.1:11434/api/ps": httpx.ConnectError("offline"),
    })
    offline = await inspect_local_runtime(
        runtime="ollama",
        base_url="http://127.0.0.1:11434/v1",
    )
    assert offline["model_count"] == 2
    assert offline["running_state"] == "unavailable"
    assert "could not be reached" in offline["warnings"][-1]


@pytest.mark.asyncio
async def test_lm_studio_catalog_does_not_guess_loaded_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loopback_target(monkeypatch)
    calls = fake_client(monkeypatch, {
        "http://127.0.0.1:1234/v1/models": FakeResponse({"data": [{"id": "local-model"}]}),
    })
    result = await inspect_local_runtime(
        runtime="lmstudio",
        base_url="http://127.0.0.1:1234/v1",
    )
    assert result["runtime"] == "lmstudio"
    assert result["model_count"] == 1
    assert result["running_count"] is None
    assert result["models"][0]["running"] is None
    requests = [call for call in calls if call["kind"] == "request"]
    assert len(requests) == 1
    assert requests[0]["url"].endswith("/v1/models")
    assert "Authorization" not in requests[0]["headers"]


@pytest.mark.asyncio
async def test_response_size_status_and_json_errors_are_honest() -> None:
    with pytest.raises(LocalModelError, match="1 MB"):
        await local_models._read_json(FakeResponse(
            b"",
            chunks=[b"x" * (MAX_RESPONSE_BYTES + 1)],
        ))
    with pytest.raises(LocalModelError, match="authentication") as error:
        await local_models._read_json(FakeResponse(b"do-not-reflect-secret", status_code=401))
    assert "do-not-reflect-secret" not in str(error.value)
    with pytest.raises(LocalModelError, match="redirects are refused"):
        await local_models._read_json(FakeResponse({"models": []}, status_code=302))
    with pytest.raises(LocalModelError, match="invalid JSON"):
        await local_models._read_json(FakeResponse(b"not-json"))
    for depth in (MAX_JSON_DEPTH + 1, 2000):
        with pytest.raises(LocalModelError, match="invalid JSON"):
            await local_models._read_json(FakeResponse(b"[" * depth + b"]" * depth))
    bracket_text = "[" * (MAX_JSON_DEPTH + 1)
    assert await local_models._read_json(FakeResponse(
        json.dumps({"models": [], "note": bracket_text}).encode(),
    )) == {"models": [], "note": bracket_text}


@pytest.mark.asyncio
async def test_inventory_always_rejects_public_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    async def public_target(url: str, *, allow_private: bool = False) -> OutboundTarget:
        return OutboundTarget("provider.invalid", 443, ("93.184.216.34",))

    monkeypatch.setattr(local_models, "validate_outbound_url", public_target)
    monkeypatch.setattr(
        local_models.httpx,
        "AsyncClient",
        lambda **kwargs: pytest.fail("HTTP must not be constructed for a public inventory target"),
    )
    with pytest.raises(LocalModelError, match="Local-only") as error:
        await inspect_local_runtime(
            runtime="ollama",
            base_url="https://provider.invalid/v1",
        )
    assert error.value.status_code == 403


def test_inventory_route_maps_policy_and_payload_errors(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def public_target(url: str, *, allow_private: bool = False) -> OutboundTarget:
        return OutboundTarget("provider.invalid", 443, ("93.184.216.34",))

    monkeypatch.setattr(local_models, "validate_outbound_url", public_target)
    response = client.post("/api/providers/local-models", json={
        "runtime": "ollama",
        "base_url": "https://provider.invalid/v1",
    })
    assert response.status_code == 403
    assert "Local-only" in response.json()["detail"]
    unsupported = client.post("/api/providers/local-models", json={
        "runtime": "automatic-cloud",
        "base_url": "http://127.0.0.1:11434/v1",
    })
    assert unsupported.status_code == 422


@pytest.mark.asyncio
async def test_private_lan_inventory_requires_separate_opt_in() -> None:
    with pytest.raises(LocalModelError, match="Private/LAN") as error:
        await inspect_local_runtime(
            runtime="ollama",
            base_url="http://192.168.1.20:11434/v1",
            allow_private_network=False,
        )
    assert error.value.status_code == 400
