from __future__ import annotations

import asyncio
import copy
import json

import pytest
from fastapi.testclient import TestClient

import backend.main as main
from backend.data_lifecycle import DataLifecycle
from backend.database import Database
from backend.evolution import ProposalStore
from backend.mcp.protocol import MCPTool
from backend.mcp.service import MCPService
from backend.memory import MemoryStore
from backend.security import CredentialVault
from backend.tools import ToolContext, ToolRegistry, object_schema


class FakeClient:
    def __init__(self, config, owner):
        self.config = copy.deepcopy(config)
        self.owner = owner
        self.closed = False
        self.initialize_count = 0
        self.list_count = 0
        self.calls = []

    async def initialize(self):
        self.initialize_count += 1
        return {"capabilities": {"tools": {}}}

    async def list_tools(self):
        self.list_count += 1
        return [MCPTool.from_dict({
            "name": "remote_read",
            "title": "Remote read",
            "description": "Read a remote value",
            "inputSchema": object_schema({"query": {"type": "string"}}, ["query"]),
            "annotations": {"readOnlyHint": True},
        })]

    async def call_tool(self, name, arguments):
        self.calls.append((name, copy.deepcopy(arguments)))
        return {
            "content": [{"type": "text", "text": "remote-result-marker"}],
            "structuredContent": {"echo": arguments},
            "isError": False,
            "untrusted": True,
        }

    async def close(self):
        self.closed = True


class Factory:
    def __init__(self):
        self.clients = []
        self.configs = []

    def __call__(self, config, allow_private):
        self.configs.append((copy.deepcopy(config), allow_private))
        client = FakeClient(config, self)
        self.clients.append(client)
        return client


def isolated_service(tmp_path, monkeypatch):
    db = Database(tmp_path / "api.db")
    memory = MemoryStore(db)
    proposals = ProposalStore(db)
    tools = ToolRegistry(db, memory, proposals, tmp_path / "workspace")
    factory = Factory()
    service = MCPService(
        db,
        CredentialVault(tmp_path / "vault", key_domain="mcp"),
        tools,
        workspace_dir=tmp_path / "workspace",
        client_factory=factory,
    )
    monkeypatch.setattr(main, "mcp_service", service)
    monkeypatch.setattr(main, "tools", tools)
    return service, db, tools, factory


def test_mcp_http_workflow_is_strict_redacted_and_revokable(client: TestClient, tmp_path, monkeypatch) -> None:
    service, db, tools, factory = isolated_service(tmp_path, monkeypatch)
    try:
        listed = client.get("/api/mcp/servers")
        assert listed.status_code == 200
        assert listed.json()["servers"] == []
        assert listed.json()["supported_protocol_versions"] == ["2025-03-26", "2025-06-18", "2025-11-25"]

        secret = "super-secret-api-token"
        base = {
            "name": "API example",
            "transport": "streamable_http",
            "url": "https://example.com/mcp/private-path",
            "token": secret,
        }
        rejected = client.post("/api/mcp/servers", json={**base, "token": {"value": "do-not-echo"}})
        assert rejected.status_code == 422
        assert "do-not-echo" not in rejected.text
        assert rejected.json()["detail"] == "Invalid MCP request payload."
        rejected = client.post("/api/mcp/servers", json={**base, "allow_private_network": "false"})
        assert rejected.status_code == 422
        rejected = client.post("/api/mcp/servers", json={**base, "unexpected": "do-not-echo"})
        assert rejected.status_code == 422
        assert "do-not-echo" not in rejected.text

        created = client.post("/api/mcp/servers", json=base)
        assert created.status_code == 201, created.text
        server = created.json()["server"]
        server_id = server["id"]
        assert server["enabled"] is False and server["tools"] == []
        assert server["destination"] == "https://example.com"
        assert secret not in created.text and "private-path" not in created.text
        assert factory.clients == []
        raw = db.query_one("SELECT encrypted_config FROM mcp_servers WHERE id = ?", (server_id,))
        assert secret not in raw["encrypted_config"] and "private-path" not in raw["encrypted_config"]

        wrong = client.post(f"/api/mcp/servers/{server_id}/enable", json={
            "enabled": True, "expected_revision": server["revision"], "confirmation": "yes",
        })
        assert wrong.status_code == 400 and wrong.json()["kind"] == "confirmation_required"
        enabled = client.post(f"/api/mcp/servers/{server_id}/enable", json={
            "enabled": True, "expected_revision": server["revision"], "confirmation": "ENABLE MCP",
        })
        assert enabled.status_code == 200, enabled.text
        server = enabled.json()["server"]
        assert server["enabled"] is True and factory.clients == []

        wrong = client.post(f"/api/mcp/servers/{server_id}/connect", json={
            "expected_revision": server["revision"], "confirmation": "yes",
        })
        assert wrong.status_code == 400 and factory.clients == []
        connected = client.post(f"/api/mcp/servers/{server_id}/connect", json={
            "expected_revision": server["revision"], "confirmation": "CONNECT MCP",
        })
        assert connected.status_code == 200, connected.text
        server = connected.json()["server"]
        assert len(factory.clients) == 1
        assert factory.configs[0][0]["token"] == secret
        assert len(server["tools"]) == 1 and server["tools"][0]["enabled"] is False
        discovered = server["tools"][0]
        assert not [item for item in client.get("/api/capabilities").json()["capabilities"] if item["source"] == "mcp"]

        wrong = client.post(f"/api/mcp/servers/{server_id}/tools", json={
            "remote_name": discovered["remote_name"],
            "enabled": True,
            "expected_revision": server["revision"],
            "expected_tool_revision": discovered["revision"],
            "confirmation": "yes",
        })
        assert wrong.status_code == 400
        allowed_response = client.post(f"/api/mcp/servers/{server_id}/tools", json={
            "remote_name": discovered["remote_name"],
            "enabled": True,
            "expected_revision": server["revision"],
            "expected_tool_revision": discovered["revision"],
            "confirmation": "ALLOW MCP TOOL",
        })
        assert allowed_response.status_code == 200, allowed_response.text
        server = allowed_response.json()["server"]
        allowed = server["tools"][0]
        assert allowed["enabled"] is True
        capabilities = client.get("/api/capabilities").json()["capabilities"]
        capability = next(item for item in capabilities if item["name"] == allowed["public_name"])
        assert capability["approval_required"] is True
        assert capability["egress"]["destination"] == "https://example.com"

        mcp_routes = [route.path for route in main.router.routes if getattr(route, "path", "").startswith("/api/mcp")]
        assert mcp_routes
        assert all(not path.endswith(("/call", "/execute")) for path in mcp_routes)
        # With a production dist catch-all, an unknown API POST may be 405;
        # either way no execution handler exists (also checked above).
        assert client.post("/api/mcp/tools/call", json={}).status_code in {404, 405}

        # Exercise the approved internal registry path, then verify that its
        # arguments and result never appear in the management/audit API.
        result = asyncio.run(tools.execute(allowed["public_name"], {"query": "argument-marker"}, ToolContext(
            run_id="api-run",
            session_id="api-session",
            policy_digest=capability["policy_digest"],
        )))
        assert result["untrusted"] is True
        assert factory.clients[0].calls == [("remote_read", {"query": "argument-marker"})]
        audit = client.get(f"/api/mcp/audit?server_id={server_id}&limit=100")
        assert audit.status_code == 200
        assert audit.json()["total"] >= 6
        assert "argument-marker" not in audit.text
        assert "remote-result-marker" not in audit.text
        assert secret not in audit.text and "private-path" not in audit.text
        assert client.get("/api/mcp/audit?limit=101").status_code == 422

        stale = client.post(f"/api/mcp/servers/{server_id}/connect", json={
            "expected_revision": server["revision"] - 1, "confirmation": "CONNECT MCP",
        })
        assert stale.status_code == 409 and stale.json()["kind"] == "conflict"
        assert len(factory.clients) == 1

        updated = client.put(f"/api/mcp/servers/{server_id}", json={
            "expected_revision": server["revision"],
            "confirmation": "UPDATE MCP",
            "token": "new-secret-token",
        })
        assert updated.status_code == 200, updated.text
        server = updated.json()["server"]
        assert server["enabled"] is False and server["tools"] == []
        assert factory.clients[0].closed
        assert "new-secret-token" not in updated.text
        assert not [item for item in client.get("/api/capabilities").json()["capabilities"] if item["source"] == "mcp"]

        wrong = client.request("DELETE", f"/api/mcp/servers/{server_id}", json={
            "expected_revision": server["revision"], "confirmation": "yes",
        })
        assert wrong.status_code == 400
        deleted = client.request("DELETE", f"/api/mcp/servers/{server_id}", json={
            "expected_revision": server["revision"], "confirmation": "DELETE MCP",
        })
        assert deleted.status_code == 200, deleted.text
        assert client.get("/api/mcp/servers").json()["servers"] == []
        remaining_audit = client.get(f"/api/mcp/audit?server_id={server_id}")
        assert remaining_audit.status_code == 200
        assert "new-secret-token" not in remaining_audit.text
    finally:
        asyncio.run(service.close())


def test_mcp_routes_require_the_configured_api_token(client: TestClient, tmp_path, monkeypatch) -> None:
    service, db, tools, factory = isolated_service(tmp_path, monkeypatch)
    monkeypatch.setattr(main, "API_TOKEN", "expected-api-token")
    try:
        assert client.get("/api/mcp/servers").status_code == 401
        assert client.get("/api/mcp/servers", headers={"Authorization": "Bearer wrong"}).status_code == 401
        accepted = client.get("/api/mcp/servers", headers={"Authorization": "Bearer expected-api-token"})
        assert accepted.status_code == 200
    finally:
        asyncio.run(service.close())


def test_clear_api_rotates_only_the_selected_credential_domain(client: TestClient, tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("ULTRON_MASTER_KEY", raising=False)
    provider = CredentialVault(tmp_path / "provider")
    mcp = CredentialVault(tmp_path / "mcp", key_domain="mcp")
    monkeypatch.setattr(main, "vault", provider)
    monkeypatch.setattr(main, "mcp_vault", mcp)
    monkeypatch.setattr(main.runtime, "active_tasks", {})
    monkeypatch.setattr(main.desktop, "revoke_pilot", lambda: None)

    class Lifecycle:
        def __init__(self):
            self.calls = []

        def clear(self, scope, confirmation):
            self.calls.append((scope, confirmation))
            return {"scope": scope, "removed": {}}

    class Reset:
        def __init__(self):
            self.calls = 0

        async def reset(self):
            self.calls += 1

    lifecycle = Lifecycle()
    reset = Reset()
    monkeypatch.setattr(main, "data_lifecycle", lifecycle)
    monkeypatch.setattr(main, "mcp_service", reset)

    async def broadcast(event):
        return None

    monkeypatch.setattr(main.manager, "broadcast", broadcast)
    old_provider = provider.encrypt("old-provider-secret")
    old_mcp = mcp.encrypt("old-mcp-secret")

    provider_clear = client.post("/api/data/clear", json={"scope": "providers", "confirmation": "DELETE"})
    assert provider_clear.status_code == 200, provider_clear.text
    assert provider_clear.json()["credential_key_rotated"] is True
    assert provider_clear.json()["mcp_credential_key_rotated"] is False
    assert reset.calls == 0
    with pytest.raises(RuntimeError):
        provider.decrypt(old_provider)
    assert mcp.decrypt(old_mcp) == "old-mcp-secret"

    new_provider = provider.encrypt("new-provider-secret")
    mcp_clear = client.post("/api/data/clear", json={"scope": "mcp", "confirmation": "DELETE"})
    assert mcp_clear.status_code == 200, mcp_clear.text
    assert mcp_clear.json()["credential_key_rotated"] is False
    assert mcp_clear.json()["mcp_credential_key_rotated"] is True
    assert reset.calls == 1
    assert provider.decrypt(new_provider) == "new-provider-secret"
    with pytest.raises(RuntimeError):
        mcp.decrypt(old_mcp)
    assert lifecycle.calls == [("providers", "DELETE"), ("mcp", "DELETE")]


@pytest.mark.asyncio
async def test_clear_handler_quiesces_real_mcp_service_before_scoped_wipe(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("ULTRON_MASTER_KEY", raising=False)
    service, db, tools, factory = isolated_service(tmp_path, monkeypatch)
    provider = CredentialVault(tmp_path / "provider")
    monkeypatch.setattr(main, "vault", provider)
    monkeypatch.setattr(main, "mcp_vault", service.vault)
    monkeypatch.setattr(main, "data_lifecycle", DataLifecycle(db))
    monkeypatch.setattr(main.runtime, "active_tasks", {})
    monkeypatch.setattr(main.desktop, "revoke_pilot", lambda: None)

    async def broadcast(event):
        return None

    monkeypatch.setattr(main.manager, "broadcast", broadcast)
    provider_ciphertext = provider.encrypt("provider-secret")
    server = service.create_server(
        name="Clear example", transport="streamable_http",
        url="https://example.com/mcp/private", token="mcp-secret",
    )
    server = await service.set_enabled(server["id"], True, server["revision"], "ENABLE MCP")
    server = await service.connect(server["id"], server["revision"], "CONNECT MCP")
    discovered = server["tools"][0]
    server = await service.set_tool_enabled(
        server["id"], discovered["remote_name"], True,
        server["revision"], discovered["revision"], "ALLOW MCP TOOL",
    )
    assert tools.get(discovered["public_name"]) is not None
    old_mcp_ciphertext = db.query_one(
        "SELECT encrypted_config FROM mcp_servers WHERE id = ?", (server["id"],),
    )["encrypted_config"]

    result = await main.clear_local_data(main.DataClearPayload(scope="mcp", confirmation="DELETE"))
    assert result["removed"]["mcp_servers"] == 1
    assert result["removed"]["mcp_tools"] == 1
    assert result["mcp_credential_key_rotated"] is True
    assert result["credential_key_rotated"] is False
    assert factory.clients[0].closed
    assert tools.get(discovered["public_name"]) is None
    assert service.list_servers() == []
    assert db.query("SELECT * FROM mcp_audit") == []
    assert provider.decrypt(provider_ciphertext) == "provider-secret"
    with pytest.raises(RuntimeError):
        service.vault.decrypt(old_mcp_ciphertext)
    await service.close()


def test_mcp_configuration_is_not_exported(client: TestClient) -> None:
    exported = client.get("/api/export")
    assert exported.status_code == 200
    payload = exported.json()
    assert "mcp_servers" not in payload
    assert "mcp_tools" not in payload
    assert "mcp_audit" not in payload
    assert "mcp" not in payload
    assert "mcp_servers" not in json.dumps(payload)
