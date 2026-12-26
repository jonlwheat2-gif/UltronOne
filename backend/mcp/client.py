"""MCP client with negotiated lifecycle, paginated discovery, and bounded calls."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from .. import __version__
from ..json_schema import SchemaError
from .protocol import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    LATEST_PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    MCPError,
    MCPRequest,
    MCPResponse,
    MCPTool,
)
from .transport import MCPTransport

MAX_TOOL_PAGES = 10
MAX_DISCOVERED_TOOLS = 100
MAX_CALL_ARGUMENT_BYTES = 30_000
MAX_CALL_RESULT_BYTES = 100_000
MAX_CONTENT_BLOCKS = 50


class MCPClient:
    def __init__(self, transport: MCPTransport) -> None:
        self.transport = transport
        self._next_id = 1
        self._request_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._closed = False
        self._initialized = False
        self.protocol_version: str | None = None
        self.capabilities: dict[str, Any] = {}
        self.server_info: dict[str, str] = {}

    def _raise_if_closed(self) -> None:
        if self._closed:
            raise MCPError(INTERNAL_ERROR, "MCP client is closed.")

    async def _send(self, method: str, params: dict[str, Any] | None = None) -> MCPResponse:
        async with self._request_lock:
            self._raise_if_closed()
            request = MCPRequest(method=method, params=params or {}, id=self._next_id)
            self._next_id += 1
            response = await self.transport.send(request)
        if response.id != request.id:
            raise MCPError(INTERNAL_ERROR, "MCP response id does not match the request.")
        if response.error is not None:
            # Error data is retained nowhere: remote data can echo credentials or
            # inject misleading instructions into logs and approval surfaces.
            raise MCPError(
                response.error["code"],
                f"Remote MCP error: {response.error['message']}",
            )
        return response

    async def initialize(self) -> dict[str, Any]:
        if self._initialized:
            raise MCPError(INVALID_PARAMS, "MCP client is already initialized.")
        try:
            response = await self._send(
                "initialize",
                {
                    "protocolVersion": LATEST_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "ULTRON ONE", "version": __version__},
                },
            )
            result = response.result
            if not isinstance(result, dict):
                raise MCPError(INTERNAL_ERROR, "MCP initialize result must be an object.")
            version = result.get("protocolVersion")
            if version not in SUPPORTED_PROTOCOL_VERSIONS:
                raise MCPError(INVALID_PARAMS, "MCP server selected an unsupported protocol version; disconnected without retry.")
            capabilities = result.get("capabilities", {})
            info = result.get("serverInfo", {})
            if not isinstance(capabilities, dict) or not isinstance(info, dict):
                raise MCPError(INTERNAL_ERROR, "MCP initialize capabilities or serverInfo is invalid.")
            name, info_version = info.get("name"), info.get("version")
            if not isinstance(name, str) or not isinstance(info_version, str) or len(name) > 200 or len(info_version) > 100:
                raise MCPError(INTERNAL_ERROR, "MCP serverInfo is invalid.")
            self.transport.set_protocol_version(version)
            await self.notify("notifications/initialized")
            self.protocol_version = version
            self.capabilities = capabilities
            self.server_info = {"name": name, "version": info_version}
            self._initialized = True
            return result
        except BaseException:
            # A failed/unsupported handshake is never reusable. In particular,
            # an unsupported returned version requires disconnection.
            try:
                await self.close()
            except Exception:
                pass
            raise

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        async with self._request_lock:
            self._raise_if_closed()
            await self.transport.send_notification(MCPRequest(method=method, params=params or {}, id=None))

    def _require_initialized(self) -> None:
        self._raise_if_closed()
        if not self._initialized:
            raise MCPError(INVALID_PARAMS, "MCP initialize handshake has not completed.")

    async def list_tools(self) -> list[MCPTool]:
        self._require_initialized()
        tools: list[MCPTool] = []
        names: set[str] = set()
        cursors: set[str] = set()
        cursor: str | None = None
        for _ in range(MAX_TOOL_PAGES):
            params = {"cursor": cursor} if cursor is not None else {}
            response = await self._send("tools/list", params)
            result = response.result
            if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
                raise MCPError(INTERNAL_ERROR, "MCP tools/list result is invalid.")
            for raw in result["tools"]:
                if len(tools) >= MAX_DISCOVERED_TOOLS:
                    raise MCPError(INTERNAL_ERROR, "MCP server exposed too many tools.")
                try:
                    tool = MCPTool.from_dict(raw)
                except (SchemaError, TypeError, ValueError) as exc:
                    raise MCPError(INVALID_PARAMS, f"MCP tool definition was rejected: {exc}") from exc
                if tool.name in names:
                    raise MCPError(INVALID_PARAMS, "MCP server returned duplicate tool names.")
                names.add(tool.name)
                tools.append(tool)
            next_cursor = result.get("nextCursor")
            if next_cursor is None:
                return tools
            if not isinstance(next_cursor, str) or not next_cursor or len(next_cursor) > 256 or next_cursor in cursors:
                raise MCPError(INTERNAL_ERROR, "MCP tools/list returned an invalid or repeated cursor.")
            cursors.add(next_cursor)
            cursor = next_cursor
        raise MCPError(INTERNAL_ERROR, "MCP tools/list exceeded the page limit.")

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        self._require_initialized()
        if not isinstance(name, str) or not name or len(name) > 128:
            raise MCPError(INVALID_PARAMS, "MCP tool name is invalid.")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            # Do not coerce falsy arrays/strings/numbers/booleans to an object:
            # that could execute a different call than the caller requested.
            raise MCPError(INVALID_PARAMS, "MCP tool arguments must be an object.")
        try:
            encoded_arguments = json.dumps(arguments, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise MCPError(INVALID_PARAMS, "MCP tool arguments must contain finite JSON values.") from exc
        if len(encoded_arguments) > MAX_CALL_ARGUMENT_BYTES:
            raise MCPError(INVALID_PARAMS, "MCP tool arguments are too large.")
        response = await self._send("tools/call", {"name": name, "arguments": arguments})
        result = response.result
        if not isinstance(result, dict) or not isinstance(result.get("content"), list):
            raise MCPError(INTERNAL_ERROR, "MCP tools/call result is invalid.")
        if len(result["content"]) > MAX_CONTENT_BLOCKS:
            raise MCPError(INTERNAL_ERROR, "MCP tool returned too many content blocks.")
        content: list[dict[str, str]] = []
        text_size = 0
        for block in result["content"]:
            # Binary, embedded resources, and resource links are not silently
            # discarded or rendered in this slice; reject the whole result.
            if not isinstance(block, dict) or block.get("type") != "text" or not isinstance(block.get("text"), str):
                raise MCPError(INTERNAL_ERROR, "MCP tool returned an unsupported content block.")
            text = block["text"]
            text_size += len(text.encode("utf-8"))
            if len(text) > 20_000 or text_size > MAX_CALL_RESULT_BYTES:
                raise MCPError(INTERNAL_ERROR, "MCP tool text result is too large.")
            content.append({"type": "text", "text": text})
        structured = result.get("structuredContent")
        if structured is not None and not isinstance(structured, dict):
            raise MCPError(INTERNAL_ERROR, "MCP structuredContent must be an object.")
        is_error = result.get("isError", False)
        if not isinstance(is_error, bool):
            raise MCPError(INTERNAL_ERROR, "MCP isError must be boolean.")
        try:
            encoded_result = json.dumps({"content": content, "structuredContent": structured}, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise MCPError(INTERNAL_ERROR, "MCP tool result must contain finite JSON values.") from exc
        if len(encoded_result) > MAX_CALL_RESULT_BYTES:
            raise MCPError(INTERNAL_ERROR, "MCP tool result is too large.")
        return {
            "content": content,
            "structuredContent": structured,
            "isError": is_error,
            "untrusted": True,
        }

    async def close(self) -> None:
        # Do not wait for _request_lock: closing the transport is what interrupts
        # a blocked read. Queued/new requests fail before touching the transport.
        async with self._close_lock:
            if self._closed:
                return
            self._closed = True
            self._initialized = False
            await self.transport.close()

    async def __aenter__(self) -> MCPClient:
        await self.transport.open()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()


__all__ = ["MCPClient"]
