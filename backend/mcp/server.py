"""Allowlisted MCP basic-tools server over an injected ToolRegistry."""
from __future__ import annotations

from typing import Any, Awaitable, Callable, Collection

from ..tools import ToolContext, ToolError, ToolRegistry, serialize_tool_result
from .protocol import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    LATEST_PROTOCOL_VERSION,
    METHOD_NOT_FOUND,
    SUPPORTED_PROTOCOL_VERSIONS,
    MCPError,
    MCPRequest,
    MCPResponse,
)

PURE_LOCAL_TOOLS = frozenset({"calculate", "get_datetime"})
DEFAULT_PAGE_SIZE = 20

ToolAuthorizer = Callable[[str, dict[str, Any], ToolContext], Awaitable[None]]


class MCPServer:
    """Expose only explicit built-ins; remote annotations are never trusted here."""

    def __init__(
        self,
        registry: ToolRegistry,
        allowed_tools: Collection[str],
        *,
        name: str = "ULTRON ONE local tools",
        version: str = "0.1.0",
        authorizer: ToolAuthorizer | None = None,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> None:
        self.registry = registry
        self.allowed_tools = frozenset(allowed_tools)
        if len(self.allowed_tools) > 32 or any(not isinstance(name, str) or not name for name in self.allowed_tools):
            raise ValueError("MCP server allowlist must contain at most 32 non-empty tool names.")
        if not 1 <= page_size <= 100:
            raise ValueError("MCP server page size must be between 1 and 100.")
        self.name = name[:200]
        self.version = version[:100]
        self.authorizer = authorizer
        self.page_size = page_size
        self._initialized = False
        self._ready = False
        self._protocol_version: str | None = None
        sensitive = self.allowed_tools - PURE_LOCAL_TOOLS
        if sensitive and authorizer is None:
            raise ValueError("Non-pure local MCP tools require an explicit exact-call authorizer.")

    def _require_ready(self, request: MCPRequest) -> MCPResponse | None:
        if not self._ready:
            return MCPResponse.error_response(request.id, INVALID_REQUEST, "MCP initialize/initialized lifecycle is incomplete.")
        return None

    async def handle(self, request: MCPRequest) -> MCPResponse | None:
        if request.method == "initialize":
            return self._initialize(request)
        if request.method == "notifications/initialized":
            if request.notification and self._initialized and not self._ready:
                self._ready = True
            # JSON-RPC notifications never receive an error response.
            return None
        not_ready = self._require_ready(request)
        if not_ready is not None:
            return None if request.notification else not_ready
        if request.method == "ping":
            return None if request.notification else MCPResponse.result_response(request.id, {})
        if request.method == "tools/list":
            return None if request.notification else self._list_tools(request)
        if request.method == "tools/call":
            if request.notification:
                # Never execute a side effect from a one-way notification.
                return None
            return await self._call_tool(request)
        return None if request.notification else MCPResponse.error_response(
            request.id,
            METHOD_NOT_FOUND,
            "Unknown MCP method.",
        )

    def _initialize(self, request: MCPRequest) -> MCPResponse | None:
        if request.notification:
            return None
        if self._initialized:
            return MCPResponse.error_response(request.id, INVALID_REQUEST, "MCP server is already initialized.")
        params = request.params
        requested = params.get("protocolVersion")
        capabilities = params.get("capabilities")
        info = params.get("clientInfo")
        if (
            not isinstance(requested, str)
            or not isinstance(capabilities, dict)
            or not isinstance(info, dict)
            or not isinstance(info.get("name"), str)
            or not isinstance(info.get("version"), str)
            or len(info["name"]) > 200
            or len(info["version"]) > 100
        ):
            return MCPResponse.error_response(request.id, INVALID_PARAMS, "Invalid MCP initialize parameters.")
        version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
        self._protocol_version = version
        self._initialized = True
        self._ready = False
        return MCPResponse.result_response(request.id, {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": self.name, "version": self.version},
        })

    def _tool_entry(self, name: str) -> dict[str, Any] | None:
        tool = self.registry.get(name)
        if not tool or tool.dynamic or tool.source != "built-in" or name not in self.allowed_tools:
            return None
        entry: dict[str, Any] = {
            "name": name,
            "description": tool.description,
            "inputSchema": tool.parameters,
        }
        if self._protocol_version != "2025-03-26":
            entry["title"] = name.replace("_", " ").title()
            if name in PURE_LOCAL_TOOLS:
                entry["annotations"] = {
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                }
        return entry

    def _list_tools(self, request: MCPRequest) -> MCPResponse:
        cursor = request.params.get("cursor")
        if cursor is None:
            offset = 0
        elif isinstance(cursor, str) and cursor.isascii() and cursor.isdigit() and len(cursor) <= 8:
            offset = int(cursor)
        else:
            return MCPResponse.error_response(request.id, INVALID_PARAMS, "Invalid MCP pagination cursor.")
        entries = [
            entry
            for name in sorted(self.allowed_tools)
            if (entry := self._tool_entry(name)) is not None
        ]
        if offset > len(entries):
            return MCPResponse.error_response(request.id, INVALID_PARAMS, "MCP pagination cursor is out of range.")
        page = entries[offset:offset + self.page_size]
        end = offset + len(page)
        result: dict[str, Any] = {"tools": page}
        if end < len(entries):
            result["nextCursor"] = str(end)
        return MCPResponse.result_response(request.id, result)

    async def _call_tool(self, request: MCPRequest) -> MCPResponse:
        name = request.params.get("name")
        arguments = request.params.get("arguments", {})
        if not isinstance(name, str) or not name or not isinstance(arguments, dict):
            return MCPResponse.error_response(request.id, INVALID_PARAMS, "tools/call requires a name and object arguments.")
        if name not in self.allowed_tools:
            return MCPResponse.error_response(request.id, INVALID_PARAMS, "Unknown or disabled MCP tool.")
        context = ToolContext(
            run_id=f"mcp-{request.id}",
            session_id="local-mcp-stdio",
            allowed_tools=set(self.allowed_tools),
        )
        try:
            tool = self.registry.validate_call(name, arguments, set(self.allowed_tools))
            if tool.dynamic or tool.source != "built-in":
                raise PermissionError("Only explicit built-in tools can be served over MCP.")
            if self.authorizer is not None:
                await self.authorizer(name, arguments, context)
            result = await self.registry.execute(name, arguments, context)
            text = serialize_tool_result(result)
            return MCPResponse.result_response(request.id, {
                "content": [{"type": "text", "text": text}],
                "isError": False,
            })
        except (ToolError, PermissionError, ValueError) as exc:
            # Tool failures belong in CallToolResult so a model can inspect the
            # error; unknown/disabled tools were rejected above as protocol errors.
            return MCPResponse.result_response(request.id, {
                "content": [{"type": "text", "text": f"Local tool error: {str(exc)[:500]}"}],
                "isError": True,
            })
        except Exception:
            return MCPResponse.result_response(request.id, {
                "content": [{"type": "text", "text": "Local tool failed unexpectedly; raw error details were withheld."}],
                "isError": True,
            })

    async def handle_message(self, message: str | bytes) -> MCPResponse | None:
        try:
            request = MCPRequest.from_json(message)
        except MCPError as exc:
            return MCPResponse.error_response(None, exc.code, exc.message)
        return await self.handle(request)


__all__ = ["MCPServer", "PURE_LOCAL_TOOLS", "ToolAuthorizer"]
