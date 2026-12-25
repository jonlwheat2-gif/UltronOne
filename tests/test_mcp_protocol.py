from __future__ import annotations

import json

import pytest

from backend.database import Database
from backend.evolution import ProposalStore
from backend.json_schema import SchemaError, validate_arguments, validate_schema
from backend.mcp.client import MCPClient
from backend.mcp.protocol import (
    LATEST_PROTOCOL_VERSION,
    MCPError,
    MCPRequest,
    MCPResponse,
    MCPTool,
)
from backend.mcp.server import MCPServer
from backend.mcp.transport import InProcessTransport
from backend.memory import MemoryStore
from backend.tools import ToolRegistry, object_schema


def registry(tmp_path) -> ToolRegistry:
    db = Database(tmp_path / "protocol.db")
    return ToolRegistry(db, MemoryStore(db), ProposalStore(db), tmp_path / "workspace")


def test_jsonrpc_messages_are_strict_and_null_results_round_trip() -> None:
    notification = MCPRequest.from_json('{"jsonrpc":"2.0","method":"notifications/initialized"}')
    assert notification.notification
    assert "id" not in notification.to_dict()
    response = MCPResponse.result_response("abc", None)
    assert MCPResponse.from_json(response.to_json()).result is None
    error = MCPResponse.error_response(4, -32602, "Bad params", {"field": "x"})
    assert MCPResponse.from_dict(error.to_dict()).error["code"] == -32602
    for raw in (
        '[]',
        '{"jsonrpc":"1.0","id":1,"result":{}}',
        '{"jsonrpc":"2.0","id":true,"result":{}}',
        '{"jsonrpc":"2.0","id":1,"result":{},"error":{"code":-1,"message":"x"}}',
        '{"jsonrpc":"2.0","id":1,"result":NaN}',
    ):
        with pytest.raises(MCPError):
            MCPResponse.from_json(raw)
    with pytest.raises(MCPError):
        MCPResponse.from_dict({"jsonrpc": "2.0", "id": 1, "result": {"value": float("nan")}})
    with pytest.raises(MCPError) as caught:
        MCPRequest.from_json('{"jsonrpc":"2.0","id":1,"method":"x","params":[]}')
    assert caught.value.code == -32602


def test_supported_schema_is_nested_but_unsupported_assertions_fail_closed() -> None:
    schema = object_schema({
        "name": {"type": "string", "minLength": 2, "maxLength": 20},
        "count": {"type": "integer", "minimum": 1, "maximum": 3},
        "nested": {
            "type": "object",
            "properties": {"enabled": {"type": "boolean"}},
            "required": ["enabled"],
            "additionalProperties": False,
        },
        "items": {"type": "array", "items": {"type": "number"}, "maxItems": 3},
    }, ["name", "nested"])
    validate_schema(schema)
    validate_arguments(schema, {"name": "ok", "count": 2, "nested": {"enabled": True}, "items": [1, 2.5]})
    with pytest.raises(SchemaError, match="nested.enabled"):
        validate_arguments(schema, {"name": "ok", "nested": {}})
    with pytest.raises(SchemaError, match="Unknown arguments"):
        validate_arguments(schema, {"name": "ok", "nested": {"enabled": True, "extra": 1}})
    with pytest.raises(SchemaError, match="Unsupported JSON Schema keyword"):
        validate_schema(object_schema({"value": {"anyOf": [{"type": "string"}, {"type": "integer"}]}}))
    with pytest.raises(SchemaError, match="[Tt]ask"):
        MCPTool.from_dict({
            "name": "task_tool",
            "inputSchema": object_schema({}),
            "execution": {"taskSupport": "required"},
        })
    with pytest.raises(SchemaError, match="outputSchema"):
        MCPTool.from_dict({
            "name": "bad_output",
            "inputSchema": object_schema({}),
            "outputSchema": {"type": "array", "items": {"type": "string"}},
        })


@pytest.mark.asyncio
async def test_in_process_client_server_negotiates_paginates_and_calls(tmp_path) -> None:
    server = MCPServer(registry(tmp_path), ["calculate", "get_datetime"], page_size=1)
    client = MCPClient(InProcessTransport(server))
    await client.initialize()
    assert client.protocol_version == LATEST_PROTOCOL_VERSION
    assert client.server_info["name"] == "ULTRON ONE local tools"
    tools = await client.list_tools()
    assert [tool.name for tool in tools] == ["calculate", "get_datetime"]
    assert tools[0].annotations["readOnlyHint"] is True
    result = await client.call_tool("calculate", {"expression": "(42 * 3) + sqrt(16)"})
    assert result["isError"] is False
    payload = json.loads(result["content"][0]["text"])
    assert payload["result"] == 130
    await client.close()
    with pytest.raises(MCPError, match="closed"):
        await client.list_tools()


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", [[], "", 0, False])
async def test_client_rejects_falsy_non_object_arguments_without_calling(tmp_path, arguments) -> None:
    server = MCPServer(registry(tmp_path), ["calculate"])
    client = MCPClient(InProcessTransport(server))
    await client.initialize()
    with pytest.raises(MCPError, match="arguments must be an object"):
        await client.call_tool("calculate", arguments)
    await client.close()


@pytest.mark.asyncio
async def test_server_version_negotiation_and_call_notifications_are_safe(tmp_path) -> None:
    tools = registry(tmp_path)
    server = MCPServer(tools, ["calculate"])
    initialize = MCPRequest(
        "initialize",
        {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "old-client", "version": "1"},
        },
        id="old",
    )
    response = await server.handle(initialize)
    assert response.result["protocolVersion"] == "2025-03-26"
    await server.handle(MCPRequest("notifications/initialized", id=None))
    listed = await server.handle(MCPRequest("tools/list", id=2))
    assert "title" not in listed.result["tools"][0]
    called = await server.handle(MCPRequest("tools/call", {"name": "calculate", "arguments": {"expression": "1+1"}}, id=None))
    assert called is None
    missing = await server.handle(MCPRequest("tools/call", {"name": "missing", "arguments": {}}, id=3))
    assert missing.error["code"] == -32602
    invalid = await server.handle(MCPRequest("tools/call", {"name": "calculate", "arguments": {"expression": 4}}, id=4))
    assert invalid.result["isError"] is True


@pytest.mark.asyncio
async def test_non_pure_server_tools_require_an_exact_call_authorizer(tmp_path) -> None:
    tools = registry(tmp_path)
    tools._add("record", "Record a test value", object_schema({"value": {"type": "string"}}, ["value"]), _unused)
    with pytest.raises(ValueError, match="authorizer"):
        MCPServer(tools, ["record"])
    seen = []

    async def authorize(name, arguments, context):
        seen.append((name, arguments, context.run_id))

    async def unused(arguments, context):
        return {"recorded": arguments["value"]}

    tools.get("record").handler = unused
    server = MCPServer(tools, ["record"], authorizer=authorize)
    await server.handle(MCPRequest("initialize", {
        "protocolVersion": LATEST_PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    }, id=1))
    await server.handle(MCPRequest("notifications/initialized", id=None))
    response = await server.handle(MCPRequest("tools/call", {"name": "record", "arguments": {"value": "exact"}}, id=2))
    assert response.result["isError"] is False
    assert seen == [("record", {"value": "exact"}, "mcp-2")]


async def _unused(arguments, context):
    raise AssertionError("handler should be replaced")
