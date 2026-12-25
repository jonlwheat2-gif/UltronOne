from __future__ import annotations

import asyncio
import copy
import json

import pytest

from backend.data_lifecycle import DataLifecycle
from backend.database import Database
from backend.evolution import ProposalStore
from backend.mcp.loader import definition_digest, legacy_definition_digest
from backend.mcp.protocol import MCPError, MCPTool
from backend.mcp.service import MCPService, MCPServiceError
from backend.memory import MemoryStore
from backend.security import CredentialVault
from backend.tools import ToolContext, ToolError, ToolRegistry, object_schema


def tool(name="read_thing", description="Read a value"):
    return MCPTool.from_dict({
        "name": name,
        "title": name.replace("_", " ").title(),
        "description": description,
        "inputSchema": object_schema({"query": {"type": "string"}}, ["query"]),
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    })


class FakeClient:
    def __init__(self, config, owner):
        self.config = copy.deepcopy(config)
        self.owner = owner
        self.tools = copy.deepcopy(owner.remote_tools)
        self.initialize_count = 0
        self.list_count = 0
        self.call_count = 0
        self.calls = []
        self.closed = False
        self.block_call = False
        self.call_started = asyncio.Event()
        self.block_list = False
        self.list_started = asyncio.Event()
        self.list_release = asyncio.Event()
        self.remote_error = False

    async def initialize(self):
        self.initialize_count += 1
        return {"capabilities": {"tools": {}}}

    async def list_tools(self):
        self.list_count += 1
        self.list_started.set()
        if self.block_list:
            await self.list_release.wait()
        if self.owner.discovery_error:
            raise self.owner.discovery_error
        return copy.deepcopy(self.tools)

    async def call_tool(self, name, arguments):
        self.call_count += 1
        self.calls.append((name, copy.deepcopy(arguments)))
        self.call_started.set()
        if self.block_call:
            await asyncio.Event().wait()
        if self.remote_error:
            return {"content": [{"type": "text", "text": "remote failed"}], "isError": True}
        return {
            "content": [{"type": "text", "text": json.dumps({"echo": arguments})}],
            "structuredContent": {"echo": arguments},
            "isError": False,
        }

    async def close(self):
        self.closed = True
        if self.owner.block_close:
            self.owner.close_started.set()
            await self.owner.close_release.wait()


class Factory:
    def __init__(self, remote_tools=None):
        self.remote_tools = remote_tools if remote_tools is not None else [tool(), tool("write_thing", "Write a value")]
        self.clients = []
        self.discovery_error = None
        self.block_list_on_create = False
        self.block_close = False
        self.close_started = asyncio.Event()
        self.close_release = asyncio.Event()

    def __call__(self, config, allow_private):
        client = FakeClient(config, self)
        client.block_list = self.block_list_on_create
        self.clients.append(client)
        return client


def environment(tmp_path, factory=None):
    db = Database(tmp_path / "mcp.db")
    vault = CredentialVault(tmp_path / "vault")
    memory = MemoryStore(db)
    proposals = ProposalStore(db)
    tools = ToolRegistry(db, memory, proposals, tmp_path / "workspace")
    factory = factory or Factory()
    service = MCPService(db, vault, tools, workspace_dir=tmp_path / "workspace", client_factory=factory)
    return service, db, tools, factory


async def configured(tmp_path, factory=None):
    service, db, tools, factory = environment(tmp_path, factory)
    server = service.create_server(
        name="Example",
        transport="streamable_http",
        url="https://example.com/mcp/private-path",
        token="super-secret",
    )
    assert server["enabled"] is False and factory.clients == []
    server = await service.set_enabled(server["id"], True, server["revision"], "ENABLE MCP")
    server = await service.connect(server["id"], server["revision"], "CONNECT MCP")
    discovered = server["tools"][0]
    server = await service.set_tool_enabled(
        server["id"], discovered["remote_name"], True,
        server["revision"], discovered["revision"], "ALLOW MCP TOOL",
    )
    allowed = next(item for item in server["tools"] if item["remote_name"] == discovered["remote_name"])
    return service, db, tools, factory, server, allowed


def test_creation_is_disabled_encrypted_and_secret_free(tmp_path) -> None:
    service, db, tools, factory = environment(tmp_path)
    server = service.create_server(
        name="Example", transport="streamable_http",
        url="https://example.com/mcp/private-path", token="super-secret",
    )
    assert server["enabled"] is False
    assert server["destination"] == "https://example.com"
    assert server["has_saved_token"] is True
    assert factory.clients == []
    assert not [item for item in tools.capabilities() if item["source"] == "mcp"]
    raw = db.query_one("SELECT * FROM mcp_servers WHERE id = ?", (server["id"],))
    assert "super-secret" not in raw["encrypted_config"]
    assert "private-path" not in raw["encrypted_config"]
    public = json.dumps(service.list_servers())
    assert "super-secret" not in public and "private-path" not in public
    assert raw["credential_hint"].endswith("ret")
    with pytest.raises(MCPServiceError, match="private-network"):
        service.create_server(
            name="Private", transport="streamable_http", url="http://192.168.1.10:9000/mcp",
            allow_private_network=False,
        )


@pytest.mark.asyncio
async def test_discovery_and_each_tool_require_separate_opt_in(tmp_path) -> None:
    service, db, tools, factory = environment(tmp_path)
    server = service.create_server(name="Example", transport="streamable_http", url="https://example.com/mcp")
    with pytest.raises(MCPServiceError, match="ENABLE MCP"):
        await service.set_enabled(server["id"], True, server["revision"], "yes")
    server = await service.set_enabled(server["id"], True, server["revision"], "ENABLE MCP")
    with pytest.raises(MCPServiceError, match="CONNECT MCP"):
        await service.connect(server["id"], server["revision"], "yes")
    assert factory.clients == []
    server = await service.connect(server["id"], server["revision"], "CONNECT MCP")
    assert len(factory.clients) == 1
    assert factory.clients[0].initialize_count == 1
    assert len(server["tools"]) == 2
    assert all(not item["enabled"] for item in server["tools"])
    assert not [item for item in tools.capabilities() if item["source"] == "mcp"]
    discovered = server["tools"][0]
    with pytest.raises(MCPServiceError, match="ALLOW MCP TOOL"):
        await service.set_tool_enabled(
            server["id"], discovered["remote_name"], True,
            server["revision"], discovered["revision"], "yes",
        )
    server = await service.set_tool_enabled(
        server["id"], discovered["remote_name"], True,
        server["revision"], discovered["revision"], "ALLOW MCP TOOL",
    )
    allowed = next(item for item in server["tools"] if item["remote_name"] == discovered["remote_name"])
    definition = tools.get(allowed["public_name"])
    assert definition and definition.approval_required
    assert definition.category == "mcp_external"
    assert definition.egress["destination"] == "https://example.com"
    assert len(allowed["public_name"]) <= 64
    capability = next(item for item in tools.capabilities() if item["name"] == allowed["public_name"])
    assert capability["status"] == "mcp"
    other = next(item for item in server["tools"] if item["remote_name"] != discovered["remote_name"])
    assert other["enabled"] is False


@pytest.mark.asyncio
async def test_exact_policy_digest_is_mandatory_even_for_read_only_hint(tmp_path) -> None:
    service, db, tools, factory, server, allowed = await configured(tmp_path)
    name = allowed["public_name"]
    definition = tools.get(name)
    context = ToolContext(run_id="run", session_id="session")
    with pytest.raises(PermissionError, match="approval"):
        await tools.execute(name, {"query": "private query"}, context)
    with pytest.raises(PermissionError):
        await tools.execute(name, {"query": "private query"}, ToolContext(
            run_id="run", session_id="session", policy_digest="0" * 64,
        ))
    assert factory.clients[0].call_count == 0
    result = await tools.execute(name, {"query": "private query"}, ToolContext(
        run_id="run", session_id="session", policy_digest=definition.policy_digest,
    ))
    assert result["untrusted"] is True
    assert factory.clients[0].calls == [("read_thing", {"query": "private query"})]
    audit = json.dumps([dict(row) for row in db.query("SELECT * FROM mcp_audit")])
    assert "private query" not in audit
    assert "super-secret" not in audit
    assert "private-path" not in audit
    assert "echo" not in audit
    events = service.list_audit(server["id"])["events"]
    assert [item["event"] for item in events[:3]] == ["tool_completed", "tool_call_sent", "tool_started"]
    assert all(item["annotations_untrusted"] for item in service.list_servers()[0]["tools"])


@pytest.mark.asyncio
async def test_tool_revocation_and_reallow_invalidate_old_digest(tmp_path) -> None:
    service, db, tools, factory, server, allowed = await configured(tmp_path)
    name = allowed["public_name"]
    old_digest = tools.get(name).policy_digest
    server = await service.set_tool_enabled(
        server["id"], allowed["remote_name"], False,
        server["revision"], allowed["revision"], "DISABLE MCP TOOL",
    )
    assert tools.get(name) is None
    with pytest.raises((ToolError, PermissionError)):
        await tools.execute(name, {"query": "x"}, ToolContext(
            run_id="run", session_id="session", policy_digest=old_digest,
        ))
    revoked = next(item for item in server["tools"] if item["public_name"] == name)
    server = await service.set_tool_enabled(
        server["id"], allowed["remote_name"], True,
        server["revision"], revoked["revision"], "ALLOW MCP TOOL",
    )
    new_digest = tools.get(name).policy_digest
    assert new_digest != old_digest
    with pytest.raises(PermissionError, match="changed"):
        await tools.execute(name, {"query": "x"}, ToolContext(
            run_id="run", session_id="session", policy_digest=old_digest,
        ))
    assert factory.clients[0].call_count == 0


@pytest.mark.asyncio
async def test_restore_is_offline_then_approved_execution_reconnects(tmp_path) -> None:
    service, db, tools, factory, server, allowed = await configured(tmp_path)
    digest = tools.get(allowed["public_name"]).policy_digest
    await service.close()
    assert factory.clients[0].closed

    factory2 = Factory()
    # Use the original database/vault with a fresh registry and service.
    vault = CredentialVault(tmp_path / "vault")
    memory = MemoryStore(db)
    proposals = ProposalStore(db)
    tools2 = ToolRegistry(db, memory, proposals, tmp_path / "workspace2")
    service2 = MCPService(db, vault, tools2, workspace_dir=tmp_path / "workspace2", client_factory=factory2)
    service2.restore()
    assert factory2.clients == []
    definition = tools2.get(allowed["public_name"])
    assert definition and definition.policy_digest == digest
    await tools2.execute(allowed["public_name"], {"query": "after restart"}, ToolContext(
        run_id="run2", session_id="session2", policy_digest=digest,
    ))
    assert len(factory2.clients) == 1
    assert factory2.clients[0].initialize_count == 1
    assert factory2.clients[0].calls == [("read_thing", {"query": "after restart"})]
    await service2.close()


@pytest.mark.asyncio
async def test_remote_definition_change_blocks_call_and_revokes_binding(tmp_path) -> None:
    service, db, tools, factory, server, allowed = await configured(tmp_path)
    name = allowed["public_name"]
    digest = tools.get(name).policy_digest
    factory.clients[0].tools[0].description = "Changed after approval"
    with pytest.raises(PermissionError, match="changed or disappeared"):
        await tools.execute(name, {"query": "x"}, ToolContext(
            run_id="run", session_id="session", policy_digest=digest,
        ))
    assert factory.clients[0].call_count == 0
    assert tools.get(name) is None
    assert db.query_one("SELECT enabled FROM mcp_tools WHERE public_name = ?", (name,))["enabled"] == 0
    assert service.list_audit(server["id"], limit=5)["events"][0]["event"] == "definition_changed"


@pytest.mark.asyncio
async def test_remote_error_and_cancellation_are_not_retried(tmp_path) -> None:
    service, db, tools, factory, server, allowed = await configured(tmp_path)
    name = allowed["public_name"]
    digest = tools.get(name).policy_digest
    factory.clients[0].remote_error = True
    with pytest.raises(ToolError, match="Remote MCP tool reported an error"):
        await tools.execute(name, {"query": "x"}, ToolContext(
            run_id="run", session_id="session", policy_digest=digest,
        ))
    assert factory.clients[0].call_count == 1

    # Re-allow after the remote error policy remains valid; use a fresh blocking client.
    factory.clients[0].remote_error = False
    factory.clients[0].block_call = True
    factory.clients[0].call_started.clear()
    task = asyncio.create_task(tools.execute(name, {"query": "cancel"}, ToolContext(
        run_id="run-cancel", session_id="session", policy_digest=digest,
    )))
    await asyncio.wait_for(factory.clients[0].call_started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert factory.clients[0].call_count == 2
    events = service.list_audit(server["id"], limit=10)["events"]
    assert any(item["event"] == "tool_outcome_unknown" and item["run_id"] == "run-cancel" for item in events)


@pytest.mark.asyncio
async def test_update_revokes_configuration_and_rotates_token_without_plaintext(tmp_path) -> None:
    service, db, tools, factory, server, allowed = await configured(tmp_path)
    old_client = factory.clients[0]
    updated = await service.update_server(server["id"], server["revision"], {
        "confirmation": "UPDATE MCP",
        "token": "new-secret",
    })
    assert updated["enabled"] is False
    assert updated["revision"] == server["revision"] + 1
    assert updated["tools"] == []
    assert old_client.closed
    assert tools.get(allowed["public_name"]) is None
    raw = db.query_one("SELECT encrypted_config FROM mcp_servers WHERE id = ?", (server["id"],))
    assert "new-secret" not in raw["encrypted_config"]
    assert "super-secret" not in raw["encrypted_config"]
    assert "new-secret" not in json.dumps(updated)


@pytest.mark.asyncio
async def test_stdio_requires_typed_opt_in_absolute_executable_and_detects_change(tmp_path) -> None:
    service, db, tools, factory = environment(tmp_path)
    with pytest.raises(MCPServiceError, match="absolute"):
        service.create_server(
            name="Child", transport="stdio", command="python", args=["server.py"],
            confirmation="ALLOW MCP PROCESS",
        )
    executable = tmp_path / "child.py"
    executable.write_text("print('not executed by fake factory')\n")
    executable.chmod(0o755)
    with pytest.raises(MCPServiceError, match="ALLOW MCP PROCESS"):
        service.create_server(
            name="Child", transport="stdio", command=str(executable), args=["--secret", "value"],
        )
    server = service.create_server(
        name="Child", transport="stdio", command=str(executable), args=["--secret", "value"],
        confirmation="ALLOW MCP PROCESS",
    )
    assert server["enabled"] is False and factory.clients == []
    assert "value" not in json.dumps(server) and "child.py" not in json.dumps(server)
    raw = db.query_one("SELECT encrypted_config FROM mcp_servers WHERE id = ?", (server["id"],))
    assert "value" not in raw["encrypted_config"]
    server = await service.set_enabled(server["id"], True, server["revision"], "ENABLE MCP")
    executable.write_text("print('changed after approval and now larger')\n")
    with pytest.raises(MCPServiceError, match="changed"):
        await service.connect(server["id"], server["revision"], "CONNECT MCP")
    assert factory.clients == []
    assert service.list_servers()[0]["enabled"] is False
    assert service.list_servers()[0]["tools"] == []


@pytest.mark.asyncio
async def test_discovery_failure_enables_nothing_and_is_audited(tmp_path) -> None:
    factory = Factory()
    factory.discovery_error = MCPError(-32602, "Unsupported JSON Schema keyword anyOf")
    service, db, tools, factory = environment(tmp_path, factory)
    server = service.create_server(name="Broken", transport="streamable_http", url="https://example.com/mcp")
    server = await service.set_enabled(server["id"], True, server["revision"], "ENABLE MCP")
    with pytest.raises(MCPServiceError, match="No tools were enabled") as caught:
        await service.connect(server["id"], server["revision"], "CONNECT MCP")
    assert caught.value.status_code == 502
    assert service.list_servers()[0]["tools"] == []
    assert not [item for item in tools.capabilities() if item["source"] == "mcp"]
    assert factory.clients[0].closed
    assert service.list_audit(server["id"], limit=2)["events"][0]["event"] == "connect_failed"


@pytest.mark.asyncio
async def test_annotation_change_invalidates_review_and_disables_server(tmp_path) -> None:
    service, db, tools, factory, server, allowed = await configured(tmp_path)
    digest = tools.get(allowed["public_name"]).policy_digest
    factory.clients[0].tools[0].annotations["readOnlyHint"] = False
    with pytest.raises(PermissionError, match="changed or disappeared"):
        await tools.execute(allowed["public_name"], {"query": "x"}, ToolContext(
            run_id="run", session_id="session", policy_digest=digest,
        ))
    assert factory.clients[0].call_count == 0
    assert service.list_servers()[0]["enabled"] is False
    assert tools.get(allowed["public_name"]) is None


@pytest.mark.asyncio
async def test_output_schema_mismatch_is_outcome_unknown_and_not_retried(tmp_path) -> None:
    remote = tool()
    remote.output_schema = object_schema({"value": {"type": "integer"}}, ["value"])
    factory = Factory([remote])
    service, db, tools, factory, server, allowed = await configured(tmp_path, factory)
    digest = tools.get(allowed["public_name"]).policy_digest
    with pytest.raises(MCPServiceError, match="No automatic retry") as caught:
        await tools.execute(allowed["public_name"], {"query": "x"}, ToolContext(
            run_id="run", session_id="session", policy_digest=digest,
        ))
    assert caught.value.kind == "protocol_error"
    assert factory.clients[0].call_count == 1
    assert factory.clients[0].closed
    latest = service.list_audit(server["id"], limit=1)["events"][0]
    assert latest["event"] == "tool_outcome_unknown"
    assert latest["outcome"] == "protocol_error"


@pytest.mark.asyncio
async def test_cancellation_during_discovery_is_before_call_not_outcome_unknown(tmp_path) -> None:
    service, db, tools, factory, server, allowed = await configured(tmp_path)
    digest = tools.get(allowed["public_name"]).policy_digest
    client = factory.clients[0]
    client.block_list = True
    client.list_started.clear()
    task = asyncio.create_task(tools.execute(allowed["public_name"], {"query": "x"}, ToolContext(
        run_id="run-cancel-before", session_id="session", policy_digest=digest,
    )))
    await asyncio.wait_for(client.list_started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.call_count == 0
    assert client.closed
    latest = service.list_audit(server["id"], limit=1)["events"][0]
    assert latest["event"] == "tool_cancelled"
    assert latest["outcome"] == "before_call"


@pytest.mark.asyncio
async def test_stale_discovery_completion_is_closed_and_enables_nothing(tmp_path) -> None:
    service, db, tools, factory = environment(tmp_path)
    server = service.create_server(name="Example", transport="streamable_http", url="https://example.com/mcp")
    server = await service.set_enabled(server["id"], True, server["revision"], "ENABLE MCP")
    factory.block_list_on_create = True
    connecting = asyncio.create_task(service.connect(server["id"], server["revision"], "CONNECT MCP"))
    while not factory.clients:
        await asyncio.sleep(0)
    client = factory.clients[0]
    await asyncio.wait_for(client.list_started.wait(), 1)
    current = db.query_one("SELECT * FROM mcp_servers WHERE id = ?", (server["id"],))
    await service._runtime_revocation(current, "definition_changed", "definition_changed")
    client.list_release.set()
    with pytest.raises(MCPServiceError, match="policy changed during discovery") as caught:
        await connecting
    assert caught.value.status_code == 409
    assert client.closed
    assert service.list_servers()[0]["tools"] == []
    assert not [item for item in tools.capabilities() if item["source"] == "mcp"]


@pytest.mark.asyncio
async def test_old_cleanup_cannot_close_a_newer_client_generation(tmp_path) -> None:
    service, db, tools, factory, server, allowed = await configured(tmp_path)
    new_client = FakeClient({"transport": "streamable_http"}, factory)
    new_revision = server["revision"] + 1
    db.execute("UPDATE mcp_servers SET revision = ? WHERE id = ?", (new_revision, server["id"]))
    service._clients[server["id"]] = (new_revision, new_client)
    await service._drop_client(server["id"], server["revision"])
    assert not new_client.closed
    assert service._clients[server["id"]] == (new_revision, new_client)


@pytest.mark.asyncio
async def test_reenable_conflict_does_not_replace_live_policy(tmp_path) -> None:
    service, db, tools, factory, server, allowed = await configured(tmp_path)
    digest = tools.get(allowed["public_name"]).policy_digest
    with pytest.raises(MCPServiceError, match="already enabled") as caught:
        await service.set_enabled(server["id"], True, server["revision"], "ENABLE MCP")
    assert caught.value.status_code == 409
    assert tools.get(allowed["public_name"]).policy_digest == digest
    assert not factory.clients[0].closed


@pytest.mark.asyncio
async def test_legacy_shared_credential_domain_is_validated_and_migrated(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ULTRON_MASTER_KEY", "shared-development-key")
    db = Database(tmp_path / "legacy-credential.db")
    legacy = CredentialVault(tmp_path / "provider")
    current = CredentialVault(tmp_path / "mcp", key_domain="mcp")
    memory = MemoryStore(db)
    proposals = ProposalStore(db)
    tools = ToolRegistry(db, memory, proposals, tmp_path / "workspace")
    factory = Factory()
    service = MCPService(
        db, current, tools, workspace_dir=tmp_path / "workspace",
        client_factory=factory, legacy_vault=legacy,
    )
    server = service.create_server(
        name="Legacy", transport="streamable_http",
        url="https://example.com/mcp/private", token="legacy-secret",
    )
    raw = db.query_one("SELECT * FROM mcp_servers WHERE id = ?", (server["id"],))
    config = json.loads(current.decrypt(raw["encrypted_config"]))
    legacy_ciphertext = legacy.encrypt(json.dumps(config))
    db.execute(
        "UPDATE mcp_servers SET encrypted_config = ? WHERE id = ?",
        (legacy_ciphertext, server["id"]),
    )

    server = await service.set_enabled(server["id"], True, server["revision"], "ENABLE MCP")
    migrated = db.query_one("SELECT * FROM mcp_servers WHERE id = ?", (server["id"],))
    assert migrated["encrypted_config"] != legacy_ciphertext
    assert json.loads(current.decrypt(migrated["encrypted_config"]))["token"] == "legacy-secret"
    with pytest.raises(RuntimeError):
        legacy.decrypt(migrated["encrypted_config"])
    assert factory.clients == []
    assert any(
        row["event"] == "credential_migrated" and row["outcome"] == "dedicated_domain"
        for row in db.query("SELECT * FROM mcp_audit")
    )
    service.restore()
    assert db.query_one("SELECT COUNT(*) AS count FROM mcp_audit WHERE event = 'credential_migrated'")["count"] == 1
    await service.close()


@pytest.mark.asyncio
async def test_legacy_definition_digest_revokes_tool_until_fresh_opt_in(tmp_path) -> None:
    service, db, tools, factory, server, allowed = await configured(tmp_path)
    name = allowed["public_name"]
    old_policy = tools.get(name).policy_digest
    remote = MCPTool.from_dict({
        "name": allowed["remote_name"],
        "title": allowed["title"],
        "description": allowed["description"],
        "inputSchema": allowed["input_schema"],
        "outputSchema": allowed["output_schema"],
        "annotations": allowed["annotations"],
    })
    current_digest = definition_digest(remote)
    legacy_digest = legacy_definition_digest(remote)
    assert current_digest != legacy_digest
    without_annotations = copy.deepcopy(remote)
    without_annotations.annotations = {}
    assert definition_digest(without_annotations) != legacy_definition_digest(without_annotations)
    db.execute(
        "UPDATE mcp_tools SET definition_digest = ? WHERE public_name = ?",
        (legacy_digest, name),
    )
    old_revision = allowed["revision"]

    with pytest.raises(MCPServiceError, match="revoked") as caught:
        await tools.execute(name, {"query": "must-not-run"}, ToolContext(
            run_id="legacy-run", session_id="session", policy_digest=old_policy,
        ))
    assert caught.value.kind == "definition_migration_required"
    assert sum(client.call_count for client in factory.clients) == 0
    assert tools.get(name) is None
    migrated = db.query_one("SELECT * FROM mcp_tools WHERE public_name = ?", (name,))
    assert migrated["definition_digest"] == current_digest
    assert migrated["enabled"] == 0
    assert migrated["revision"] == old_revision + 1
    assert db.query_one("SELECT enabled FROM mcp_servers WHERE id = ?", (server["id"],))["enabled"] == 1
    assert any(row["event"] == "definition_migrated" for row in db.query("SELECT * FROM mcp_audit"))

    current_server = service.list_servers()[0]
    current_tool = current_server["tools"][0]
    await service.set_tool_enabled(
        server["id"], current_tool["remote_name"], True,
        current_server["revision"], current_tool["revision"], "ALLOW MCP TOOL",
    )
    new_policy = tools.get(name).policy_digest
    assert new_policy != old_policy
    with pytest.raises(PermissionError):
        await tools.execute(name, {"query": "old-plan"}, ToolContext(
            run_id="old-plan", session_id="session", policy_digest=old_policy,
        ))
    result = await tools.execute(name, {"query": "fresh-plan"}, ToolContext(
        run_id="fresh-plan", session_id="session", policy_digest=new_policy,
    ))
    assert result["untrusted"] is True
    assert sum(client.call_count for client in factory.clients) == 1
    await service.close()


@pytest.mark.asyncio
async def test_reset_cancels_blocked_discovery_and_rejects_new_writes(tmp_path) -> None:
    service, db, tools, factory = environment(tmp_path)
    server = service.create_server(name="Example", transport="streamable_http", url="https://example.com/mcp")
    server = await service.set_enabled(server["id"], True, server["revision"], "ENABLE MCP")
    factory.block_list_on_create = True
    factory.block_close = True
    connecting = asyncio.create_task(service.connect(server["id"], server["revision"], "CONNECT MCP"))
    while not factory.clients:
        await asyncio.sleep(0)
    client = factory.clients[0]
    await asyncio.wait_for(client.list_started.wait(), 1)

    resetting = asyncio.create_task(service.reset())
    await asyncio.wait_for(factory.close_started.wait(), 1)
    with pytest.raises(MCPServiceError) as rejected:
        service.create_server(name="During reset", transport="streamable_http", url="https://example.com/mcp")
    assert rejected.value.kind == "runtime_transition"
    factory.close_release.set()
    await asyncio.wait_for(resetting, 1)
    with pytest.raises(asyncio.CancelledError):
        await connecting
    assert client.closed
    assert not [item for item in tools.capabilities() if item["source"] == "mcp"]
    persisted = db.query_one("SELECT * FROM mcp_servers WHERE id = ?", (server["id"],))
    assert persisted["enabled"] == 0 and persisted["connection_state"] == "disconnected"

    removed = DataLifecycle(db).clear("mcp", "DELETE")
    assert removed["removed"]["mcp_servers"] == 1
    assert db.query("SELECT * FROM mcp_servers") == []
    assert db.query("SELECT * FROM mcp_tools") == []
    factory.block_close = False
    await service.close()


@pytest.mark.asyncio
async def test_reset_during_call_preserves_unknown_outcome_until_wipe(tmp_path) -> None:
    service, db, tools, factory, server, allowed = await configured(tmp_path)
    digest = tools.get(allowed["public_name"]).policy_digest
    client = factory.clients[0]
    client.block_call = True
    calling = asyncio.create_task(tools.execute(allowed["public_name"], {"query": "in-flight"}, ToolContext(
        run_id="in-flight-run", session_id="session", policy_digest=digest,
    )))
    await asyncio.wait_for(client.call_started.wait(), 1)
    await asyncio.wait_for(service.reset(), 1)
    with pytest.raises(asyncio.CancelledError):
        await calling
    assert client.call_count == 1  # Cancellation cannot undo a sent remote effect.
    assert tools.get(allowed["public_name"]) is None
    events = service.list_audit(server["id"], limit=100)["events"]
    assert any(item["event"] == "tool_outcome_unknown" for item in events)
    assert not any(item["event"] == "tool_completed" for item in events)
    assert db.query_one("SELECT enabled FROM mcp_servers WHERE id = ?", (server["id"],))["enabled"] == 0

    DataLifecycle(db).clear("mcp", "DELETE")
    assert db.query("SELECT * FROM mcp_audit") == []
    await service.close()
