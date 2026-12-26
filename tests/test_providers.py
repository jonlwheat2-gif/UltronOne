from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

import backend.main as main
from backend.providers import ProviderConfig, ProviderError, adapter_for
from backend.providers.factory import adapter_for as real_adapter_for


@pytest.mark.asyncio
async def test_provider_error_is_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "test-secret-key-that-must-not-leak"

    def unauthorized(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": f"bad credential {secret}"}, request=request)

    transport = httpx.MockTransport(unauthorized)
    monkeypatch.setattr(main, "adapter_for", lambda config: real_adapter_for(config, transport))
    result = await main.test_provider_config(
        ProviderConfig(
            id="test",
            name="Mock provider",
            kind="openai_compatible",
            base_url="https://provider.invalid/v1",
            model="test-model",
            api_key=secret,
        )
    )
    assert result["ok"] is False
    assert secret not in result["error"]
    assert "••••" in result["error"]
    assert "HTTP 401" in result["error"]


def test_ollama_short_payload_is_normalized_before_provider_validation() -> None:
    payload = main.ProviderPayload(
        name="Local Ollama",
        kind="ollama",
        base_url=":11434",
        model="local-model",
    )
    config = main.provider_config(payload, "local-ollama")
    assert config.base_url == "http://localhost:11434/v1"


@pytest.mark.asyncio
async def test_connection_error_is_actionable() -> None:
    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    adapter = adapter_for(
        ProviderConfig(
            id="local",
            name="Local model",
            kind="ollama",
            base_url="http://127.0.0.1:11434/v1",
            model="local-model",
        ),
        httpx.MockTransport(offline),
    )
    with pytest.raises(ProviderError, match="Check the URL"):
        await adapter.complete([{"role": "user", "content": "hello"}], [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "base_url", "expected_path", "payload", "expected_text"),
    [
        (
            "openai_compatible",
            "https://provider.invalid/v1",
            "/v1/chat/completions",
            {"choices": [{"message": {"role": "assistant", "content": "OpenAI compatible ok"}}], "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}},
            "OpenAI compatible ok",
        ),
        (
            "anthropic",
            "https://provider.invalid",
            "/v1/messages",
            {"content": [{"type": "text", "text": "Anthropic ok"}], "usage": {"input_tokens": 4, "output_tokens": 2}},
            "Anthropic ok",
        ),
        (
            "gemini",
            "https://provider.invalid/v1beta",
            "/v1beta/models/test-model:generateContent",
            {"candidates": [{"content": {"parts": [{"text": "Gemini ok"}]}}], "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 1, "totalTokenCount": 6}},
            "Gemini ok",
        ),
    ],
)
async def test_provider_transports(
    kind: str,
    base_url: str,
    expected_path: str,
    payload: dict,
    expected_text: str,
) -> None:
    seen: list[httpx.Request] = []

    def success(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=payload, request=request)

    config = ProviderConfig(
        id=kind,
        name=kind,
        kind=kind,
        base_url=base_url,
        model="test-model",
        api_key="not-a-real-key",
    )
    adapter = adapter_for(config, httpx.MockTransport(success))
    response = await adapter.complete(
        [{"role": "system", "content": "Be concise"}, {"role": "user", "content": "hello"}],
        [],
    )
    assert response.content == expected_text
    assert response.usage["total"] > 0
    assert len(seen) == 1
    assert seen[0].url.path == expected_path
    assert seen[0].headers["content-type"] == "application/json"


@pytest.mark.asyncio
async def test_opt_in_failover_happens_before_tools_and_is_reported(
    client: TestClient, session_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import backend.agent as agent_module
    from backend.providers import ModelResponse

    def add_provider(name: str, active: bool) -> str:
        response = client.post("/api/providers", json={
            "name": name, "kind": "openai_compatible",
            "base_url": "https://provider.invalid/v1", "model": "test-model",
            "make_active": active,
        })
        assert response.status_code == 201, response.text
        return response.json()["provider"]["id"]

    primary_id = add_provider("Primary failure test", True)
    backup_id = add_provider("Backup success test", False)
    main.db.set_settings({"provider_failover": True})
    calls: list[str] = []

    class FakeAdapter:
        def __init__(self, provider_id: str):
            self.provider_id = provider_id

        async def complete(self, messages, tools):
            calls.append(self.provider_id)
            if self.provider_id == primary_id:
                raise ProviderError("primary unavailable")
            return ModelResponse(content="Backup provider response")

    monkeypatch.setattr(agent_module, "adapter_for", lambda config: FakeAdapter(config.id))
    events: list[dict] = []

    async def emit(event: dict) -> None:
        events.append(event)

    result = await main.runtime.run(session_id, "Answer with a short greeting", emit)
    assert result["status"] == "completed"
    assert result["content"] == "Backup provider response"
    assert calls == [primary_id, backup_id]
    assert any(event["type"] == "provider_fallback" and event["provider"]["id"] == backup_id for event in events)
    run = main.db.query_one("SELECT provider, model FROM runs WHERE id = ?", (result["run_id"],))
    assert run["provider"] == "Backup success test"
    main.db.set_settings({"provider_failover": False})


def test_model_discovery_reads_openai_compatible_catalog(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    class MockClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, url: str, headers: dict[str, str]):
            assert url == "https://models.invalid/v1/models"
            assert headers["Authorization"] == "Bearer discovery-secret"
            request = httpx.Request("GET", url)
            return httpx.Response(200, json={"data": [{"id": "zeta"}, {"id": "alpha"}, {"id": "alpha"}]}, request=request)

    monkeypatch.setattr(main.httpx, "AsyncClient", MockClient)

    async def allow_mock_discovery(url: str, *, allow_private: bool = False):
        from backend.network import OutboundTarget
        return OutboundTarget("models.invalid", 443, ("93.184.216.34",))

    monkeypatch.setattr(main, "validate_outbound_url", allow_mock_discovery)
    response = client.post("/api/providers/models", json={
        "name": "Custom endpoint", "kind": "openai_compatible",
        "base_url": "https://models.invalid/v1", "model": "model-discovery",
        "api_key": "discovery-secret",
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["models"] == ["alpha", "zeta"]
    assert [item["id"] for item in body["model_details"]] == ["alpha", "zeta"]
    assert all(item["capability_source"] == "unknown" for item in body["model_details"])
    assert body["truncated"] is False
    assert "discovery-secret" not in response.text


def test_model_discovery_rejects_native_api_provider(client: TestClient) -> None:
    response = client.post("/api/providers/models", json={
        "name": "Native provider", "kind": "anthropic",
        "base_url": "https://api.anthropic.com", "model": "claude-test",
    })
    assert response.status_code == 400


def test_byok_is_encrypted_and_excluded_from_public_responses(client: TestClient) -> None:
    secret = "byok-test-secret-with-enough-entropy"
    created = client.post(
        "/api/providers",
        json={
            "name": "Encrypted test provider",
            "kind": "openai_compatible",
            "base_url": "https://provider.invalid/v1",
            "model": "test-model",
            "api_key": secret,
            "make_active": False,
        },
    )
    assert created.status_code == 201, created.text
    provider = created.json()["provider"]
    assert provider["has_key"] is True
    assert secret not in created.text

    row = main.db.query_one("SELECT * FROM providers WHERE id = ?", (provider["id"],))
    assert row is not None
    assert row["encrypted_key"] != secret
    assert secret not in row["encrypted_key"]

    listed = client.get("/api/providers")
    assert secret not in listed.text
    exported = client.get("/api/export")
    assert exported.status_code == 200
    assert secret not in exported.text
    assert "encrypted_key" not in exported.text

    updated = client.put(
        f"/api/providers/{provider['id']}",
        json={
            "name": "Encrypted test provider renamed",
            "kind": "openai_compatible",
            "base_url": "https://provider.invalid/v1",
            "model": "test-model-renamed",
            "api_key": "",
            "make_active": False,
        },
    )
    assert updated.status_code == 200, updated.text
    unchanged = main.db.query_one("SELECT * FROM providers WHERE id = ?", (provider["id"],))
    assert unchanged["encrypted_key"] == row["encrypted_key"]
    assert main.vault.decrypt(unchanged["encrypted_key"]) == secret

    deleted = client.delete(f"/api/providers/{provider['id']}")
    assert deleted.status_code == 200
