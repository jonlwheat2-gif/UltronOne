"""Explicit opt-in stdio entry point for pure local ULTRON ONE tools.

Run only as a user-launched child, for example with an absolute Python path:
  ULTRON_MCP_STDIO_ENABLE="ENABLE LOCAL MCP"
  ULTRON_MCP_STDIO_TOOLS="calculate,get_datetime"
  python -m backend.mcp.stdio_server

No network listener is created. Other tools are refused at startup.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from ..config import DATA_DIR, WORKSPACE_DIR
from ..database import Database
from ..evolution import ProposalStore
from ..memory import MemoryStore
from ..tools import ToolRegistry
from .protocol import MAX_MESSAGE_BYTES, MCPError, MCPResponse
from .server import MCPServer, PURE_LOCAL_TOOLS

ENABLE_PHRASE = "ENABLE LOCAL MCP"


def configured_tools() -> frozenset[str]:
    if os.getenv("ULTRON_MCP_STDIO_ENABLE", "") != ENABLE_PHRASE:
        raise ValueError("Local MCP stdio serving requires the exact enable phrase.")
    raw = os.getenv("ULTRON_MCP_STDIO_TOOLS", "")
    names = frozenset(item.strip() for item in raw.split(",") if item.strip())
    if not names or len(names) > 8 or not names.issubset(PURE_LOCAL_TOOLS):
        raise ValueError("Local MCP stdio tools must be an explicit non-empty subset of calculate,get_datetime.")
    return names


async def serve() -> None:
    names = configured_tools()
    # A fresh registry contains built-ins only; external MCP tools can never be
    # recursively exposed through this child. No agent runtime or provider is made.
    db = Database(Path(os.getenv("ULTRON_DB_PATH", str(DATA_DIR / "ultron.db"))))
    memory = MemoryStore(db)
    proposals = ProposalStore(db)
    registry = ToolRegistry(db, memory, proposals, Path(os.getenv("ULTRON_WORKSPACE_DIR", str(WORKSPACE_DIR))))
    server = MCPServer(registry, names)
    while True:
        # Cap the read itself, not just the subsequent validation. An oversized
        # frame is fatal rather than leaving its remaining bytes to be parsed as
        # a second, smuggled JSON-RPC message.
        line = await asyncio.to_thread(sys.stdin.buffer.readline, MAX_MESSAGE_BYTES + 1)
        if not line:
            return
        oversized = len(line) > MAX_MESSAGE_BYTES
        if oversized:
            response = MCPResponse.error_response(None, -32600, "MCP message is too large.")
        else:
            try:
                response = await server.handle_message(line)
            except MCPError as exc:
                response = MCPResponse.error_response(None, exc.code, exc.message)
        if response is not None:
            sys.stdout.buffer.write(response.to_json().encode("utf-8") + b"\n")
            sys.stdout.buffer.flush()
        if oversized:
            return


def main() -> int:
    try:
        asyncio.run(serve())
        return 0
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
