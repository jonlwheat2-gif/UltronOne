from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from backend.mcp.client import MCPClient
from backend.mcp import stdio_server
from backend.mcp.protocol import LATEST_PROTOCOL_VERSION, MAX_MESSAGE_BYTES, MCPError, MCPRequest, MCPResponse
from backend.mcp.transport import StdioTransport, StreamableHTTPTransport
from backend.network import OutboundTarget


@pytest.mark.asyncio
async def test_streamable_http_headers_sessions_json_sse_and_close(monkeypatch) -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "DELETE":
            return httpx.Response(200, request=request)
        payload = json.loads(request.content)
        if payload["method"] == "initialize":
            assert "MCP-Protocol-Version" not in request.headers
            return httpx.Response(200,
                headers={"Content-Type": "application/json", "Mcp-Session-Id": "session-1"},
                json={"jsonrpc": "2.0", "id": payload["id"], "result": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "fake", "version": "1"},
                }}, request=request)
        assert request.headers["Mcp-Session-Id"] == "session-1"
        assert request.headers["MCP-Protocol-Version"] == "2025-06-18"
        assert request.headers["Authorization"] == "Bearer test-secret"
        assert request.headers["Accept"] == "application/json, text/event-stream"
        if payload["method"] == "notifications/initialized":
            assert "id" not in payload
            return httpx.Response(202, request=request)
        if payload["method"] == "tools/list":
            matching = json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": {"tools": []}})
            stale = json.dumps({"jsonrpc": "2.0", "id": 999, "result": {"tools": [{"name": "bad"}]}})
            body = f"event: message\ndata: {stale}\n\nevent: message\ndata: {matching}\n\n"
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=body, request=request)
        return httpx.Response(200, headers={"Content-Type": "application/json"}, json={
            "jsonrpc": "2.0", "id": payload["id"],
            "result": {"content": [{"type": "text", "text": "ok"}], "isError": False},
        }, request=request)

    async def validate(url, *, allow_private=False):
        assert url == "https://example.com/mcp/private-path"
        assert allow_private is True
        return OutboundTarget("example.com", 443, ("93.184.216.34",))

    monkeypatch.setattr("backend.mcp.transport.validate_outbound_url", validate)
    transport = StreamableHTTPTransport(
        "https://example.com/mcp/private-path",
        token="test-secret",
        allow_private=True,
        http_transport=httpx.MockTransport(handler),
    )
    client = MCPClient(transport)
    await client.initialize()
    assert client.protocol_version == "2025-06-18"
    assert await client.list_tools() == []
    result = await client.call_tool("fake", {"value": "exact"})
    assert result["content"] == [{"type": "text", "text": "ok"}]
    assert transport.safe_destination() == "https://example.com"
    await client.close()
    assert requests[-1].method == "DELETE"
    assert "private-path" not in transport.safe_destination()
    assert "test-secret" not in transport.safe_destination()


@pytest.mark.asyncio
async def test_http_sse_returns_at_correlated_event_without_reading_to_eof() -> None:
    class OpenEndedStream(httpx.AsyncByteStream):
        def __init__(self, chunks):
            self.chunks = chunks
            self.release = asyncio.Event()
            self.read_past_match = False

        async def __aiter__(self):
            for chunk in self.chunks:
                yield chunk
            self.read_past_match = True
            await self.release.wait()

        async def aclose(self):
            self.release.set()

    matching = json.dumps({
        "jsonrpc": "2.0", "id": 7, "result": {"ok": "✓"},
    }, ensure_ascii=False).encode("utf-8")
    wire = (
        b": keepalive\r\n"
        b"data: {\"jsonrpc\":\"2.0\",\"id\":999,\"result\":{}}\r\n\r\n"
        b"data: " + matching + b"\r\n\r\n"
        b"data: {\"jsonrpc\":\"2.0\",\"id\":7,\"result\":{\"late\":true}}\r\n\r\n"
    )
    # Deliberately split CRLF and the multibyte character across chunks.
    stream = OpenEndedStream([wire[index:index + 5] for index in range(0, len(wire), 5)])

    async def handler(request):
        return httpx.Response(
            200, headers={"Content-Type": "text/event-stream"},
            stream=stream, request=request,
        )

    transport = StreamableHTTPTransport(
        "https://example.com/mcp",
        maximum_response_bytes=1024,
        target=OutboundTarget("example.com", 443, ("93.184.216.34",)),
        http_transport=httpx.MockTransport(handler),
    )
    response = await asyncio.wait_for(transport.send(MCPRequest("ping", id=7)), 1)
    assert response.result == {"ok": "✓"}
    assert not stream.read_past_match
    await transport.close()


def test_sse_multiline_cr_framing_and_uncorrelated_eof() -> None:
    response = StreamableHTTPTransport._from_sse(
        b'data: {"jsonrpc":"2.0",\rdata: "id":"abc",\rdata: "result":{}}\r\r',
        "abc",
    )
    assert response.id == "abc"
    assert response.result == {}
    with pytest.raises(MCPError, match="correlated"):
        StreamableHTTPTransport._from_sse(
            b'data: {"jsonrpc":"2.0","id":999,"result":{}}\n\n', 1,
        )


@pytest.mark.asyncio
async def test_http_refuses_redirects_mismatched_ids_and_oversized_responses(monkeypatch) -> None:
    async def validate(url, *, allow_private=False):
        return OutboundTarget("example.com", 443, ("93.184.216.34",))

    monkeypatch.setattr("backend.mcp.transport.validate_outbound_url", validate)
    calls = 0

    async def redirect(request):
        nonlocal calls
        calls += 1
        return httpx.Response(307, headers={"Location": "https://other.invalid/"}, request=request)

    transport = StreamableHTTPTransport("https://example.com/mcp", http_transport=httpx.MockTransport(redirect))
    with pytest.raises(MCPError, match="HTTP 307"):
        await transport.send(MCPRequest("initialize", id=1))
    assert calls == 1
    await transport.close()

    async def mismatch(request):
        return httpx.Response(200, headers={"Content-Type": "application/json"}, json={
            "jsonrpc": "2.0", "id": 999, "result": {},
        }, request=request)

    transport = StreamableHTTPTransport("https://example.com/mcp", http_transport=httpx.MockTransport(mismatch))
    with pytest.raises(MCPError, match="mismatched"):
        await transport.send(MCPRequest("ping", id=1))
    await transport.close()

    async def large(request):
        return httpx.Response(200, headers={"Content-Type": "application/json"}, content=b"x" * 2048, request=request)

    transport = StreamableHTTPTransport(
        "https://example.com/mcp", maximum_response_bytes=1024,
        http_transport=httpx.MockTransport(large),
    )
    with pytest.raises(MCPError, match="too large"):
        await transport.send(MCPRequest("ping", id=1))
    await transport.close()


@pytest.mark.asyncio
async def test_stdio_correlates_noise_and_drains_stderr(tmp_path) -> None:
    script = tmp_path / "fake_mcp.py"
    script.write_text("""import json, sys
for line in sys.stdin:
    request = json.loads(line)
    method = request.get('method')
    if method == 'notifications/initialized':
        continue
    if method == 'initialize':
        sys.stderr.write('x' * 200000)
        sys.stderr.flush()
        result = {'protocolVersion': '2025-11-25', 'capabilities': {'tools': {}}, 'serverInfo': {'name': 'child', 'version': '1'}}
    elif method == 'tools/list':
        print(json.dumps({'jsonrpc': '2.0', 'method': 'notifications/tools/list_changed'}), flush=True)
        print(json.dumps({'jsonrpc': '2.0', 'id': 999, 'result': {'tools': []}}), flush=True)
        result = {'tools': []}
    else:
        result = {'content': [{'type': 'text', 'text': 'child-ok'}], 'isError': False}
    print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': result}), flush=True)
""")
    transport = StdioTransport([sys.executable, "-u", str(script)], cwd=tmp_path, response_timeout=5)
    client = MCPClient(transport)
    await client.initialize()
    assert await client.list_tools() == []
    result = await client.call_tool("fake", {})
    assert result["content"][0]["text"] == "child-ok"
    assert transport.stderr_bytes_observed >= 200_000
    process = transport._process
    await client.close()
    await client.close()
    assert process is not None and process.returncode is not None


@pytest.mark.asyncio
async def test_stdio_deadline_does_not_retry(tmp_path) -> None:
    marker = tmp_path / "count.txt"
    script = tmp_path / "silent.py"
    script.write_text(f"""import sys, time
with open({str(marker)!r}, 'a') as handle:
    handle.write('called\\n')
time.sleep(10)
""")
    transport = StdioTransport([sys.executable, "-u", str(script)], response_timeout=0.1)
    with pytest.raises(MCPError, match="not retried"):
        await transport.send(MCPRequest("initialize", id=1))
    await transport.close()
    await asyncio.sleep(0.05)
    assert marker.read_text().splitlines() == ["called"]


@pytest.mark.asyncio
async def test_real_local_stdio_server_round_trip(tmp_path) -> None:
    root = Path(__file__).resolve().parent.parent
    env = {
        "PATH": os.getenv("PATH", ""),
        "PYTHONPATH": str(root),
        "PYTHONIOENCODING": "utf-8",
        "ULTRON_DATA_DIR": str(tmp_path / "data"),
        "ULTRON_DB_PATH": str(tmp_path / "data" / "stdio.db"),
        "ULTRON_WORKSPACE_DIR": str(tmp_path / "workspace"),
        "ULTRON_MCP_STDIO_ENABLE": "ENABLE LOCAL MCP",
        "ULTRON_MCP_STDIO_TOOLS": "calculate,get_datetime",
    }
    if os.getenv("SYSTEMROOT"):
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    client = MCPClient(StdioTransport(
        [sys.executable, "-m", "backend.mcp.stdio_server"],
        cwd=root,
        env=env,
        response_timeout=10,
    ))
    await client.initialize()
    assert client.protocol_version == LATEST_PROTOCOL_VERSION
    assert {tool.name for tool in await client.list_tools()} == {"calculate", "get_datetime"}
    result = await client.call_tool("calculate", {"expression": "6 * 7"})
    assert json.loads(result["content"][0]["text"])["result"] == 42
    await client.close()


@pytest.mark.asyncio
async def test_http_session_replacement_is_rejected_and_delete_is_bounded(monkeypatch) -> None:
    async def validate(url, *, allow_private=False):
        return OutboundTarget("example.com", 443, ("93.184.216.34",))

    monkeypatch.setattr("backend.mcp.transport.validate_outbound_url", validate)
    deleted = False
    replacement_session = "session-2"

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal deleted
        payload = json.loads(request.content) if request.content else {}
        if request.method == "DELETE":
            deleted = True
            assert request.headers["Mcp-Session-Id"] == "session-1"
            return httpx.Response(200, content=b"x" * 2048, request=request)
        if payload["method"] == "initialize":
            return httpx.Response(200, headers={
                "Content-Type": "application/json", "Mcp-Session-Id": "session-1",
            }, json={"jsonrpc": "2.0", "id": payload["id"], "result": {
                "protocolVersion": "2025-11-25",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake", "version": "1"},
            }}, request=request)
        if payload["method"] == "notifications/initialized":
            return httpx.Response(202, request=request)
        return httpx.Response(200, headers={
            "Content-Type": "application/json", "Mcp-Session-Id": replacement_session,
        }, json={"jsonrpc": "2.0", "id": payload["id"], "result": {"tools": []}}, request=request)

    transport = StreamableHTTPTransport(
        "https://example.com/mcp",
        maximum_response_bytes=1024,
        http_transport=httpx.MockTransport(handler),
    )
    client = MCPClient(transport)
    await client.initialize()
    with pytest.raises(MCPError, match="session changed"):
        await client.list_tools()
    assert transport.session_id == "session-1"
    replacement_session = "bad session"
    with pytest.raises(MCPError, match="invalid session identifier"):
        await client.list_tools()
    assert transport.session_id == "session-1"
    await client.close()
    assert deleted
    assert transport._client is None


@pytest.mark.asyncio
async def test_unsupported_initialize_version_disconnects_without_retry(monkeypatch) -> None:
    async def validate(url, *, allow_private=False):
        return OutboundTarget("example.com", 443, ("93.184.216.34",))

    monkeypatch.setattr("backend.mcp.transport.validate_outbound_url", validate)
    methods = []

    async def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "DELETE":
            return httpx.Response(200, request=request)
        payload = json.loads(request.content)
        return httpx.Response(200, headers={
            "Content-Type": "application/json", "Mcp-Session-Id": "session-1",
        }, json={"jsonrpc": "2.0", "id": payload["id"], "result": {
            "protocolVersion": "2026-07-28",
            "capabilities": {},
            "serverInfo": {"name": "future", "version": "1"},
        }}, request=request)

    client = MCPClient(StreamableHTTPTransport(
        "https://example.com/mcp", http_transport=httpx.MockTransport(handler),
    ))
    with pytest.raises(MCPError, match="unsupported protocol version"):
        await client.initialize()
    assert client._closed
    assert methods == ["POST", "DELETE"]
    with pytest.raises(MCPError, match="closed"):
        await client.initialize()
    assert methods == ["POST", "DELETE"]


@pytest.mark.asyncio
async def test_stdio_timeout_closes_process_before_any_explicit_reuse(tmp_path) -> None:
    script = tmp_path / "silent.py"
    script.write_text("import time\ntime.sleep(10)\n")
    transport = StdioTransport([sys.executable, "-u", str(script)], response_timeout=0.1)
    with pytest.raises(MCPError, match="not retried"):
        await transport.send(MCPRequest("initialize", id=1))
    assert transport._closed
    assert transport._process is None
    with pytest.raises(MCPError, match="closed"):
        await transport.send(MCPRequest("initialize", id=2))


@pytest.mark.asyncio
@pytest.mark.parametrize("output", ["", "not-json\n"])
async def test_stdio_eof_closes_transport_before_reuse(tmp_path, output) -> None:
    script = tmp_path / "eof.py"
    script.write_text(
        "import sys\n"
        "sys.stdin.readline()\n"
        f"sys.stdout.write({output!r})\n"
        "sys.stdout.flush()\n"
    )
    transport = StdioTransport([sys.executable, "-u", str(script)], response_timeout=2)
    with pytest.raises(MCPError, match="closed before a correlated response"):
        await transport.send(MCPRequest("ping", id=1))
    assert transport._closed
    assert transport._process is None
    with pytest.raises(MCPError, match="closed"):
        await transport.send(MCPRequest("ping", id=2))


@pytest.mark.asyncio
async def test_stdio_malformed_correlated_response_closes_transport(tmp_path) -> None:
    script = tmp_path / "malformed.py"
    script.write_text(
        "import sys\n"
        "sys.stdin.readline()\n"
        "print('{\"jsonrpc\":\"2.0\",\"id\":1,\"error\":{\"code\":\"bad\",\"message\":\"x\"}}', flush=True)\n"
        "import time; time.sleep(10)\n"
    )
    transport = StdioTransport([sys.executable, "-u", str(script)], response_timeout=2)
    with pytest.raises(MCPError, match="invalid correlated response"):
        await transport.send(MCPRequest("ping", id=1))
    assert transport._closed
    assert transport._process is None


@pytest.mark.asyncio
async def test_local_stdio_entry_caps_stdin_and_rejects_oversized_frame(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ULTRON_MCP_STDIO_ENABLE", stdio_server.ENABLE_PHRASE)
    monkeypatch.setenv("ULTRON_MCP_STDIO_TOOLS", "calculate")
    monkeypatch.setenv("ULTRON_DB_PATH", str(tmp_path / "stdio.db"))
    monkeypatch.setenv("ULTRON_WORKSPACE_DIR", str(tmp_path / "workspace"))

    class Input:
        def __init__(self):
            self.limits = []

        def readline(self, limit=-1):
            self.limits.append(limit)
            return b"x" * (MAX_MESSAGE_BYTES + 1)

    class Output:
        def __init__(self):
            self.data = bytearray()
            self.flushes = 0

        def write(self, value):
            self.data.extend(value)

        def flush(self):
            self.flushes += 1

    stdin = Input()
    stdout = Output()
    monkeypatch.setattr(stdio_server.sys, "stdin", SimpleNamespace(buffer=stdin))
    monkeypatch.setattr(stdio_server.sys, "stdout", SimpleNamespace(buffer=stdout))
    await stdio_server.serve()
    assert stdin.limits == [MAX_MESSAGE_BYTES + 1]
    assert stdout.flushes == 1
    response = MCPResponse.from_dict(bytes(stdout.data).strip())
    assert response.id is None
    assert response.error and response.error["code"] == -32600
