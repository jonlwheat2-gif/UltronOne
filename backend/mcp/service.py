"""Persistent, disabled-by-default MCP configuration and execution policy."""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
import sqlite3
import uuid
from functools import partial, wraps
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from ..config import WORKSPACE_DIR
from ..database import Database, utc_now
from ..json_schema import SchemaError, validate_arguments
from ..network import NetworkPolicyError, validate_url_syntax
from ..security import CredentialVault
from ..tools import ToolContext, ToolRegistry
from .client import MCPClient
from .loader import (
    MCPToolAdapter,
    definition_digest,
    discover_mcp_tools,
    legacy_definition_digest,
    policy_digest,
    public_tool_name,
)
from .protocol import INTERNAL_ERROR, MCPError, MCPTool
from .transport import StdioTransport, StreamableHTTPTransport

MAX_SERVERS = 32
MAX_AUDIT_GLOBAL = 5000
MAX_AUDIT_PER_SERVER = 200
CONFIRMATIONS = {
    "enable": "ENABLE MCP",
    "disable": "DISABLE MCP",
    "connect": "CONNECT MCP",
    "allow_tool": "ALLOW MCP TOOL",
    "disable_tool": "DISABLE MCP TOOL",
    "update": "UPDATE MCP",
    "delete": "DELETE MCP",
    "create_stdio": "ALLOW MCP PROCESS",
}


class MCPServiceError(RuntimeError):
    def __init__(self, message: str, *, status_code: int = 400, kind: str = "invalid_config") -> None:
        self.status_code = status_code
        self.kind = kind
        super().__init__(message)


ClientFactory = Callable[[dict[str, Any], bool], MCPClient]


def _tracked_operation(method: Callable[..., Any]) -> Callable[..., Any]:
    """Cancel and join in-flight work before reset/close can delete its state."""
    @wraps(method)
    async def wrapped(self: MCPService, *args: Any, **kwargs: Any) -> Any:
        task, generation = self._begin_operation()
        try:
            result = await method(self, *args, **kwargs)
            self._check_operation(generation)
            return result
        finally:
            self._end_operation(task, generation)

    return wrapped


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _safe_destination(url: str) -> str:
    parsed = urlparse(url)
    host = parsed.hostname or "invalid"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    try:
        port = parsed.port
    except ValueError:
        port = None
    default = 443 if parsed.scheme == "https" else 80
    return f"{parsed.scheme}://{host}" + (f":{port}" if port and port != default else "")


def _error_kind(exc: Exception) -> str:
    if isinstance(exc, MCPServiceError):
        return exc.kind
    text = str(exc).lower()
    if isinstance(exc, asyncio.TimeoutError) or "timed out" in text or "timeout" in text:
        return "timeout"
    if "too large" in text or "line limit" in text:
        return "response_too_large"
    if isinstance(exc, NetworkPolicyError) or "network policy" in text or "private/lan" in text:
        return "network_policy"
    if isinstance(exc, MCPError):
        return "protocol_error"
    if isinstance(exc, SchemaError) or "schema" in text or "definition" in text:
        return "invalid_discovery"
    return "transport_error"


class MCPService:
    def __init__(
        self,
        db: Database,
        vault: CredentialVault,
        tools: ToolRegistry,
        *,
        workspace_dir: Path = WORKSPACE_DIR,
        client_factory: ClientFactory | None = None,
        legacy_vault: CredentialVault | None = None,
    ) -> None:
        self.db = db
        self.vault = vault
        self.legacy_vault = legacy_vault
        self.tools = tools
        self.workspace_dir = workspace_dir.resolve()
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self._client_factory = client_factory or self._default_client_factory
        self._clients: dict[str, tuple[int, MCPClient]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._reset_lock = asyncio.Lock()
        self._operations: dict[asyncio.Task[Any], tuple[int, int]] = {}
        self._generation = 0
        self._transitioning = False

    def _ensure_accepting(self) -> None:
        if self._transitioning:
            raise MCPServiceError(
                "MCP runtime is resetting or shutting down; retry after the transition.",
                status_code=409,
                kind="runtime_transition",
            )

    def _begin_operation(self) -> tuple[asyncio.Task[Any] | None, int]:
        self._ensure_accepting()
        task = asyncio.current_task()
        generation = self._generation
        if task is not None:
            existing = self._operations.get(task)
            if existing is not None and existing[0] != generation:
                raise MCPServiceError("MCP operation generation changed; retry the request.", status_code=409, kind="conflict")
            self._operations[task] = (generation, (existing[1] if existing else 0) + 1)
        return task, generation

    def _end_operation(self, task: asyncio.Task[Any] | None, generation: int) -> None:
        if task is None:
            return
        existing = self._operations.get(task)
        if existing is None or existing[0] != generation:
            return
        if existing[1] <= 1:
            self._operations.pop(task, None)
        else:
            self._operations[task] = (generation, existing[1] - 1)

    def _check_operation(self, generation: int) -> None:
        if self._transitioning or generation != self._generation:
            raise MCPServiceError(
                "MCP policy changed during a runtime transition; no further action was taken. Retry with fresh state.",
                status_code=409,
                kind="conflict",
            )

    async def _stop_operations(self) -> None:
        current = asyncio.current_task()
        if current is not None and current in self._operations:
            raise MCPServiceError("MCP reset cannot run inside one of its own operations.", status_code=409, kind="conflict")
        tasks = [task for task in self._operations if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        clients = list(self._clients.values())
        self._clients.clear()
        for _, client in clients:
            try:
                await client.close()
            except Exception:
                pass
        self._locks.clear()

    def _default_client_factory(self, config: dict[str, Any], allow_private: bool) -> MCPClient:
        if config["transport"] == "streamable_http":
            return MCPClient(StreamableHTTPTransport(
                config["url"],
                token=config.get("token") or None,
                allow_private=allow_private,
            ))
        if config["transport"] == "stdio":
            env = {
                key: value
                for key, value in {
                    "PATH": os.getenv("PATH", ""),
                    "SYSTEMROOT": os.getenv("SYSTEMROOT", ""),
                    "COMSPEC": os.getenv("COMSPEC", ""),
                    "PATHEXT": os.getenv("PATHEXT", ""),
                    "LANG": "C.UTF-8",
                    "PYTHONIOENCODING": "utf-8",
                }.items()
                if value
            }
            return MCPClient(StdioTransport(
                [config["command"], *config.get("args", [])],
                cwd=self.workspace_dir,
                env=env,
            ))
        raise MCPServiceError("Unsupported MCP transport.")

    def _lock(self, server_id: str) -> asyncio.Lock:
        return self._locks.setdefault(server_id, asyncio.Lock())

    def _row(self, server_id: str) -> sqlite3.Row:
        row = self.db.query_one("SELECT * FROM mcp_servers WHERE id = ?", (server_id,))
        if not row:
            raise MCPServiceError("MCP server not found.", status_code=404, kind="not_found")
        return row

    def _tool_row(self, server_id: str, remote_name: str) -> sqlite3.Row:
        row = self.db.query_one(
            "SELECT * FROM mcp_tools WHERE server_id = ? AND remote_name = ?",
            (server_id, remote_name),
        )
        if not row:
            raise MCPServiceError("MCP tool discovery record not found; reconnect and review it again.", status_code=404, kind="not_found")
        return row

    @staticmethod
    def _name(value: Any) -> str:
        if not isinstance(value, str):
            raise MCPServiceError("MCP server name must be a string.")
        name = value.strip()
        if not 2 <= len(name) <= 80 or any(ord(c) < 32 or ord(c) == 127 for c in name):
            raise MCPServiceError("MCP server name must contain 2–80 printable characters.")
        return name

    def _check_name(self, name: str, exclude_id: str | None = None) -> None:
        row = self.db.query_one(
            "SELECT id FROM mcp_servers WHERE lower(name) = lower(?) AND id != ?",
            (name, exclude_id or ""),
        )
        if row:
            raise MCPServiceError("An MCP server with this name already exists.", status_code=409, kind="conflict")
        count = self.db.query_one("SELECT COUNT(*) AS count FROM mcp_servers")["count"]
        if not exclude_id and count >= MAX_SERVERS:
            raise MCPServiceError(f"At most {MAX_SERVERS} MCP servers can be configured.", status_code=409, kind="limit")

    def _validated_config(
        self,
        *,
        transport: str,
        url: str | None,
        command: str | None,
        args: list[str] | None,
        token: str | None,
        allow_private: bool,
    ) -> tuple[dict[str, Any], str, str]:
        if not isinstance(allow_private, bool):
            raise MCPServiceError("Private-network permission must be boolean.")
        if transport not in {"streamable_http", "stdio"}:
            raise MCPServiceError("MCP transport must be streamable_http or stdio.")
        if token is not None and (
            not isinstance(token, str)
            or len(token) > 20_000
            or any(ord(c) < 32 or ord(c) == 127 for c in token)
        ):
            raise MCPServiceError("MCP bearer token is invalid or too long.")
        token = token or ""
        if transport == "streamable_http":
            if command or args:
                raise MCPServiceError("Streamable HTTP configuration accepts a URL, not a stdio command.")
            if not isinstance(url, str) or not 8 <= len(url.strip()) <= 2000:
                raise MCPServiceError("MCP endpoint URL must contain 8–2,000 characters.")
            url = url.strip()
            try:
                # Syntax/literal-IP policy is checked now; DNS is deliberately
                # resolved only during explicit connect or approved execution.
                validate_url_syntax(url, allow_private=allow_private)
            except NetworkPolicyError as exc:
                safe = str(exc).replace("Provider", "MCP").replace("provider", "MCP")
                raise MCPServiceError(safe, kind="network_policy") from exc
            config = {"version": 1, "transport": transport, "url": url, "token": token}
            return config, _safe_destination(url), CredentialVault.hint(token) if token else ""

        if url:
            raise MCPServiceError("Stdio configuration accepts an absolute executable, not a URL.")
        if not isinstance(command, str) or not command or len(command) > 1000 or "\x00" in command:
            raise MCPServiceError("MCP stdio executable must be an absolute path.")
        executable = Path(command)
        if not executable.is_absolute():
            raise MCPServiceError("MCP stdio executable must be an absolute path; PATH search and shell commands are not allowed.")
        try:
            resolved = executable.resolve(strict=True)
        except OSError as exc:
            raise MCPServiceError("MCP stdio executable is unavailable; the saved opt-in was not enabled.", kind="runtime_unavailable") from exc
        if not resolved.is_file() or not os.access(resolved, os.X_OK):
            raise MCPServiceError("MCP stdio executable must be an executable file.", kind="runtime_unavailable")
        if args is None:
            args = []
        if (
            not isinstance(args, list)
            or len(args) > 16
            or any(not isinstance(arg, str) or len(arg) > 2000 or any(ord(c) < 32 or ord(c) == 127 for c in arg) for arg in args)
        ):
            raise MCPServiceError("MCP stdio arguments must be at most 16 printable strings.")
        config = {
            "version": 1,
            "transport": transport,
            "command": str(resolved),
            "args": list(args),
            "executable_size": resolved.stat().st_size,
            "executable_mtime_ns": resolved.stat().st_mtime_ns,
        }
        if len(_json(config).encode("utf-8")) > 30_000:
            raise MCPServiceError("MCP stdio configuration is too large.")
        return config, "Local stdio child process", ""

    def _config(self, row: sqlite3.Row) -> dict[str, Any]:
        ciphertext = row["encrypted_config"]
        migrated_credential = False
        try:
            plaintext = self.vault.decrypt(ciphertext)
        except Exception as current_error:
            if self.legacy_vault is None or self.legacy_vault is self.vault:
                raise MCPServiceError(
                    "MCP configuration cannot be decrypted. Restore the original credential key or re-enter the server configuration.",
                    kind="credential_unavailable",
                ) from current_error
            try:
                # Early development snapshots used the provider's shared key
                # domain. Decrypt only an MCP row, validate it fully, then move
                # it to the dedicated domain; new ciphertext is never shared.
                plaintext = self.legacy_vault.decrypt(ciphertext)
                migrated_credential = True
            except Exception as legacy_error:
                raise MCPServiceError(
                    "MCP configuration cannot be decrypted. Restore the original credential key or re-enter the server configuration.",
                    kind="credential_unavailable",
                ) from legacy_error
        try:
            config = json.loads(plaintext)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise MCPServiceError("MCP saved configuration is invalid; it remains disabled.", kind="invalid_config") from exc
        if not isinstance(config, dict) or config.get("version") != 1 or config.get("transport") != row["transport"]:
            raise MCPServiceError("MCP saved configuration is invalid; it remains disabled.", kind="invalid_config")
        normalized, destination, _ = self._validated_config(
            transport=row["transport"],
            url=config.get("url"),
            command=config.get("command"),
            args=config.get("args"),
            token=config.get("token"),
            allow_private=bool(row["allow_private_network"]),
        )
        if destination != row["destination"]:
            raise MCPServiceError("MCP saved destination does not match its encrypted configuration; it remains disabled.", kind="invalid_config")
        if row["transport"] == "stdio":
            stat = Path(normalized["command"]).stat()
            if (
                stat.st_size != config.get("executable_size")
                or stat.st_mtime_ns != config.get("executable_mtime_ns")
            ):
                raise MCPServiceError(
                    "The approved MCP stdio executable changed. Re-enter and explicitly approve it before use.",
                    kind="runtime_changed",
                )
        if migrated_credential:
            try:
                with self.db.transaction() as conn:
                    changed = conn.execute(
                        "UPDATE mcp_servers SET encrypted_config = ? WHERE id = ? AND encrypted_config = ?",
                        (self.vault.encrypt(_json(normalized)), row["id"], ciphertext),
                    )
                    if changed.rowcount == 1:
                        self._record(row, "credential_migrated", outcome="dedicated_domain", conn=conn)
            except Exception as exc:
                raise MCPServiceError(
                    "MCP credential-domain migration could not be completed and audited; the configuration remains disabled.",
                    kind="credential_migration_failed",
                ) from exc
        return normalized

    def _record(
        self,
        server: sqlite3.Row | None,
        event: str,
        *,
        server_id: str = "",
        server_name: str = "",
        tool_name: str = "",
        remote_name: str = "",
        context: ToolContext | None = None,
        destination: str = "",
        revision: int = 0,
        outcome: str = "",
        conn: sqlite3.Connection | None = None,
    ) -> None:
        if not re.fullmatch(r"[a-z_]{1,50}", event) or not re.fullmatch(r"[a-z_]{0,50}", outcome):
            raise ValueError("Invalid MCP audit event metadata.")
        sid = server["id"] if server is not None else server_id
        name = server["name"] if server is not None else server_name
        dest = server["destination"] if server is not None else destination
        rev = server["revision"] if server is not None else revision
        values = (
            sid[:100], name[:80], event, tool_name[:100], remote_name[:128],
            (context.run_id[:100] if context else None),
            (context.session_id[:100] if context else None),
            dest[:500], int(rev), outcome, utc_now(),
        )

        def insert(connection: sqlite3.Connection) -> None:
            connection.execute(
                "INSERT INTO mcp_audit("
                "server_id, server_name, event, tool_name, remote_name, run_id, session_id, "
                "destination, revision, outcome, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values,
            )
            connection.execute(
                f"DELETE FROM mcp_audit WHERE id NOT IN (SELECT id FROM mcp_audit ORDER BY id DESC LIMIT {MAX_AUDIT_GLOBAL})"
            )
            connection.execute(
                f"DELETE FROM mcp_audit WHERE server_id = ? AND id NOT IN ("
                f"SELECT id FROM mcp_audit WHERE server_id = ? ORDER BY id DESC LIMIT {MAX_AUDIT_PER_SERVER})",
                (sid, sid),
            )

        if conn is not None:
            insert(conn)
        else:
            with self.db.transaction() as connection:
                insert(connection)

    def _scrub_approval_policy(self, removed_names: list[str]) -> None:
        if not removed_names:
            return
        settings = self.db.get_settings()
        required = settings.get("tool_approval_required", [])
        if isinstance(required, list):
            remaining = [name for name in required if name not in set(removed_names)]
            if remaining != required:
                self.db.set_settings({"tool_approval_required": remaining})

    def _tool_from_row(self, row: sqlite3.Row) -> MCPTool:
        try:
            return MCPTool.from_dict({
                "name": row["remote_name"],
                "title": row["title"],
                "description": row["description"],
                "inputSchema": json.loads(row["input_schema"]),
                "outputSchema": json.loads(row["output_schema"]) if row["output_schema"] else None,
                "annotations": json.loads(row["annotations"]),
                "execution": {"taskSupport": "forbidden"},
            })
        except (ValueError, TypeError, SchemaError, json.JSONDecodeError) as exc:
            raise MCPServiceError("Saved MCP tool metadata is invalid; reconnect before enabling it.", kind="invalid_discovery") from exc

    def _adapter(self, server: sqlite3.Row, row: sqlite3.Row) -> MCPToolAdapter:
        tool = self._tool_from_row(row)
        digest = definition_digest(tool)
        stored_digest = row["definition_digest"]
        if not hmac.compare_digest(digest, stored_digest):
            if not hmac.compare_digest(legacy_definition_digest(tool), stored_digest):
                raise MCPServiceError("Saved MCP tool identity or schema changed; reconnect before enabling it.", kind="invalid_discovery")
            public_name = row["public_name"]
            try:
                # Migrate only saved local metadata, then revoke this tool.
                # No remote annotation or prior approval is grandfathered.
                with self.db.transaction() as conn:
                    changed = conn.execute(
                        "UPDATE mcp_tools SET definition_digest = ?, enabled = 0, revision = revision + 1 "
                        "WHERE server_id = ? AND remote_name = ? AND revision = ? AND definition_digest = ?",
                        (digest, server["id"], tool.name, row["revision"], stored_digest),
                    )
                    latest = conn.execute(
                        "SELECT * FROM mcp_tools WHERE server_id = ? AND remote_name = ?",
                        (server["id"], tool.name),
                    ).fetchone()
                    if latest is None or latest["definition_digest"] != digest:
                        raise MCPServiceError("Saved MCP discovery changed during migration; reconnect.", status_code=409, kind="conflict")
                    if changed.rowcount == 1:
                        self._record(
                            server, "definition_migrated", tool_name=public_name,
                            remote_name=tool.name, outcome="reapproval_required", conn=conn,
                        )
            except MCPServiceError:
                raise
            except Exception as exc:
                raise MCPServiceError(
                    "Saved MCP definition migration could not be completed and audited; reconnect before use.",
                    kind="audit_unavailable",
                ) from exc
            self.tools.remove_external_binding(public_name, server["id"])
            self._scrub_approval_policy([public_name])
            raise MCPServiceError(
                "The legacy MCP definition digest was upgraded and this tool was revoked. Review the updated definition and allow it again.",
                status_code=409,
                kind="definition_migration_required",
            )
        expected_public = public_tool_name(server["id"], server["name"], tool.name)
        if row["public_name"] != expected_public:
            raise MCPServiceError("Saved MCP tool identity or schema changed; reconnect before enabling it.", kind="invalid_discovery")
        policy = policy_digest(
            server_id=server["id"],
            server_revision=server["revision"],
            tool_revision=row["revision"],
            remote_name=tool.name,
            public_name=row["public_name"],
            transport=server["transport"],
            destination=server["destination"],
            tool_definition_digest=digest,
        )
        return MCPToolAdapter(
            client_id="",
            server_id=server["id"],
            server_name=server["name"],
            server_revision=server["revision"],
            tool_revision=row["revision"],
            transport_name=server["transport"],
            destination=server["destination"],
            public_name=row["public_name"],
            remote_tool=tool,
            definition_hash=digest,
            policy_hash=policy,
            remote_call=partial(self._execute_remote, server["id"]),
        )

    def _register(self, server: sqlite3.Row, row: sqlite3.Row) -> str:
        adapter = self._adapter(server, row)
        self.tools.remove_external_binding(row["public_name"], server["id"])
        self.tools.register_external(adapter.definition())
        return row["public_name"]

    def restore(self) -> None:
        """Restore saved allowances without DNS, process launch, or discovery."""
        self._ensure_accepting()
        self.tools.remove_all_external()
        self.db.execute("UPDATE mcp_servers SET connection_state = 'disconnected'")
        for server in self.db.query("SELECT * FROM mcp_servers WHERE enabled = 1 ORDER BY created_at"):
            try:
                self._config(server)
                rows = self.db.query("SELECT * FROM mcp_tools WHERE server_id = ? AND enabled = 1", (server["id"],))
                for row in rows:
                    if row["discovered_revision"] != server["revision"]:
                        raise MCPServiceError("Saved MCP discovery revision is stale.", kind="invalid_discovery")
                    try:
                        self._register(server, row)
                    except MCPServiceError as exc:
                        if exc.kind != "definition_migration_required":
                            raise
                        # Only the legacy tool was revoked; other current
                        # definitions on this server can still be restored.
            except Exception as exc:
                removed = self.tools.remove_external(server["id"])
                removed.extend(
                    row["public_name"] for row in self.db.query(
                        "SELECT public_name FROM mcp_tools WHERE server_id = ? AND enabled = 1",
                        (server["id"],),
                    )
                )
                with self.db.transaction() as conn:
                    conn.execute("UPDATE mcp_servers SET enabled = 0, connection_state = 'disconnected', last_error_kind = ? WHERE id = ?", (_error_kind(exc), server["id"]))
                    conn.execute("UPDATE mcp_tools SET enabled = 0 WHERE server_id = ?", (server["id"],))
                    self._record(server, "restore_failed", outcome=_error_kind(exc), conn=conn)
                self._scrub_approval_policy(removed)

    async def close(self) -> None:
        """Stop all I/O and live authority without disabling saved allowances."""
        async with self._reset_lock:
            self._transitioning = True
            self._generation += 1
            try:
                self.tools.remove_all_external()
                await self._stop_operations()
                self.db.execute("UPDATE mcp_servers SET connection_state = 'disconnected'")
            finally:
                self._transitioning = False

    def list_servers(self) -> list[dict[str, Any]]:
        result = []
        for server in self.db.query("SELECT * FROM mcp_servers ORDER BY created_at"):
            rows = self.db.query("SELECT * FROM mcp_tools WHERE server_id = ? ORDER BY remote_name", (server["id"],))
            result.append({
                "id": server["id"],
                "name": server["name"],
                "transport": server["transport"],
                "destination": server["destination"],
                "allow_private_network": bool(server["allow_private_network"]),
                "enabled": bool(server["enabled"]),
                "revision": server["revision"],
                "connection_state": server["connection_state"],
                "last_error_kind": server["last_error_kind"],
                "has_saved_token": bool(server["credential_hint"]),
                "credential_hint": server["credential_hint"],
                "created_at": server["created_at"],
                "updated_at": server["updated_at"],
                "last_connected_at": server["last_connected_at"],
                "tools": [self._public_tool(row) for row in rows],
            })
        return result

    @staticmethod
    def _public_tool(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "remote_name": row["remote_name"],
            "public_name": row["public_name"],
            "title": row["title"],
            "description": row["description"],
            "input_schema": json.loads(row["input_schema"]),
            "output_schema": json.loads(row["output_schema"]) if row["output_schema"] else None,
            "annotations": json.loads(row["annotations"]),
            "annotations_untrusted": True,
            "definition_digest": row["definition_digest"],
            "enabled": bool(row["enabled"]),
            "revision": row["revision"],
            "discovered_revision": row["discovered_revision"],
            "last_seen_at": row["last_seen_at"],
        }

    def list_audit(self, server_id: str | None = None, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        if not 1 <= limit <= 100 or not 0 <= offset <= 10_000:
            raise MCPServiceError("MCP audit pagination is invalid.")
        where = "WHERE server_id = ?" if server_id else ""
        params = (server_id,) if server_id else ()
        rows = self.db.query(
            f"SELECT * FROM mcp_audit {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )
        total = self.db.query_one(f"SELECT COUNT(*) AS count FROM mcp_audit {where}", params)["count"]
        return {
            "events": [dict(row) for row in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
            "note": "Metadata only: no arguments, results, tokens, full URLs, command lines, or raw remote errors are retained.",
        }

    def create_server(
        self,
        *,
        name: str,
        transport: str,
        url: str | None = None,
        command: str | None = None,
        args: list[str] | None = None,
        token: str | None = None,
        allow_private_network: bool = False,
        confirmation: str = "",
    ) -> dict[str, Any]:
        self._ensure_accepting()
        name = self._name(name)
        self._check_name(name)
        if transport == "stdio" and confirmation != CONFIRMATIONS["create_stdio"]:
            raise MCPServiceError("Type ALLOW MCP PROCESS exactly to save a stdio server. No process was started.", kind="confirmation_required")
        config, destination, hint = self._validated_config(
            transport=transport, url=url, command=command, args=args,
            token=token, allow_private=allow_private_network,
        )
        server_id = uuid.uuid4().hex
        now = utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO mcp_servers(id, name, transport, destination, encrypted_config, credential_hint, "
                "allow_private_network, enabled, revision, connection_state, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 1, 'disconnected', ?, ?)",
                (server_id, name, transport, destination, self.vault.encrypt(_json(config)), hint,
                 int(allow_private_network), now, now),
            )
            row = conn.execute("SELECT * FROM mcp_servers WHERE id = ?", (server_id,)).fetchone()
            self._record(row, "config_created", outcome="disabled", conn=conn)
        return next(item for item in self.list_servers() if item["id"] == server_id)

    @_tracked_operation
    async def update_server(self, server_id: str, expected_revision: int, changes: dict[str, Any]) -> dict[str, Any]:
        allowed = {
            "confirmation", "name", "transport", "url", "command", "args", "token",
            "allow_private_network", "clear_token",
        }
        if set(changes) - allowed:
            raise MCPServiceError("MCP update contains unknown fields.")
        if changes.get("clear_token") and "token" in changes:
            raise MCPServiceError("Choose either a replacement token or clear_token, not both.")
        async with self._lock(server_id):
            server = self._row(server_id)
            if server["revision"] != expected_revision:
                raise MCPServiceError("MCP server revision is stale; review the latest configuration.", status_code=409, kind="conflict")
            if changes.get("confirmation") != CONFIRMATIONS["update"]:
                raise MCPServiceError("Type UPDATE MCP exactly to replace this configuration. The old approval was revoked.", kind="confirmation_required")
            old = self._config(server)
            transport = changes.get("transport", server["transport"])
            name = self._name(changes.get("name", server["name"]))
            self._check_name(name, server_id)
            allow_private = changes.get("allow_private_network", bool(server["allow_private_network"]))
            token = old.get("token") if transport == "streamable_http" else None
            if changes.get("clear_token"):
                token = ""
            elif "token" in changes:
                token = changes["token"]
            config, destination, hint = self._validated_config(
                transport=transport,
                url=changes.get("url", old.get("url") if transport == server["transport"] else None),
                command=changes.get("command", old.get("command") if transport == server["transport"] else None),
                args=changes.get("args", old.get("args") if transport == server["transport"] else []),
                token=token,
                allow_private=allow_private,
            )
            removed = self.tools.remove_external(server_id)
            with self.db.transaction() as conn:
                conn.execute("UPDATE mcp_tools SET enabled = 0 WHERE server_id = ?", (server_id,))
                conn.execute("DELETE FROM mcp_tools WHERE server_id = ?", (server_id,))
                conn.execute(
                    "UPDATE mcp_servers SET name = ?, transport = ?, destination = ?, encrypted_config = ?, "
                    "credential_hint = ?, allow_private_network = ?, enabled = 0, revision = revision + 1, "
                    "connection_state = 'disconnected', last_error_kind = '', updated_at = ? WHERE id = ?",
                    (name, transport, destination, self.vault.encrypt(_json(config)), hint,
                     int(allow_private), utc_now(), server_id),
                )
                updated = conn.execute("SELECT * FROM mcp_servers WHERE id = ?", (server_id,)).fetchone()
                self._record(updated, "config_updated", outcome="disabled", conn=conn)
            self._scrub_approval_policy(removed)
            await self._close_client(server_id)
            return next(item for item in self.list_servers() if item["id"] == server_id)

    @_tracked_operation
    async def set_enabled(self, server_id: str, enabled: bool, expected_revision: int, confirmation: str) -> dict[str, Any]:
        if not isinstance(enabled, bool):
            raise MCPServiceError("MCP enabled state must be boolean.")
        expected = CONFIRMATIONS["enable"] if enabled else CONFIRMATIONS["disable"]
        if confirmation != expected:
            raise MCPServiceError(f"Type {expected} exactly. No MCP policy was changed.", kind="confirmation_required")
        async with self._lock(server_id):
            server = self._row(server_id)
            if server["revision"] != expected_revision:
                raise MCPServiceError("MCP server revision is stale; review the latest state.", status_code=409, kind="conflict")
            if enabled and server["enabled"]:
                raise MCPServiceError(
                    "MCP server is already enabled; connect to rediscover or disable it first.",
                    status_code=409,
                    kind="conflict",
                )
            if enabled:
                self._config(server)
            removed = self.tools.remove_external(server_id) if not enabled else []
            with self.db.transaction() as conn:
                if not enabled:
                    conn.execute("UPDATE mcp_tools SET enabled = 0, revision = revision + 1 WHERE server_id = ?", (server_id,))
                conn.execute(
                    "UPDATE mcp_servers SET enabled = ?, revision = revision + 1, "
                    "connection_state = 'disconnected', last_error_kind = '', updated_at = ? WHERE id = ?",
                    (int(enabled), utc_now(), server_id),
                )
                updated = conn.execute("SELECT * FROM mcp_servers WHERE id = ?", (server_id,)).fetchone()
                self._record(updated, "server_enabled" if enabled else "server_disabled", outcome="enabled" if enabled else "disabled", conn=conn)
            self._scrub_approval_policy(removed)
            await self._close_client(server_id)
            if enabled:
                # Enabling a server never re-enables its previously revoked tools.
                self.db.execute("UPDATE mcp_tools SET enabled = 0 WHERE server_id = ?", (server_id,))
            return next(item for item in self.list_servers() if item["id"] == server_id)

    async def _close_client(self, server_id: str) -> None:
        entry = self._clients.pop(server_id, None)
        if entry:
            try:
                await entry[1].close()
            except Exception:
                pass
        if self.db.query_one("SELECT id FROM mcp_servers WHERE id = ?", (server_id,)):
            self.db.execute("UPDATE mcp_servers SET connection_state = 'disconnected' WHERE id = ?", (server_id,))

    async def _drop_client(self, server_id: str, revision: int) -> None:
        """Close only the failed generation, never a newer replacement client."""
        client = None
        database_error = None
        async with self._lock(server_id):
            entry = self._clients.get(server_id)
            if entry and entry[0] == revision:
                removed = self._clients.pop(server_id, None)
                client = removed[1] if removed else None
            try:
                self.db.execute(
                    "UPDATE mcp_servers SET connection_state = 'disconnected' WHERE id = ? AND revision = ?",
                    (server_id, revision),
                )
            except Exception as exc:
                database_error = exc
        if client is not None:
            try:
                await client.close()
            except Exception:
                pass
        if database_error is not None:
            raise database_error

    async def _runtime_revocation(
        self, server: sqlite3.Row, kind: str, event: str, context: ToolContext | None = None,
    ) -> None:
        """Disable changed/unavailable authority and invalidate every old plan."""
        server_id = server["id"]
        removed = self.tools.remove_external(server_id)
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE mcp_tools SET enabled = 0, revision = revision + 1 WHERE server_id = ?",
                (server_id,),
            )
            conn.execute(
                "UPDATE mcp_servers SET enabled = 0, revision = revision + 1, "
                "connection_state = 'disconnected', last_error_kind = ?, updated_at = ? WHERE id = ?",
                (kind, utc_now(), server_id),
            )
            revoked = conn.execute("SELECT * FROM mcp_servers WHERE id = ?", (server_id,)).fetchone()
            self._record(revoked, event, context=context, outcome=kind, conn=conn)
        self._scrub_approval_policy(removed)
        await self._close_client(server_id)

    @_tracked_operation
    async def connect(self, server_id: str, expected_revision: int, confirmation: str) -> dict[str, Any]:
        if confirmation != CONFIRMATIONS["connect"]:
            raise MCPServiceError("Type CONNECT MCP exactly. No connection or process was started.", kind="confirmation_required")
        async with self._lock(server_id):
            server = self._row(server_id)
            if server["revision"] != expected_revision:
                raise MCPServiceError("MCP server revision is stale; review before connecting.", status_code=409, kind="conflict")
            if not server["enabled"]:
                raise MCPServiceError("Enable the MCP server before explicit discovery; no connection was made.", status_code=409, kind="disabled")
            removed = self.tools.remove_external(server_id)
            revision = server["revision"] + 1
            with self.db.transaction() as conn:
                conn.execute("UPDATE mcp_tools SET enabled = 0, revision = revision + 1 WHERE server_id = ?", (server_id,))
                conn.execute(
                    "UPDATE mcp_servers SET revision = ?, connection_state = 'connecting', last_error_kind = '', updated_at = ? WHERE id = ?",
                    (revision, utc_now(), server_id),
                )
                connecting = conn.execute("SELECT * FROM mcp_servers WHERE id = ?", (server_id,)).fetchone()
                self._record(connecting, "connect_started", outcome="pending", conn=conn)
            self._scrub_approval_policy(removed)
            await self._close_client(server_id)
            self.db.execute("UPDATE mcp_servers SET connection_state = 'connecting' WHERE id = ? AND revision = ?", (server_id, revision))
            client: MCPClient | None = None
            try:
                config = self._config(server)
                client = self._client_factory(config, bool(server["allow_private_network"]))
                await client.initialize()
                discovered = await discover_mcp_tools(client)
                latest = self._row(server_id)
                if latest["revision"] != revision or not latest["enabled"]:
                    raise MCPServiceError(
                        "MCP policy changed during discovery. The stale client was closed and nothing was enabled.",
                        status_code=409,
                        kind="conflict",
                    )
                now = utc_now()
                with self.db.transaction() as conn:
                    conn.execute("DELETE FROM mcp_tools WHERE server_id = ?", (server_id,))
                    for tool in discovered:
                        digest = definition_digest(tool)
                        public_name = public_tool_name(server_id, server["name"], tool.name)
                        conn.execute(
                            "INSERT INTO mcp_tools(server_id, remote_name, public_name, title, description, "
                            "input_schema, output_schema, annotations, definition_digest, enabled, revision, "
                            "discovered_revision, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 1, ?, ?)",
                            (server_id, tool.name, public_name, tool.title, tool.description,
                             _json(tool.input_schema), _json(tool.output_schema) if tool.output_schema else None,
                             _json(tool.annotations), digest, revision, now),
                        )
                    conn.execute(
                        "UPDATE mcp_servers SET connection_state = 'connected', last_error_kind = '', "
                        "last_connected_at = ?, updated_at = ? WHERE id = ? AND revision = ?",
                        (now, now, server_id, revision),
                    )
                    connected = conn.execute("SELECT * FROM mcp_servers WHERE id = ?", (server_id,)).fetchone()
                    self._record(connected, "connected", outcome="discovery_complete", conn=conn)
                self._clients[server_id] = (revision, client)
                return next(item for item in self.list_servers() if item["id"] == server_id)
            except asyncio.CancelledError:
                if client is not None:
                    try:
                        await client.close()
                    except Exception:
                        pass
                self.db.execute(
                    "UPDATE mcp_servers SET connection_state = 'disconnected', last_error_kind = 'cancelled' "
                    "WHERE id = ? AND revision = ?",
                    (server_id, revision),
                )
                raise
            except Exception as exc:
                if client is not None:
                    try:
                        await client.close()
                    except Exception:
                        pass
                kind = _error_kind(exc)
                if kind in {"credential_unavailable", "runtime_unavailable", "runtime_changed", "invalid_config"}:
                    failed = self.db.query_one("SELECT * FROM mcp_servers WHERE id = ?", (server_id,))
                    if failed and failed["revision"] == revision:
                        await self._runtime_revocation(failed, kind, "connect_failed")
                else:
                    with self.db.transaction() as conn:
                        conn.execute(
                            "UPDATE mcp_servers SET connection_state = 'disconnected', last_error_kind = ? "
                            "WHERE id = ? AND revision = ?",
                            (kind, server_id, revision),
                        )
                        failed = conn.execute("SELECT * FROM mcp_servers WHERE id = ?", (server_id,)).fetchone()
                        if failed:
                            self._record(failed, "connect_failed", outcome=kind, conn=conn)
                if isinstance(exc, MCPServiceError):
                    raise
                raise MCPServiceError(
                    f"MCP connect/discovery failed ({kind}). No tools were enabled and the request was not retried.",
                    status_code=502,
                    kind=kind,
                ) from exc

    @_tracked_operation
    async def set_tool_enabled(
        self,
        server_id: str,
        remote_name: str,
        enabled: bool,
        expected_revision: int,
        expected_tool_revision: int,
        confirmation: str,
    ) -> dict[str, Any]:
        expected = CONFIRMATIONS["allow_tool"] if enabled else CONFIRMATIONS["disable_tool"]
        if confirmation != expected:
            raise MCPServiceError(f"Type {expected} exactly. No tool policy was changed.", kind="confirmation_required")
        async with self._lock(server_id):
            server = self._row(server_id)
            row = self._tool_row(server_id, remote_name)
            if server["revision"] != expected_revision or row["revision"] != expected_tool_revision:
                raise MCPServiceError("MCP tool revision is stale; review the latest discovered definition.", status_code=409, kind="conflict")
            if row["discovered_revision"] != server["revision"]:
                raise MCPServiceError("MCP discovery is stale; reconnect before changing this tool.", status_code=409, kind="conflict")
            if enabled and not server["enabled"]:
                raise MCPServiceError("Enable the server before allowing a tool.", status_code=409, kind="disabled")
            revision = row["revision"] + 1
            with self.db.transaction() as conn:
                conn.execute(
                    "UPDATE mcp_tools SET enabled = ?, revision = ? WHERE server_id = ? AND remote_name = ?",
                    (int(enabled), revision, server_id, remote_name),
                )
                updated = conn.execute("SELECT * FROM mcp_tools WHERE server_id = ? AND remote_name = ?", (server_id, remote_name)).fetchone()
                self._record(server, "tool_allowed" if enabled else "tool_revoked", tool_name=row["public_name"], remote_name=remote_name, outcome="enabled" if enabled else "disabled", conn=conn)
            public_name = row["public_name"]
            if enabled:
                self._register(server, updated)
            else:
                self.tools.remove_external_binding(public_name, server_id)
                self._scrub_approval_policy([public_name])
            return next(item for item in self.list_servers() if item["id"] == server_id)

    def _validate_execution(self, server_id: str, remote_name: str, context: ToolContext) -> tuple[sqlite3.Row, sqlite3.Row, str, str]:
        server = self._row(server_id)
        row = self._tool_row(server_id, remote_name)
        if not server["enabled"] or not row["enabled"] or row["discovered_revision"] != server["revision"]:
            raise PermissionError("MCP server or tool is disabled/stale. No connection or tool call was made.")
        adapter = self._adapter(server, row)
        self.tools.validate_policy(row["public_name"], context.policy_digest)
        if not hmac.compare_digest(adapter.policy_hash, context.policy_digest or ""):
            raise PermissionError("MCP tool policy changed. No connection or tool call was made; review a fresh plan.")
        return server, row, adapter.policy_hash, adapter.definition_hash

    async def _get_client(self, server: sqlite3.Row) -> MCPClient:
        server_id = server["id"]
        async with self._lock(server_id):
            current = self._row(server_id)
            if current["revision"] != server["revision"] or not current["enabled"]:
                raise PermissionError("MCP server policy changed before connection. No call was made.")
            entry = self._clients.get(server_id)
            if entry and entry[0] == current["revision"]:
                return entry[1]
            try:
                config = self._config(current)
            except MCPServiceError as exc:
                if exc.kind in {"credential_unavailable", "runtime_unavailable", "runtime_changed", "invalid_config"}:
                    await self._runtime_revocation(current, exc.kind, "runtime_revoked")
                raise
            client = self._client_factory(config, bool(current["allow_private_network"]))
            try:
                await client.initialize()
            except Exception as exc:
                try:
                    await client.close()
                except Exception:
                    pass
                kind = _error_kind(exc)
                self.db.execute("UPDATE mcp_servers SET last_error_kind = ? WHERE id = ? AND revision = ?", (kind, server_id, current["revision"]))
                raise MCPServiceError(f"MCP initialization failed ({kind}); no tool call was sent and no retry occurred.", status_code=502, kind=kind) from exc
            latest = self._row(server_id)
            if latest["revision"] != current["revision"] or not latest["enabled"]:
                await client.close()
                raise PermissionError("MCP policy changed during initialization. The stale client was closed; no tool call was sent.")
            self._clients[server_id] = (current["revision"], client)
            self.db.execute("UPDATE mcp_servers SET connection_state = 'connected', last_connected_at = ?, last_error_kind = '' WHERE id = ? AND revision = ?", (utc_now(), server_id, current["revision"]))
            return client

    @_tracked_operation
    async def _execute_remote(self, server_id: str, remote_name: str, arguments: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        server, row, expected_policy, expected_definition = self._validate_execution(server_id, remote_name, context)
        try:
            self._record(server, "tool_started", tool_name=row["public_name"], remote_name=remote_name, context=context, outcome="pending")
        except Exception as exc:
            raise MCPServiceError(
                "MCP auditing is unavailable; no connection or tool call was made.",
                status_code=500,
                kind="audit_unavailable",
            ) from exc
        call_sent = False
        try:
            client = await self._get_client(server)
            # Discovery is repeated after approval and before every call so a
            # changed remote schema/name can never inherit the old approval.
            discovered = await discover_mcp_tools(client)
            current_tool = next((tool for tool in discovered if tool.name == remote_name), None)
            if current_tool is None or not hmac.compare_digest(definition_digest(current_tool), expected_definition):
                await self._runtime_revocation(
                    server, "definition_changed", "definition_changed", context=context,
                )
                raise PermissionError("Remote MCP tool changed or disappeared after approval. No tools/call was sent; review a fresh discovery.")
            server, row, expected_policy, _ = self._validate_execution(server_id, remote_name, context)
            if not hmac.compare_digest(expected_policy, context.policy_digest or ""):
                raise PermissionError("MCP approval is stale; no tools/call was sent.")
            # This synchronous audit write is the final gate before the await
            # that can put arguments on the wire. Failure means no call is sent.
            try:
                self._record(server, "tool_call_sent", tool_name=row["public_name"], remote_name=remote_name, context=context, outcome="sent")
            except Exception as exc:
                raise MCPServiceError(
                    "MCP auditing is unavailable; the tool call was not sent.",
                    status_code=500,
                    kind="audit_unavailable",
                ) from exc
            call_sent = True
            result = await client.call_tool(remote_name, arguments)
            if current_tool.output_schema is not None and not result.get("isError"):
                structured = result.get("structuredContent")
                try:
                    if not isinstance(structured, dict):
                        raise SchemaError("structuredContent is required")
                    validate_arguments(current_tool.output_schema, structured)
                except SchemaError as exc:
                    raise MCPError(
                        INTERNAL_ERROR,
                        "MCP structured result did not match the approved outputSchema.",
                    ) from exc
        except asyncio.CancelledError:
            try:
                await self._drop_client(server_id, server["revision"])
                self._record(
                    server,
                    "tool_outcome_unknown" if call_sent else "tool_cancelled",
                    tool_name=row["public_name"],
                    remote_name=remote_name,
                    context=context,
                    outcome="cancelled" if call_sent else "before_call",
                )
            except BaseException:
                # Preserve task cancellation even if cleanup/journaling is
                # unavailable; never convert it into a retry.
                pass
            raise
        except PermissionError:
            raise
        except Exception as exc:
            kind = _error_kind(exc)
            try:
                await self._drop_client(server_id, server["revision"])
                self.db.execute(
                    "UPDATE mcp_servers SET last_error_kind = ? WHERE id = ? AND revision = ?",
                    (kind, server_id, server["revision"]),
                )
                self._record(
                    server,
                    "tool_outcome_unknown" if call_sent else "tool_failed",
                    tool_name=row["public_name"],
                    remote_name=remote_name,
                    context=context,
                    outcome=kind,
                )
            except Exception as audit_exc:
                raise MCPServiceError(
                    "The MCP call outcome could not be audited. Treat the effect as unknown and do not retry.",
                    status_code=500,
                    kind="audit_unavailable",
                ) from audit_exc
            if isinstance(exc, MCPServiceError):
                raise
            raise MCPServiceError(f"MCP discovery/call failed ({kind}). No automatic retry was attempted; inspect the server before trying again.", status_code=502, kind=kind) from exc
        outcome = "remote_error" if result.get("isError") else "completed"
        try:
            self._record(server, "tool_completed", tool_name=row["public_name"], remote_name=remote_name, context=context, outcome=outcome)
        except Exception as exc:
            raise MCPServiceError(
                "The MCP call returned, but its outcome could not be audited. Treat the effect as unknown and do not retry.",
                status_code=500,
                kind="audit_unavailable",
            ) from exc
        return result

    @_tracked_operation
    async def delete_server(self, server_id: str, expected_revision: int, confirmation: str) -> None:
        if confirmation != CONFIRMATIONS["delete"]:
            raise MCPServiceError("Type DELETE MCP exactly. No configuration was deleted.", kind="confirmation_required")
        async with self._lock(server_id):
            server = self._row(server_id)
            if server["revision"] != expected_revision:
                raise MCPServiceError("MCP server revision is stale; review before deletion.", status_code=409, kind="conflict")
            removed = self.tools.remove_external(server_id)
            with self.db.transaction() as conn:
                conn.execute("DELETE FROM mcp_servers WHERE id = ?", (server_id,))
                self._record(server, "config_deleted", outcome="deleted", conn=conn)
            self._scrub_approval_policy(removed)
            await self._close_client(server_id)

    async def reset(self) -> None:
        """Quiesce I/O and fail closed before DataLifecycle deletes MCP rows."""
        async with self._reset_lock:
            self._transitioning = True
            self._generation += 1
            try:
                removed = self.tools.remove_all_external()
                await self._stop_operations()
                # If the subsequent wipe fails, startup must not silently
                # resurrect authority that was revoked by this reset attempt.
                with self.db.transaction() as conn:
                    conn.execute("UPDATE mcp_tools SET enabled = 0, revision = revision + 1")
                    conn.execute(
                        "UPDATE mcp_servers SET enabled = 0, connection_state = 'disconnected', "
                        "revision = revision + 1, updated_at = ?",
                        (utc_now(),),
                    )
                self._scrub_approval_policy(removed)
            finally:
                self._transitioning = False


__all__ = ["CONFIRMATIONS", "MCPService", "MCPServiceError"]
