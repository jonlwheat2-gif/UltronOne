"""Bounded MCP in-process, stdio, and Streamable HTTP transports."""
from __future__ import annotations

import asyncio
import hmac
import json
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import urlparse

import httpx

from ..network import NetworkPolicyError, PinnedHTTPTransport, OutboundTarget, validate_outbound_url
from .protocol import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    MAX_MESSAGE_BYTES,
    SUPPORTED_PROTOCOL_VERSIONS,
    MCPError,
    MCPRequest,
    MCPResponse,
)

DEFAULT_TIMEOUT_SECONDS = 20.0
MAX_STDIO_LINE_BYTES = MAX_MESSAGE_BYTES
MAX_HTTP_RESPONSE_BYTES = 1_000_000
MAX_NONMATCHING_STDIO_LINES = 100
MAX_SSE_EVENTS = 1000


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Non-finite JSON number: {value}")


class _SSEParser:
    """Incremental, bounded SSE message framing for one JSON-RPC request."""

    def __init__(self, request_id: str | int, maximum_bytes: int) -> None:
        self.request_id = request_id
        self.maximum_bytes = maximum_bytes
        self.buffer = bytearray()
        self.data_lines: list[str] = []
        self.size = 0
        self.events = 0
        self.malformed = False
        self.skip_lf = False

    def error(self) -> MCPError:
        detail = "did not contain a correlated JSON-RPC response"
        if self.malformed:
            detail = "contained malformed JSON-RPC data"
        return MCPError(INTERNAL_ERROR, f"MCP SSE response {detail}.")

    def _dispatch(self) -> MCPResponse | None:
        if not self.data_lines:
            return None
        payload = "\n".join(self.data_lines)
        self.data_lines = []
        self.events += 1
        if self.events > MAX_SSE_EVENTS:
            raise MCPError(INTERNAL_ERROR, "MCP SSE response contained too many events.")
        try:
            candidate = MCPResponse.from_dict(payload)
        except (MCPError, RecursionError):
            # An event without a usable id cannot be correlated safely. Keep
            # parsing bounded input so a later valid event can still match.
            self.malformed = True
            return None
        return candidate if candidate.id == self.request_id else None

    def _line(self, raw: bytes) -> MCPResponse | None:
        try:
            line = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MCPError(INTERNAL_ERROR, "MCP SSE response is not UTF-8.") from exc
        if not line:
            return self._dispatch()
        if line.startswith(":"):
            return None
        field, separator, value = line.partition(":")
        if not separator:
            value = ""
        if field == "data":
            self.data_lines.append(value[1:] if value.startswith(" ") else value)
        return None

    def feed(self, chunk: bytes) -> MCPResponse | None:
        self.size += len(chunk)
        if self.size > self.maximum_bytes:
            raise MCPError(INTERNAL_ERROR, "MCP HTTP response is too large.")
        self.buffer.extend(chunk)
        while self.buffer:
            if self.skip_lf:
                if self.buffer[0] == 0x0A:
                    del self.buffer[0]
                self.skip_lf = False
                if not self.buffer:
                    break
            cr = self.buffer.find(b"\r")
            lf = self.buffer.find(b"\n")
            positions = [position for position in (cr, lf) if position >= 0]
            if not positions:
                break
            end = min(positions)
            delimiter = self.buffer[end]
            raw = bytes(self.buffer[:end])
            del self.buffer[:end + 1]
            if delimiter == 0x0D:
                self.skip_lf = True
            matched = self._line(raw)
            if matched is not None:
                return matched
        return None

    def finish(self) -> MCPResponse | None:
        if self.buffer:
            raw = bytes(self.buffer)
            self.buffer.clear()
            self.skip_lf = False
            matched = self._line(raw)
            if matched is not None:
                return matched
        # SSE also dispatches a final data event at EOF without a blank line.
        return self._dispatch()


class MCPTransport(ABC):
    @abstractmethod
    async def open(self) -> None:
        """Acquire resources; no method may implicitly retry a tool call."""

    @abstractmethod
    async def send(self, request: MCPRequest) -> MCPResponse:
        """Send one request and return its correlated response."""

    @abstractmethod
    async def send_notification(self, request: MCPRequest) -> None:
        """Send one notification without waiting for a response body."""

    def set_protocol_version(self, version: str) -> None:
        if version not in SUPPORTED_PROTOCOL_VERSIONS:
            raise MCPError(INVALID_PARAMS, "Negotiated MCP protocol version is unsupported.")

    @abstractmethod
    async def close(self) -> None:
        """Release resources idempotently."""


class InProcessTransport(MCPTransport):
    def __init__(self, server: Any) -> None:
        self.server = server

    async def open(self) -> None:
        return None

    async def send(self, request: MCPRequest) -> MCPResponse:
        response = await self.server.handle(request)
        if response is None:
            raise MCPError(INTERNAL_ERROR, "In-process request unexpectedly returned no response.")
        return response

    async def send_notification(self, request: MCPRequest) -> None:
        await self.server.handle(request)

    async def close(self) -> None:
        return None


class StdioTransport(MCPTransport):
    """JSON-RPC lines over a directly executed child process (never a shell)."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        response_timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        if not command or any(not isinstance(part, str) or not part or "\x00" in part for part in command):
            raise MCPError(INVALID_PARAMS, "MCP stdio command must contain non-empty argument strings.")
        executable = Path(command[0])
        if not executable.is_absolute():
            raise MCPError(INVALID_PARAMS, "MCP stdio executable must be an absolute path.")
        if not 0.1 <= float(response_timeout) <= 60:
            raise MCPError(INVALID_PARAMS, "MCP stdio timeout must be between 0.1 and 60 seconds.")
        self.command = list(command)
        self.cwd = cwd
        self.env = dict(env or {})
        self.response_timeout = float(response_timeout)
        self._process: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._request_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._closed = False
        self.stderr_bytes_observed = 0

    async def open(self) -> None:
        if self._closed:
            raise MCPError(INTERNAL_ERROR, "MCP stdio transport is closed.")
        if self._process is not None:
            return
        try:
            self._process = await asyncio.create_subprocess_exec(
                *self.command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(self.cwd) if self.cwd else None,
                env=self.env,
                shell=False,
                limit=MAX_STDIO_LINE_BYTES + 1024,
            )
        except (OSError, ValueError) as exc:
            raise MCPError(INTERNAL_ERROR, "MCP stdio process could not be started.") from exc
        self._stderr_task = asyncio.create_task(self._drain_stderr(), name="ultron-mcp-stderr")

    async def _drain_stderr(self) -> None:
        process = self._process
        if process is None or process.stderr is None:
            return
        try:
            while True:
                chunk = await process.stderr.read(4096)
                if not chunk:
                    return
                # Count for diagnostics but never retain or return child output;
                # it can contain credentials, paths, or hostile terminal text.
                self.stderr_bytes_observed += len(chunk)
        except (asyncio.CancelledError, OSError):
            return

    async def _write(self, request: MCPRequest, deadline: float) -> None:
        process = self._process
        if process is None or process.stdin is None or process.returncode is not None:
            raise MCPError(INTERNAL_ERROR, "MCP stdio process is not running.")
        try:
            process.stdin.write(request.to_json().encode("utf-8") + b"\n")
            await asyncio.wait_for(process.stdin.drain(), max(0.001, deadline - time.monotonic()))
        except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
            raise MCPError(INTERNAL_ERROR, "MCP stdio request could not be written.") from exc

    async def send(self, request: MCPRequest) -> MCPResponse:
        if request.notification:
            raise MCPError(INVALID_REQUEST, "Use send_notification for a JSON-RPC notification.")
        async with self._request_lock:
            await self.open()
            deadline = time.monotonic() + self.response_timeout
            try:
                await self._write(request, deadline)
            except MCPError:
                await self.close()
                raise
            process = self._process
            if process is None or process.stdout is None:
                raise MCPError(INTERNAL_ERROR, "MCP stdio output is unavailable.")
            for _ in range(MAX_NONMATCHING_STDIO_LINES + 1):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    await self.close()
                    raise MCPError(INTERNAL_ERROR, "MCP stdio response timed out; the call was not retried.")
                try:
                    line = await asyncio.wait_for(process.stdout.readline(), remaining)
                except TimeoutError as exc:
                    await self.close()
                    raise MCPError(INTERNAL_ERROR, "MCP stdio response timed out; the call was not retried.") from exc
                except (ValueError, asyncio.LimitOverrunError) as exc:
                    await self.close()
                    raise MCPError(INTERNAL_ERROR, "MCP stdio response exceeded its line limit.") from exc
                if not line:
                    await self.close()
                    raise MCPError(INTERNAL_ERROR, "MCP stdio process closed before a correlated response.")
                if len(line) > MAX_STDIO_LINE_BYTES:
                    await self.close()
                    raise MCPError(INTERNAL_ERROR, "MCP stdio response is too large.")
                try:
                    parsed = json.loads(line, parse_constant=_reject_json_constant)
                except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                    continue
                if not isinstance(parsed, dict) or parsed.get("id") != request.id or "method" in parsed or ("result" in parsed) == ("error" in parsed):
                    continue
                try:
                    response = MCPResponse.from_dict(parsed)
                except (MCPError, RecursionError) as exc:
                    await self.close()
                    raise MCPError(INTERNAL_ERROR, "MCP stdio returned an invalid correlated response.") from exc
                if response.id == request.id:
                    return response
            await self.close()
            raise MCPError(INTERNAL_ERROR, "MCP stdio returned too many uncorrelated messages.")

    async def send_notification(self, request: MCPRequest) -> None:
        if not request.notification:
            raise MCPError(INVALID_REQUEST, "Notification id must be omitted.")
        async with self._request_lock:
            await self.open()
            try:
                await self._write(request, time.monotonic() + self.response_timeout)
            except MCPError:
                await self.close()
                raise

    async def close(self) -> None:
        async with self._close_lock:
            if self._closed:
                return
            self._closed = True
            process = self._process
            self._process = None
            if process is not None:
                if process.stdin is not None:
                    process.stdin.close()
                if process.returncode is None:
                    try:
                        process.terminate()
                        await asyncio.wait_for(process.wait(), 2)
                    except (ProcessLookupError, OSError):
                        pass
                    except TimeoutError:
                        try:
                            process.kill()
                        except ProcessLookupError:
                            pass
                        try:
                            await asyncio.wait_for(process.wait(), 2)
                        except TimeoutError:
                            # Never let an uninterruptible child block shutdown
                            # forever; no further request will use this transport.
                            pass
                else:
                    await process.wait()
            if self._stderr_task is not None:
                self._stderr_task.cancel()
                try:
                    await self._stderr_task
                except asyncio.CancelledError:
                    pass
                self._stderr_task = None


class StreamableHTTPTransport(MCPTransport):
    """Single-endpoint Streamable HTTP client with DNS pinning and bounded I/O."""

    def __init__(
        self,
        url: str,
        *,
        token: str | None = None,
        allow_private: bool = False,
        request_timeout: float = DEFAULT_TIMEOUT_SECONDS,
        maximum_response_bytes: int = MAX_HTTP_RESPONSE_BYTES,
        http_transport: httpx.AsyncBaseTransport | None = None,
        target: OutboundTarget | None = None,
    ) -> None:
        if not 0.1 <= float(request_timeout) <= 60:
            raise MCPError(INVALID_PARAMS, "MCP HTTP timeout must be between 0.1 and 60 seconds.")
        if not 1024 <= maximum_response_bytes <= MAX_HTTP_RESPONSE_BYTES:
            raise MCPError(INVALID_PARAMS, "MCP HTTP response limit is invalid.")
        if token is not None and (len(token) > 20_000 or any(ord(c) < 32 or ord(c) == 127 for c in token)):
            raise MCPError(INVALID_PARAMS, "MCP bearer token contains invalid characters.")
        self.url = url
        self.token = token
        self.allow_private = allow_private
        self.request_timeout = float(request_timeout)
        self.maximum_response_bytes = maximum_response_bytes
        self._injected_transport = http_transport
        self._injected_target = target
        self._client: httpx.AsyncClient | None = None
        self._session_id: str | None = None
        self._protocol_version: str | None = None
        self._close_lock = asyncio.Lock()
        self._closed = False

    @property
    def session_id(self) -> str | None:
        return self._session_id

    def safe_destination(self) -> str:
        parsed = urlparse(self.url)
        try:
            port = parsed.port
        except ValueError:
            port = None
        host = parsed.hostname or "invalid"
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        default = 443 if parsed.scheme == "https" else 80
        return f"{parsed.scheme}://{host}" + (f":{port}" if port and port != default else "")

    async def open(self) -> None:
        if self._closed:
            raise MCPError(INTERNAL_ERROR, "MCP HTTP transport is closed.")
        if self._client is not None:
            return
        try:
            target = self._injected_target or await validate_outbound_url(
                self.url,
                allow_private=self.allow_private,
            )
        except NetworkPolicyError as exc:
            safe = str(exc).replace("Provider", "MCP").replace("provider", "MCP")
            raise MCPError(INVALID_PARAMS, safe) from exc
        transport = self._injected_transport or PinnedHTTPTransport(target)
        timeout = httpx.Timeout(
            connect=min(10.0, self.request_timeout),
            read=self.request_timeout,
            write=self.request_timeout,
            pool=min(10.0, self.request_timeout),
        )
        self._client = httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    def set_protocol_version(self, version: str) -> None:
        super().set_protocol_version(version)
        self._protocol_version = version

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        if self._protocol_version:
            headers["MCP-Protocol-Version"] = self._protocol_version
        return headers

    @staticmethod
    def _valid_session_value(value: str) -> bool:
        return 1 <= len(value) <= 256 and all(0x21 <= ord(c) <= 0x7E for c in value)

    def _track_session(self, value: str | None) -> None:
        if value is None:
            return
        if not self._valid_session_value(value):
            raise MCPError(INTERNAL_ERROR, "MCP server returned an invalid session identifier.")
        self._session_id = value

    async def _read_bounded(self, response: httpx.Response) -> bytes:
        length = response.headers.get("content-length")
        if length and length.isdigit() and int(length) > self.maximum_response_bytes:
            raise MCPError(INTERNAL_ERROR, "MCP HTTP response is too large.")
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > self.maximum_response_bytes:
                raise MCPError(INTERNAL_ERROR, "MCP HTTP response is too large.")
        return bytes(body)

    async def _post(self, request: MCPRequest) -> MCPResponse | None:
        await self.open()
        client = self._client
        if client is None:
            raise MCPError(INTERNAL_ERROR, "MCP HTTP client is unavailable.")
        try:
            async with client.stream(
                "POST",
                self.url,
                content=request.to_json().encode("utf-8"),
                headers=self._headers(),
            ) as response:
                status = response.status_code
                content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                session_header = response.headers.get("mcp-session-id")
                if status == 404 and self._session_id:
                    raise MCPError(INTERNAL_ERROR, "MCP session expired; explicitly reconnect before any further call.")
                if not 200 <= status < 300:
                    raise MCPError(INTERNAL_ERROR, f"MCP endpoint returned HTTP {status}; the request was not retried.")
                if request.method == "initialize":
                    self._track_session(session_header)
                elif session_header is not None:
                    if not self._valid_session_value(session_header):
                        raise MCPError(INTERNAL_ERROR, "MCP server returned an invalid session identifier.")
                    if self._session_id is None or not hmac.compare_digest(session_header, self._session_id):
                        raise MCPError(INTERNAL_ERROR, "MCP session changed during the connection; reconnect explicitly.")
                if status in {202, 204}:
                    return None
                if request.notification:
                    await self._read_bounded(response)
                    return None
                if content_type == "text/event-stream":
                    return await self._read_sse(response, request.id)
                if content_type != "application/json":
                    raise MCPError(INTERNAL_ERROR, "MCP endpoint returned an unsupported response content type.")
                body = await self._read_bounded(response)
                if not body:
                    return None
                parsed = MCPResponse.from_dict(body)
                if parsed.id != request.id:
                    raise MCPError(INTERNAL_ERROR, "MCP endpoint returned a mismatched JSON-RPC id.")
                return parsed
        except MCPError:
            raise
        except (httpx.HTTPError, OSError, ValueError) as exc:
            raise MCPError(INTERNAL_ERROR, f"MCP endpoint {self.safe_destination()} could not complete the request; it was not retried.") from exc

    async def _read_sse(self, response: httpx.Response, request_id: str | int) -> MCPResponse:
        parser = _SSEParser(request_id, self.maximum_response_bytes)
        length = response.headers.get("content-length")
        if length and length.isdigit() and int(length) > self.maximum_response_bytes:
            raise MCPError(INTERNAL_ERROR, "MCP HTTP response is too large.")
        async for chunk in response.aiter_bytes():
            matched = parser.feed(chunk)
            if matched is not None:
                return matched
        matched = parser.finish()
        if matched is not None:
            return matched
        raise parser.error()

    @staticmethod
    def _from_sse(body: bytes, request_id: str | int) -> MCPResponse:
        """Parse a complete SSE body; live responses use _read_sse instead."""
        parser = _SSEParser(request_id, MAX_HTTP_RESPONSE_BYTES)
        matched = parser.feed(body)
        if matched is None:
            matched = parser.finish()
        if matched is not None:
            return matched
        raise parser.error()

    async def send(self, request: MCPRequest) -> MCPResponse:
        if request.notification:
            raise MCPError(INVALID_REQUEST, "Use send_notification for a JSON-RPC notification.")
        response = await self._post(request)
        if response is None:
            raise MCPError(INTERNAL_ERROR, "MCP endpoint returned no response to a request.")
        return response

    async def send_notification(self, request: MCPRequest) -> None:
        if not request.notification:
            raise MCPError(INVALID_REQUEST, "Notification id must be omitted.")
        await self._post(request)

    async def close(self) -> None:
        async with self._close_lock:
            if self._closed:
                return
            self._closed = True
            client = self._client
            self._client = None
            if client is None:
                return
            try:
                if self._session_id:
                    try:
                        async with asyncio.timeout(2):
                            async with client.stream(
                                "DELETE", self.url, headers=self._headers(),
                            ) as response:
                                await self._read_bounded(response)
                    except (httpx.HTTPError, OSError, TimeoutError, RuntimeError, MCPError):
                        # Session deletion is bounded and best-effort; it never
                        # triggers a new initialize or tool retry during cleanup.
                        pass
            finally:
                await client.aclose()


# The old HTTP+SSE transport is not aliased: it is a different 2024 protocol
# transport and silently treating it as Streamable HTTP would be incompatible.


__all__ = [
    "InProcessTransport",
    "MCPTransport",
    "StdioTransport",
    "StreamableHTTPTransport",
]
