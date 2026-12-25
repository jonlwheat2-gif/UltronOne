from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import re
import secrets
import time
import uuid
import zipfile
from contextlib import asynccontextmanager, suppress

import httpx
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator
from docx import Document as WordDocument
from pptx import Presentation
from pypdf import PdfReader, apply_configuration

from . import __version__
from .agent import AgentRuntime, RunConflictError
from .agent_approvals import PlanConflictError, PlanDigestMismatchError, PlanNotFoundError
from .config import (
    API_DOCS,
    DEFAULT_SETTINGS,
    API_TOKEN,
    ALLOWED_HOSTS,
    CORS_ALLOWLIST,
    CORS_ORIGIN_KEYS,
    DATA_DIR,
    NATIVE_SHELL,
    ROOT_DIR,
)
from .data_lifecycle import DataLifecycle
from .database import SCHEMA_VERSION, Database, utc_now
from .desktop.git_inspector import GitInspectionError
from .desktop.inventory import network_inventory
from .desktop.pilot import PilotError
from .desktop.reminders import ReminderService
from .desktop.service import DesktopService
from .desktop.system import open_application, processes, snapshot
from .desktop.weather import forecast
from .evolution import ProposalConflictError, ProposalStore, validate_proposal
from .memory import MemoryStore, MemorySuppressedError, document_revision, memory_content_hash
from .memory_curation import MemoryCurator
from .mcp.service import MCPService, MCPServiceError
from .network import NetworkPolicyError, PinnedHTTPTransport, validate_local_only_target, validate_outbound_url
from .providers import ProviderConfig, ProviderError, adapter_for, config_from_row, demo_provider, public_provider
from .providers import policy as provider_policy
from .providers.capabilities import normalize_model_details
from .providers.local_models import LocalModelError, inspect_local_runtime
from .providers.telemetry import ProviderTelemetry
from .redaction import redact_text
from .runtime_config import build_runtime_configuration
from .runtime_security import SECURITY_HEADERS, bearer_token, host_allowed, origin_allowed
from .security import CredentialVault
from .tools import ToolRegistry


# Composition root: one database and one registry shared by HTTP and WebSocket runs.
db = Database()
vault = CredentialVault()
# New MCP ciphertext uses a separate file/key domain. The provider vault is
# supplied only to migrate early shared-domain MCP rows after full validation.
mcp_vault = CredentialVault(DATA_DIR / "mcp", key_domain="mcp")
memory = MemoryStore(db)
curator = MemoryCurator(db, memory)
proposals = ProposalStore(db)
tools = ToolRegistry(db, memory, proposals)
mcp_service = MCPService(db, mcp_vault, tools, legacy_vault=vault)
proposals.on_activate = tools.activate
proposals.on_deactivate = tools.deactivate
runtime = AgentRuntime(db, memory, proposals, tools, vault, curator)
desktop = DesktopService(db)
reminders = ReminderService(db)
data_lifecycle = DataLifecycle(db)

PROVIDER_KINDS = {"openai", "openai_compatible", "anthropic", "gemini", "ollama"}
BOOLEAN_SETTINGS = {"auto_memory", "memory_curation", "memory_retrieval", "self_evolution", "proactive_suggestions", "voice_replies", "voice_push_to_talk", "provider_failover"}
STRING_SETTINGS = {"assistant_name", "user_name", "persona", "timezone", "active_provider", "voice_input_language", "voice_reply_voice", "tool_approval_mode"}
INTEGER_SETTINGS = {"session_retention_days", "memory_retention_days"}
FLOAT_SETTINGS = {"voice_reply_rate", "voice_reply_pitch"}
LIST_SETTINGS = {"tool_approval_required"}
RETENTION_SETTING_KEYS = {"session_retention_days", "memory_retention_days"}


class ProviderPayload(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    kind: str
    # Short Ollama forms such as :11434 are normalized before URL validation.
    base_url: str = Field(min_length=1, max_length=2000)
    model: str = Field(min_length=1, max_length=300)
    api_key: str | None = Field(default=None, max_length=20_000)
    allow_private_network: bool = False
    # Omission preserves an existing restriction on update; create/test default off.
    local_only: bool | None = None
    make_active: bool = False

    @field_validator("kind")
    @classmethod
    def valid_kind(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in PROVIDER_KINDS:
            raise ValueError(f"Provider type must be one of: {', '.join(sorted(PROVIDER_KINDS))}")
        return value


class ProviderRoutingPayload(BaseModel):
    order: list[str] | None = Field(default=None, max_length=100)
    local_only: dict[str, Any] | None = None


class ProviderUsageClearPayload(BaseModel):
    confirmation: str = Field(min_length=1, max_length=32)


class ProviderDiagnosticPayload(ProviderPayload):
    provider_id: str | None = Field(default=None, max_length=100)


class ProviderRoutingResetPayload(BaseModel):
    confirmation: str = Field(min_length=1, max_length=32)


class LocalModelInventoryPayload(BaseModel):
    runtime: Literal["ollama", "lmstudio"]
    base_url: str = Field(min_length=1, max_length=2000)
    api_key: str | None = Field(default=None, max_length=20_000)
    allow_private_network: bool = False


class MemoryPayload(BaseModel):
    content: str = Field(min_length=1, max_length=20_000)
    tags: list[str] = Field(default_factory=list, max_length=8)


class MemoryEditPayload(BaseModel):
    expected_content: str = Field(min_length=1, max_length=20_000)
    content: str = Field(min_length=1, max_length=20_000)
    tags: list[str] = Field(default_factory=list, max_length=8)


class MemorySuppressionPayload(BaseModel):
    expected_content: str = Field(min_length=1, max_length=20_000)


class MemoryReviewPayload(BaseModel):
    trust: str = Field(min_length=1, max_length=20)
    expected_content: str = Field(min_length=1, max_length=20_000)
    confirmation: str = Field(min_length=1, max_length=32)

    @field_validator("trust")
    @classmethod
    def valid_trust(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in {"trusted", "untrusted"}:
            raise ValueError("Review trust must be trusted or untrusted.")
        return value


class MemoryFeedbackPayload(BaseModel):
    signal: str = Field(min_length=1, max_length=20)
    expected_content: str = Field(min_length=1, max_length=20_000)

    @field_validator("signal")
    @classmethod
    def valid_signal(cls, value: str) -> str:
        if value not in {"helpful", "not_helpful"}:
            raise ValueError("Feedback must be helpful or not_helpful.")
        return value


class MemoryCurationReviewPayload(BaseModel):
    approve: bool
    expected_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmation: str = Field(min_length=1, max_length=32)


class DocumentReviewPayload(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    chunks: int = Field(ge=1, le=100)
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmation: str = Field(min_length=1, max_length=32)


class KnowledgeDocumentPayload(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    text: str | None = Field(default=None, max_length=150_000)
    content_base64: str | None = Field(default=None, max_length=7_000_000)


class ProposalPayload(BaseModel):
    name: str = Field(min_length=3, max_length=80)
    description: str = Field(min_length=10, max_length=600)
    instructions: str = Field(min_length=20, max_length=12_000)
    allowed_tools: list[str] = Field(default_factory=list, max_length=8)


class ReviewPayload(BaseModel):
    approve: bool
    # Optional for compatibility with older local clients; the current UI
    # always sends it so a stale review cannot approve a different revision.
    expected_version: int | None = Field(default=None, ge=1)


class ProposalRevisionPayload(BaseModel):
    expected_version: int = Field(ge=1)
    expected_head_version: int = Field(ge=1)
    name: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=600)
    instructions: str | None = Field(default=None, max_length=12_000)
    allowed_tools: list[str] | None = Field(default=None, max_length=8)


class ProposalArchivePayload(BaseModel):
    expected_version: int | None = Field(default=None, ge=1)


class PlanReviewPayload(BaseModel):
    plan_digest: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    approve: bool


class SessionPayload(BaseModel):
    title: str | None = Field(default=None, max_length=120)


class ChatPayload(BaseModel):
    session_id: str
    content: str = Field(min_length=1, max_length=30_000)
    provider_id: str | None = None
    # Existing API clients retain synchronous behavior. Interactive clients use
    # false so an approval wait never holds their original HTTP request open.
    wait_for_completion: bool = True


class DesktopTogglePayload(BaseModel):
    feature_id: str
    enabled: bool
    confirmation: str | None = Field(default=None, max_length=64)


class PilotInspectPayload(BaseModel):
    handle: str = Field(min_length=1, max_length=20)
    title: str = Field(min_length=1, max_length=160)
    include_text: bool = False


class PilotPlanPayload(BaseModel):
    snapshot_id: str = Field(min_length=16, max_length=16, pattern=r"^[0-9a-f]{16}$")
    plan: str = Field(min_length=1, max_length=4000)


class PilotExecutePayload(BaseModel):
    snapshot_id: str = Field(min_length=16, max_length=16, pattern=r"^[0-9a-f]{16}$")
    plan: str = Field(min_length=1, max_length=4000)
    plan_digest: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    mode: Literal["strict", "autonomous"]
    confirmation: str | None = Field(default=None, max_length=64)


class PilotApprovePayload(BaseModel):
    execution_id: str = Field(min_length=16, max_length=16, pattern=r"^[0-9a-f]{16}$")
    action_index: int = Field(ge=1, le=12)
    action_digest: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


class AppLaunchPayload(BaseModel):
    alias: str = Field(min_length=1, max_length=40)


class WeatherPayload(BaseModel):
    location: str = Field(min_length=2, max_length=120)


class ReminderRecurrencePayload(BaseModel):
    # Do not silently discard misspelled rule fields or coerce booleans/floats
    # into integers. The service remains authoritative for semantic bounds.
    model_config = ConfigDict(extra="forbid", strict=True)

    type: str = Field(default="none", min_length=1, max_length=20)
    interval: int = Field(default=1)
    unit: str = Field(default="minutes", min_length=1, max_length=20)
    timezone: str | None = Field(default=None, max_length=100)


def _reminder_datetime_input(value: Any) -> Any:
    """Accept ISO JSON strings (and internal datetimes), not numeric epochs."""
    if not isinstance(value, (str, datetime)):
        raise ValueError("due_at must be an ISO datetime string.")
    return value


class ReminderPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200, strict=True)
    due_at: datetime
    kind: str = Field(default="reminder", strict=True)
    recurrence: ReminderRecurrencePayload | None = None

    @field_validator("due_at", mode="before")
    @classmethod
    def validate_due_at_input(cls, value: Any) -> Any:
        return _reminder_datetime_input(value)


class ReminderEditPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200, strict=True)
    due_at: datetime
    # Omission preserves the current rule. Send type="none" to make a
    # recurring reminder one-shot; null is treated like omission for compatibility.
    recurrence: ReminderRecurrencePayload | None = None

    @field_validator("due_at", mode="before")
    @classmethod
    def validate_due_at_input(cls, value: Any) -> Any:
        return _reminder_datetime_input(value)


class ReminderSnoozePayload(BaseModel):
    minutes: int = Field(ge=1, le=10_080)


class TimerPayload(BaseModel):
    seconds: int = Field(ge=1, le=31_536_000)
    label: str = Field(default="Timer", min_length=1, max_length=200)


class DataClearPayload(BaseModel):
    scope: str
    confirmation: str = Field(min_length=1, max_length=32)

    @field_validator("scope")
    @classmethod
    def valid_scope(cls, value: str) -> str:
        value = value.strip().lower()
        allowed = {"conversations", "memories", "documents", "reminders", "activity", "providers", "mcp", "all"}
        if value not in allowed:
            raise ValueError(f"Clear scope must be one of: {', '.join(sorted(allowed))}")
        return value


class MCPServerPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(min_length=2, max_length=80)
    transport: Literal["streamable_http", "stdio"]
    url: str | None = Field(default=None, min_length=8, max_length=2000)
    command: str | None = Field(default=None, min_length=1, max_length=1000)
    args: list[str] | None = Field(default=None, max_length=16)
    token: str | None = Field(default=None, max_length=20_000)
    allow_private_network: bool = False
    confirmation: str = Field(default="", max_length=32)


class MCPServerUpdatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_revision: int = Field(ge=1)
    confirmation: str = Field(min_length=1, max_length=32)
    name: str | None = Field(default=None, min_length=2, max_length=80)
    transport: Literal["streamable_http", "stdio"] | None = None
    url: str | None = Field(default=None, min_length=8, max_length=2000)
    command: str | None = Field(default=None, min_length=1, max_length=1000)
    args: list[str] | None = Field(default=None, max_length=16)
    token: str | None = Field(default=None, max_length=20_000)
    allow_private_network: bool | None = None
    clear_token: bool = False


class MCPServerEnablePayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    enabled: bool
    expected_revision: int = Field(ge=1)
    confirmation: str = Field(min_length=1, max_length=32)


class MCPServerConnectPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_revision: int = Field(ge=1)
    confirmation: str = Field(min_length=1, max_length=32)


class MCPServerDeletePayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_revision: int = Field(ge=1)
    confirmation: str = Field(min_length=1, max_length=32)


class MCPToolPolicyPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    remote_name: str = Field(min_length=1, max_length=128)
    enabled: bool
    expected_revision: int = Field(ge=1)
    expected_tool_revision: int = Field(ge=1)
    confirmation: str = Field(min_length=1, max_length=32)


class ConnectionManager:
    def __init__(self) -> None:
        self.connections: set[WebSocket] = set()
        self.locks: dict[WebSocket, asyncio.Lock] = {}

    def register(self, websocket: WebSocket) -> None:
        """Register only after request guards and authentication have passed."""
        self.connections.add(websocket)
        self.locks[websocket] = asyncio.Lock()

    def disconnect(self, websocket: WebSocket) -> None:
        self.connections.discard(websocket)
        self.locks.pop(websocket, None)

    async def send(self, websocket: WebSocket, event: dict[str, Any]) -> None:
        lock = self.locks.get(websocket)
        if not lock:
            return
        async with lock:
            await websocket.send_json(event)

    async def broadcast(self, event: dict[str, Any], exclude: WebSocket | None = None) -> None:
        for connection in list(self.connections):
            if connection == exclude:
                continue
            try:
                await self.send(connection, event)
            except Exception:
                self.disconnect(connection)


manager = ConnectionManager()


def bootstrap() -> None:
    if db.query_one("SELECT id FROM sessions LIMIT 1"):
        return
    session_id = uuid.uuid4().hex
    now = utc_now()
    db.execute(
        "INSERT INTO sessions(id, title, created_at, updated_at) VALUES (?, 'New conversation', ?, ?)",
        (session_id, now, now),
    )
    runtime._store_message(
        session_id,
        "assistant",
        "**ULTRON ONE is online.**\n\nI’m your local agent command center: provider-agnostic by design, with persistent memory and supervised evolution. I’m currently using the **local demo runtime**—no API key or network model is needed to explore.\n\nAdd a provider in **Settings → Providers** when you’re ready for open-ended reasoning, or try “Remember that I prefer concise updates”.",
        metadata={"welcome": True, "demo": True},
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Approval waiters are process-local. Never leave a previous process's run
    # looking resumable after its authorization and task have disappeared.
    runtime.recover_startup_runs()
    data_lifecycle.apply_retention()
    # Saved MCP allowances are restored from local metadata only. DNS, child
    # processes, and discovery wait for explicit connect or exact-plan approval.
    mcp_service.restore()
    bootstrap()
    last_retention_check = time.monotonic()

    async def watch_reminders() -> None:
        nonlocal last_retention_check
        while True:
            if time.monotonic() - last_retention_check >= 3600:
                removed = data_lifecycle.apply_retention()
                last_retention_check = time.monotonic()
                if any(removed.values()):
                    await manager.broadcast({"type": "data_retention", "removed": removed})
            for item in reminders.pop_due():
                # The service commits the transition and its one history row
                # atomically. Retries carry no activity member and therefore
                # cannot duplicate the activity stream.
                event = item.pop("activity", None)
                if event:
                    await manager.broadcast({"type": "activity", "event": event})
                # Due rows are retried until a user explicitly acknowledges
                # them in a connected app; a closed app does not lose them.
                await manager.broadcast({"type": "reminder_due", "reminder": item})
            await asyncio.sleep(1)

    reminder_task = asyncio.create_task(watch_reminders(), name="ultron-reminder-watcher")
    try:
        yield
    finally:
        desktop.shutdown_pilot()
        reminder_task.cancel()
        with suppress(asyncio.CancelledError):
            await reminder_task
        tasks = list(runtime.active_tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await mcp_service.close()


app = FastAPI(
    title="ULTRON ONE",
    version=__version__,
    description="Provider-agnostic personal agent runtime with local memory and supervised evolution.",
    lifespan=lifespan,
    docs_url="/docs" if API_DOCS else None,
    redoc_url="/redoc" if API_DOCS else None,
    openapi_url="/openapi.json" if API_DOCS else None,
)


@app.exception_handler(ProviderError)
async def provider_error_handler(request: Request, exc: ProviderError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": redact_text(str(exc), maximum=2000)})


@app.exception_handler(MCPServiceError)
async def mcp_error_handler(request: Request, exc: MCPServiceError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": str(exc), "kind": exc.kind},
        headers={"Cache-Control": "no-store"},
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    if request.url.path.startswith("/api/mcp/"):
        # Default FastAPI errors include the rejected input value. MCP payloads
        # can contain bearer tokens, so return only non-sensitive field metadata.
        fields = [
            {"location": list(error.get("loc", ()))[1:], "type": error.get("type", "invalid")}
            for error in exc.errors()[:20]
        ]
        return JSONResponse(
            status_code=422,
            content={"detail": "Invalid MCP request payload.", "fields": fields},
            headers={"Cache-Control": "no-store"},
        )
    return await request_validation_exception_handler(request, exc)


app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(CORS_ALLOWLIST),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type", "X-Ultron-Token"],
)


def _guarded_response(request: Request, detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=403,
        content={"detail": detail},
        headers=SECURITY_HEADERS,
    )


@app.middleware("http")
async def guard_http_request(request: Request, call_next: Any) -> Any:
    host = request.headers.get("Host", "")
    origin = request.headers.get("Origin", "")
    if not host_allowed(host, ALLOWED_HOSTS):
        return _guarded_response(request, "The request Host is not in the local runtime allowlist.")
    if not origin_allowed(origin, host, CORS_ORIGIN_KEYS, ALLOWED_HOSTS):
        return _guarded_response(request, "The request Origin is not in the local runtime allowlist.")
    response = await call_next(request)
    for key, value in SECURITY_HEADERS.items():
        response.headers[key] = value
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


def tokens_match(supplied: str) -> bool:
    if not API_TOKEN:
        return True
    return secrets.compare_digest(supplied.encode("utf-8"), API_TOKEN.encode("utf-8"))


async def require_api_token(request: Request) -> None:
    if not API_TOKEN:
        return
    supplied = bearer_token(request.headers.get("Authorization", "")) or request.headers.get("X-Ultron-Token", "")
    if not tokens_match(supplied):
        raise HTTPException(status_code=401, detail="A valid ULTRON_API_TOKEN is required.")


router = APIRouter(prefix="/api", dependencies=[Depends(require_api_token)])


def native_requested(request: Request) -> bool:
    # A browser header is not proof of a native process. Only the sidecar's
    # supervised environment can elevate desktop feature availability.
    return NATIVE_SHELL


def message_row(row: Any) -> dict[str, Any]:
    def load(value: str | None, default: Any) -> Any:
        if not value:
            return default
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return default

    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "role": row["role"],
        "content": row["content"],
        "tool_calls": load(row["tool_calls"], None),
        "tool_call_id": row["tool_call_id"],
        "name": row["name"],
        "metadata": load(row["metadata"], {}),
        "created_at": row["created_at"],
    }


def event_row(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "run_id": row["run_id"],
        "session_id": row["session_id"],
        "type": row["type"],
        "title": row["title"],
        "detail": row["detail"],
        "created_at": row["created_at"],
    }


def provider_config(payload: ProviderPayload, provider_id: str, api_key: str = "") -> ProviderConfig:
    config = ProviderConfig(
        id=provider_id,
        name=payload.name.strip(),
        kind=payload.kind,
        base_url=payload.base_url.strip().rstrip("/"),
        model=payload.model.strip(),
        api_key=api_key,
        allow_private_network=payload.allow_private_network,
        local_only=bool(payload.local_only),
    )
    config.validate()
    return config


def public_provider_row(row: Any, active_id: str, settings: dict[str, Any] | None = None) -> dict[str, Any]:
    current = settings if settings is not None else db.get_settings()
    return public_provider(
        row,
        active_id,
        local_only=provider_policy.local_only(current, row["id"]),
    )


def set_settings_in_transaction(conn: Any, values: dict[str, Any]) -> None:
    unknown = set(values) - set(DEFAULT_SETTINGS)
    if unknown:
        raise ValueError(f"Unknown settings: {', '.join(sorted(unknown))}")
    for key, value in values.items():
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value)),
        )


def diagnostic_provider_config(payload: ProviderDiagnosticPayload) -> ProviderConfig:
    """Unsaved diagnostics may tighten, but never loosen, a saved provider policy."""
    api_key = (payload.api_key or "").strip()
    config = provider_config(payload, payload.provider_id or "diagnostic", api_key)
    if payload.provider_id:
        row = db.query_one("SELECT id FROM providers WHERE id = ?", (payload.provider_id,))
        if not row:
            raise HTTPException(status_code=404, detail="Provider not found for diagnostic policy.")
        saved = provider_policy.local_only(db.get_settings(), payload.provider_id)
        config.local_only = config.local_only or saved
    return config


async def test_provider_config(config: ProviderConfig) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        adapter = adapter_for(config)
        response = await adapter.complete(
            [
                {"role": "system", "content": "You are a connectivity test. Reply briefly."},
                {"role": "user", "content": "Reply with exactly: OK"},
            ],
            [],
            timeout=25,
        )
        return {
            "ok": True,
            "provider": config.name,
            "model": config.model,
            "content": redact_text(response.content, secret_values=(config.api_key,), maximum=1000),
            "usage": response.usage,
            "latency_ms": round((time.perf_counter() - started) * 1000),
            "tested_at": utc_now(),
            "local_only": config.local_only,
        }
    except ProviderError as exc:
        message = redact_text(str(exc), secret_values=(config.api_key,), maximum=2000)
        return {
            "ok": False,
            "provider": config.name,
            "model": config.model,
            "error": message,
            "latency_ms": round((time.perf_counter() - started) * 1000),
            "tested_at": utc_now(),
            "local_only": config.local_only,
        }


@router.get("/health")
async def health() -> dict[str, Any]:
    settings = db.get_settings()
    return {
        "product": "ULTRON ONE",
        "status": "ok",
        "version": __version__,
        "runtime": "demo" if settings.get("active_provider") == "demo" else "provider",
        "active_provider": settings.get("active_provider"),
        "active_skills": len(proposals.active()),
        "pending_proposals": proposals.counts()["pending"],
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/runtime-configuration")
async def runtime_configuration() -> dict[str, Any]:
    row = db.query_one("SELECT COUNT(*) AS count FROM providers")
    return build_runtime_configuration(
        db.get_settings(),
        provider_count=int(row["count"]) if row else 0,
        schema_version=SCHEMA_VERSION,
    )


@router.get("/providers")
async def list_providers() -> dict[str, Any]:
    settings = db.get_settings()
    active_id = str(settings.get("active_provider") or "demo")
    rows = db.query("SELECT * FROM providers ORDER BY created_at")
    items = [demo_provider(active_id == "demo")] + [public_provider_row(row, active_id, settings) for row in rows]
    return {"providers": items, "active_id": active_id}


@router.get("/providers/usage")
async def get_provider_usage() -> dict[str, Any]:
    return runtime.telemetry.summary()


@router.post("/providers/usage/clear")
async def clear_provider_usage(payload: ProviderUsageClearPayload) -> dict[str, Any]:
    if payload.confirmation != "CLEAR USAGE":
        raise HTTPException(status_code=400, detail="Type CLEAR USAGE exactly to confirm telemetry removal.")
    if any(not task.done() for task in runtime.active_tasks.values()):
        raise HTTPException(status_code=409, detail="Stop active runs before clearing provider usage history.")
    removed = runtime.telemetry.clear()
    await manager.broadcast({"type": "providers_changed"})
    return {"removed": removed, "scope": "provider_telemetry"}


@router.post("/providers", status_code=201)
async def create_provider(payload: ProviderPayload) -> dict[str, Any]:
    provider_id = uuid.uuid4().hex
    api_key = (payload.api_key or "").strip()
    config = provider_config(payload, provider_id, api_key)
    now = utc_now()
    try:
        settings = db.get_settings()
        updates: dict[str, Any] = {
            provider_policy.POLICIES_SETTING: provider_policy.with_local_only(
                settings, provider_id, config.local_only
            ),
        }
        if payload.make_active:
            updates["active_provider"] = provider_id
        encrypted = vault.encrypt(api_key) if api_key else None
        hint = vault.hint(api_key) if api_key else ""
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO providers(id, name, kind, base_url, model, encrypted_key, allow_private_network, key_hint, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    provider_id, config.name, config.kind, config.base_url, config.model,
                    encrypted, int(config.allow_private_network), hint, now, now,
                ),
            )
            set_settings_in_transaction(conn, updates)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    row = db.query_one("SELECT * FROM providers WHERE id = ?", (provider_id,))
    assert row is not None
    db.add_event("provider_created", f"Provider added · {config.name}", config.model)
    return {"provider": public_provider_row(row, str(db.get_settings().get("active_provider")))}


def routing_snapshot() -> dict[str, Any]:
    settings = db.get_settings()
    rows = provider_policy.ordered_rows(
        db.query("SELECT * FROM providers WHERE enabled = 1 ORDER BY created_at"),
        settings,
    )
    active_id = str(settings.get("active_provider") or "demo")
    return {
        "order": [row["id"] for row in rows],
        "local_only": {row["id"]: provider_policy.local_only(settings, row["id"]) for row in rows},
        "failover_enabled": bool(settings.get("provider_failover")),
        "providers": [public_provider_row(row, active_id, settings) for row in rows],
        "note": "Failover is opt-in, follows this order, and runs only before tools. Manual provider selection never fails over. Local-only primaries can use only local-only backups.",
    }


@router.get("/providers/routing")
async def get_provider_routing() -> dict[str, Any]:
    return routing_snapshot()


@router.put("/providers/routing")
async def update_provider_routing(payload: ProviderRoutingPayload) -> dict[str, Any]:
    if payload.order is None and payload.local_only is None:
        raise HTTPException(status_code=400, detail="Provide a route order or local-only policy update.")
    settings = db.get_settings()
    raw_policies = settings.get(provider_policy.POLICIES_SETTING)
    raw_order = settings.get(provider_policy.ORDER_SETTING)
    if (
        not isinstance(raw_policies, dict)
        or not isinstance(raw_order, list)
        or any(not isinstance(item, str) for item in raw_order)
        or len(set(raw_order)) != len(raw_order)
    ):
        raise HTTPException(status_code=400, detail="Stored routing policy is invalid; use the confirmed routing reset before editing it.")
    rows = db.query("SELECT id FROM providers WHERE enabled = 1")
    known = {row["id"] for row in rows}
    order = raw_order
    policies = dict(raw_policies)
    if payload.order is not None:
        if any(not isinstance(item, str) for item in payload.order):
            raise HTTPException(status_code=400, detail="Route order entries must be provider IDs.")
        if len(set(payload.order)) != len(payload.order) or not set(payload.order) <= known:
            raise HTTPException(status_code=400, detail="Route order contains duplicate or unknown providers.")
        order = list(payload.order)
    if payload.local_only is not None:
        for provider_id, enabled in payload.local_only.items():
            if provider_id not in known or type(enabled) is not bool:
                raise HTTPException(status_code=400, detail="Local-only updates require known providers and boolean values.")
            policies[provider_id] = {"local_only": enabled}
    db.set_settings({
        provider_policy.ORDER_SETTING: order,
        provider_policy.POLICIES_SETTING: policies,
    })
    await manager.broadcast({"type": "providers_changed"})
    return routing_snapshot()


@router.post("/providers/routing/reset")
async def reset_provider_routing(payload: ProviderRoutingResetPayload) -> dict[str, Any]:
    if payload.confirmation != "RESET ROUTING":
        raise HTTPException(status_code=400, detail="Type RESET ROUTING exactly to confirm a fail-closed routing reset.")
    rows = db.query("SELECT id FROM providers")
    updates = {
        provider_policy.POLICIES_SETTING: {
            row["id"]: {"local_only": True} for row in rows
        },
        provider_policy.ORDER_SETTING: [],
        "provider_failover": False,
    }
    with db.transaction() as conn:
        set_settings_in_transaction(conn, updates)
    await manager.broadcast({"type": "providers_changed"})
    return routing_snapshot()


@router.put("/providers/{provider_id}")
async def update_provider(provider_id: str, payload: ProviderPayload) -> dict[str, Any]:
    existing = db.query_one("SELECT * FROM providers WHERE id = ?", (provider_id,))
    if not existing:
        raise HTTPException(status_code=404, detail="Provider not found.")
    new_key = (payload.api_key or "").strip()
    api_key = new_key or (vault.decrypt(existing["encrypted_key"]) if existing["encrypted_key"] else "")
    config = provider_config(payload, provider_id, api_key)
    encrypted = vault.encrypt(new_key) if new_key else existing["encrypted_key"]
    hint = vault.hint(new_key) if new_key else existing["key_hint"]
    settings = db.get_settings()
    saved_local_only = provider_policy.local_only(settings, provider_id)
    requested_local_only = saved_local_only if payload.local_only is None else payload.local_only
    try:
        updates: dict[str, Any] = {
            provider_policy.POLICIES_SETTING: provider_policy.with_local_only(
                settings, provider_id, requested_local_only
            ),
        }
        if payload.make_active:
            updates["active_provider"] = provider_id
        with db.transaction() as conn:
            conn.execute(
                "UPDATE providers SET name = ?, kind = ?, base_url = ?, model = ?, encrypted_key = ?, allow_private_network = ?, key_hint = ?, updated_at = ? "
                "WHERE id = ?",
                (config.name, config.kind, config.base_url, config.model, encrypted, int(config.allow_private_network), hint, utc_now(), provider_id),
            )
            set_settings_in_transaction(conn, updates)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    row = db.query_one("SELECT * FROM providers WHERE id = ?", (provider_id,))
    assert row is not None
    return {"provider": public_provider_row(row, str(db.get_settings().get("active_provider")))}


@router.post("/providers/{provider_id}/activate")
async def activate_provider(provider_id: str) -> dict[str, Any]:
    if provider_id == "demo":
        db.set_settings({"active_provider": "demo"})
    else:
        row = db.query_one("SELECT id FROM providers WHERE id = ? AND enabled = 1", (provider_id,))
        if not row:
            raise HTTPException(status_code=404, detail="Provider not found or disabled.")
        db.set_settings({"active_provider": provider_id})
    await manager.broadcast({"type": "providers_changed"})
    return await list_providers()


@router.delete("/providers/{provider_id}")
async def delete_provider(provider_id: str) -> dict[str, Any]:
    row = db.query_one("SELECT * FROM providers WHERE id = ?", (provider_id,))
    if not row:
        raise HTTPException(status_code=404, detail="Provider not found.")
    settings = db.get_settings()
    try:
        updates = provider_policy.without_provider(settings, provider_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if settings.get("active_provider") == provider_id:
        updates["active_provider"] = "demo"
    with db.transaction() as conn:
        conn.execute("DELETE FROM providers WHERE id = ?", (provider_id,))
        removed_telemetry = ProviderTelemetry.remove_provider(conn, provider_id)
        set_settings_in_transaction(conn, updates)
    await manager.broadcast({"type": "providers_changed"})
    return {"deleted": True, "id": provider_id, "provider_telemetry_removed": removed_telemetry}


@router.post("/providers/{provider_id}/test")
async def test_saved_provider(provider_id: str) -> dict[str, Any]:
    row = db.query_one("SELECT * FROM providers WHERE id = ?", (provider_id,))
    if not row:
        raise HTTPException(status_code=404, detail="Provider not found.")
    settings = db.get_settings()
    return await test_provider_config(config_from_row(
        row,
        vault,
        local_only=provider_policy.local_only(settings, provider_id),
    ))


@router.post("/providers/test")
async def test_unsaved_provider(payload: ProviderDiagnosticPayload) -> dict[str, Any]:
    return await test_provider_config(diagnostic_provider_config(payload))


@router.post("/providers/local-models")
async def local_model_inventory(payload: LocalModelInventoryPayload) -> dict[str, Any]:
    """Explicit read-only inventory; saved credentials and provider policy are not used."""
    try:
        return await inspect_local_runtime(
            runtime=payload.runtime,
            base_url=payload.base_url,
            api_key=(payload.api_key or "").strip(),
            allow_private_network=payload.allow_private_network,
        )
    except LocalModelError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/providers/models")
async def discover_provider_models(payload: ProviderDiagnosticPayload) -> dict[str, Any]:
    """Discover model IDs from OpenAI-compatible endpoints without saving credentials."""
    if payload.kind not in {"openai", "openai_compatible", "ollama"}:
        raise HTTPException(status_code=400, detail="Model discovery is available for OpenAI-compatible endpoints.")
    config = diagnostic_provider_config(payload)
    base_url = config.base_url
    try:
        target = await validate_outbound_url(base_url, allow_private=config.allow_private_network)
    except NetworkPolicyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if config.local_only:
        try:
            validate_local_only_target(target)
        except NetworkPolicyError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
    headers = {"Accept": "application/json"}
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"
    try:
        async with httpx.AsyncClient(
            timeout=12.0,
            follow_redirects=False,
            trust_env=False,
            transport=PinnedHTTPTransport(target),
        ) as client:
            response = await client.get(f"{base_url}/models", headers=headers)
        response.raise_for_status()
        body = response.json()
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=504, detail="Model discovery timed out.") from exc
    except (httpx.HTTPError, ValueError) as exc:
        detail = redact_text(f"Could not load models: {exc}", secret_values=(config.api_key,), maximum=2000)
        raise HTTPException(status_code=502, detail=detail) from exc
    details, truncated = normalize_model_details(body)
    models = [item["id"] for item in details]
    if not models:
        raise HTTPException(status_code=502, detail="The endpoint responded, but did not return any model IDs.")
    return {"models": models, "model_details": details, "truncated": truncated}


@router.get("/sessions")
async def list_sessions() -> dict[str, Any]:
    rows = db.query(
        "SELECT s.*, (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) AS message_count "
        "FROM sessions s ORDER BY s.updated_at DESC LIMIT 100"
    )
    return {
        "sessions": [
            {
                "id": row["id"],
                "title": row["title"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "message_count": row["message_count"],
            }
            for row in rows
        ]
    }


@router.post("/sessions", status_code=201)
async def create_session(payload: SessionPayload | None = None) -> dict[str, Any]:
    session_id = uuid.uuid4().hex
    now = utc_now()
    title = (payload.title if payload and payload.title else "New conversation").strip()
    db.execute(
        "INSERT INTO sessions(id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
        (session_id, title or "New conversation", now, now),
    )
    row = db.query_one("SELECT * FROM sessions WHERE id = ?", (session_id,))
    assert row is not None
    return {"session": {"id": row["id"], "title": row["title"], "created_at": row["created_at"], "updated_at": row["updated_at"], "message_count": 0}}


@router.get("/sessions/{session_id}/messages")
async def get_messages(session_id: str) -> dict[str, Any]:
    session = db.query_one("SELECT * FROM sessions WHERE id = ?", (session_id,))
    if not session:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    rows = db.query("SELECT * FROM messages WHERE session_id = ? ORDER BY rowid", (session_id,))
    return {
        "session": {"id": session["id"], "title": session["title"], "updated_at": session["updated_at"]},
        "messages": [message_row(row) for row in rows],
    }

@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str) -> dict[str, Any]:
    row = db.query_one("SELECT id FROM sessions WHERE id = ?", (session_id,))
    if not row:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
    return {"deleted": True, "id": session_id}


@router.post("/chat")
async def chat(payload: ChatPayload) -> dict[str, Any]:
    if not db.query_one("SELECT id FROM sessions WHERE id = ?", (payload.session_id,)):
        raise HTTPException(status_code=404, detail="Conversation not found.")
    events: list[dict[str, Any]] = []

    async def collect(event: dict[str, Any]) -> None:
        events.append(event)

    try:
        run_id = runtime.start(payload.session_id, payload.content, collect, payload.provider_id)
    except RunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not payload.wait_for_completion:
        return {"run_id": run_id, "status": "accepted"}
    task = runtime.active_tasks.get(run_id)
    if task:
        return await task
    return {"run_id": run_id, "status": "unknown"}


@router.get("/agent/runs")
async def list_agent_runs(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10_000),
) -> dict[str, Any]:
    return runtime.run_history_list(limit=limit, offset=offset)


@router.get("/agent/runs/{run_id}/history")
async def get_agent_run_history(run_id: str) -> dict[str, Any]:
    detail = runtime.run_history_detail(run_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Agent run not found.")
    return detail


@router.get("/agent/runs/{run_id}")
async def get_agent_run(run_id: str) -> dict[str, Any]:
    status = runtime.run_status(run_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Agent run not found.")
    return status


@router.post("/agent/runs/{run_id}/cancel")
async def cancel_agent_run(run_id: str) -> dict[str, Any]:
    if not db.query_one("SELECT id FROM runs WHERE id = ?", (run_id,)):
        raise HTTPException(status_code=404, detail="Agent run not found.")
    cancelled = await runtime.cancel(run_id)
    return {"run_id": run_id, "cancelled": cancelled}


@router.get("/agent/plans")
async def list_agent_plans(
    session_id: str | None = Query(default=None, max_length=128),
    status: str = Query(default="pending", max_length=32),
) -> dict[str, Any]:
    if status not in {"pending", "approved", "rejected", "expired", "cancelled"}:
        raise HTTPException(status_code=400, detail="Unknown tool plan status.")
    items = runtime.approvals.list(session_id=session_id or None, status=status)
    return {
        "plans": items,
        "storage": "process_local_expiring",
        "note": "Pending plans cannot survive restart. Approval binds the exact run, tool allowlist, call IDs, names, and arguments.",
    }


@router.post("/agent/plans/{plan_id}/review")
async def review_agent_plan(plan_id: str, payload: PlanReviewPayload) -> dict[str, Any]:
    try:
        plan = runtime.review_plan(plan_id, payload.plan_digest, payload.approve)
    except PlanNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (PlanConflictError, PlanDigestMismatchError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    decision = "approved" if payload.approve else "rejected"
    event = db.add_event(
        "plan_reviewed",
        f"Tool plan {decision}",
        f"Exact plan digest {plan['digest'][:16]}…; {plan['call_count']} call(s). Approval is not evidence of tool success.",
        run_id=plan["run_id"],
        session_id=plan["session_id"],
    )
    await manager.broadcast({"type": "plan_reviewed", "plan": plan, "run_id": plan["run_id"], "session_id": plan["session_id"]})
    await manager.broadcast({"type": "activity", "event": event})
    return {"plan": plan}


@router.get("/memories")
async def list_memories(query: str = "", limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
    items = memory.search(query, limit=min(limit, 50)) if query.strip() else memory.list(limit)
    return {"memories": items, "stats": memory.stats()}


@router.post("/memories", status_code=201)
async def create_memory(payload: MemoryPayload) -> dict[str, Any]:
    try:
        item = memory.add(payload.content, payload.tags, source="user", trust="auto")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    event = db.add_event("memory_created", "Memory saved locally", item["content"])
    await manager.broadcast({"type": "memory_created", "memory": item})
    await manager.broadcast({"type": "activity", "event": event})
    return {"memory": item}


@router.patch("/memories/{memory_id}")
async def edit_memory(memory_id: str, payload: MemoryEditPayload) -> dict[str, Any]:
    try:
        item = memory.edit(memory_id, payload.expected_content, payload.content, payload.tags)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="Memory not found.")
    await manager.broadcast({"type": "memory_changed", "memory": item})
    return {
        "memory": item,
        "note": "Edited text is pending or quarantined; prior trust, feedback, and approved relations were not carried forward.",
    }


@router.post("/memories/{memory_id}/do-not-remember")
async def suppress_memory(memory_id: str, payload: MemorySuppressionPayload) -> dict[str, Any]:
    try:
        item = memory.suppress(memory_id, payload.expected_content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="Memory not found.")
    await manager.broadcast({"type": "memory_changed", "memory": item})
    await manager.broadcast({"type": "memory_suppressions_changed"})
    return {
        "memory": item,
        "note": "The row is quarantined, not deleted. Future exact normalized saves are blocked until you allow them again.",
    }


@router.post("/memories/{memory_id}/review")
async def review_memory(memory_id: str, payload: MemoryReviewPayload) -> dict[str, Any]:
    try:
        item = memory.review(memory_id, payload.trust, payload.expected_content, payload.confirmation)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="Memory not found.")
    await manager.broadcast({"type": "memory_reviewed", "memory": item})
    return {"memory": item}


@router.post("/memories/{memory_id}/feedback")
async def feedback_memory(memory_id: str, payload: MemoryFeedbackPayload) -> dict[str, Any]:
    try:
        result = curator.feedback(memory_id, payload.signal, payload.expected_content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Memory not found.")
    await manager.broadcast({"type": "memory_feedback", "memory": result["memory"]})
    if result["proposal"]:
        await manager.broadcast({
            "type": "memory_curation_changed", "proposal": result["proposal"],
        })
    return result


@router.get("/memory/suppressions")
async def list_memory_suppressions() -> dict[str, Any]:
    return {
        "suppressions": memory.list_suppressions(500),
        "policy": "exact_normalized_text_blocks_future_saves",
        "note": "Allowing future saves does not trust or restore any existing quarantined row.",
    }


@router.post("/memory/suppressions/{content_hash}/allow")
async def allow_memory_suppression(content_hash: str, payload: MemorySuppressionPayload) -> dict[str, Any]:
    try:
        removed = memory.allow_suppression(content_hash, payload.expected_content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if removed is None:
        raise HTTPException(status_code=404, detail="Memory suppression not found.")
    await manager.broadcast({"type": "memory_suppressions_changed"})
    return {
        "allowed": removed,
        "note": "Future exact saves are allowed. Existing quarantined rows still require separate exact-text review.",
    }


@router.get("/memory/curation")
async def list_memory_curation() -> dict[str, Any]:
    items = curator.list()
    return {
        "proposals": items,
        "pending": db.query_one(
            "SELECT COUNT(*) AS count FROM memory_proposals WHERE status = 'pending'"
        )["count"],
        "policy": "local_suggestions_only",
    }


@router.post("/memory/curation/organize")
async def organize_memory() -> dict[str, Any]:
    try:
        created = curator.organize(limit=20)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    for proposal in created:
        await manager.broadcast({"type": "memory_curation_changed", "proposal": proposal})
    return {"proposals": created, "created": len(created), "applied": 0}


@router.post("/memory/curation/{proposal_id}/review")
async def review_memory_curation(proposal_id: str, payload: MemoryCurationReviewPayload) -> dict[str, Any]:
    try:
        proposal = curator.review(
            proposal_id, payload.approve, payload.expected_revision, payload.confirmation
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if proposal is None:
        raise HTTPException(status_code=404, detail="Memory curation proposal not found.")
    await manager.broadcast({"type": "memory_curation_changed", "proposal": proposal})
    await manager.broadcast({"type": "memory_changed", "proposal_id": proposal_id})
    return {"proposal": proposal}


@router.delete("/memories/{memory_id}")
async def delete_memory(memory_id: str) -> dict[str, Any]:
    if not memory.delete(memory_id):
        raise HTTPException(status_code=404, detail="Memory not found.")
    await manager.broadcast({"type": "memory_deleted", "memory_id": memory_id})
    return {"deleted": True, "id": memory_id}


@router.get("/knowledge/documents")
async def list_knowledge_documents() -> dict[str, Any]:
    rows = db.query(
        "SELECT source, COUNT(*) AS chunks, MIN(created_at) AS created_at, "
        "SUM(CASE WHEN trust = 'trusted' THEN 1 ELSE 0 END) AS trusted_chunks, "
        "SUM(CASE WHEN trust = 'untrusted' THEN 1 ELSE 0 END) AS quarantined_chunks "
        "FROM memories WHERE source LIKE 'doc:%' GROUP BY source ORDER BY created_at DESC"
    )
    documents = []
    for row in rows:
        parts = str(row["source"]).split(":", 2)
        if len(parts) == 3:
            chunk_rows = db.query(
                "SELECT id, content FROM memories WHERE source = ? ORDER BY id", (row["source"],)
            )
            revision = document_revision(
                parts[1], parts[2], [(chunk["id"], chunk["content"]) for chunk in chunk_rows]
            )
            documents.append({
                "id": parts[1],
                "filename": parts[2],
                "chunks": row["chunks"],
                "trusted_chunks": int(row["trusted_chunks"] or 0),
                "quarantined_chunks": int(row["quarantined_chunks"] or 0),
                "review_required": int(row["trusted_chunks"] or 0) != int(row["chunks"]),
                "created_at": row["created_at"],
                "revision": revision,
            })
    return {"documents": documents}


@router.get("/knowledge/documents/{document_id}")
async def get_knowledge_document(document_id: str) -> dict[str, Any]:
    if len(document_id) != 12 or any(char not in "0123456789abcdef" for char in document_id.lower()):
        raise HTTPException(status_code=400, detail="Invalid document ID.")
    rows = db.query(
        "SELECT id, source, content, trust, created_at FROM memories "
        "WHERE source LIKE ? ORDER BY id",
        (f"doc:{document_id}:%",),
    )
    if not rows:
        raise HTTPException(status_code=404, detail="Indexed document not found.")
    sources = {row["source"] for row in rows}
    if len(sources) != 1:
        raise HTTPException(status_code=400, detail="Indexed document metadata is inconsistent.")
    parts = str(rows[0]["source"]).split(":", 2)
    if len(parts) != 3:
        raise HTTPException(status_code=400, detail="Indexed document metadata is invalid.")
    filename = parts[2]
    revision = document_revision(
        document_id, filename, [(row["id"], row["content"]) for row in rows]
    )
    trusted = sum(row["trust"] == "trusted" for row in rows)
    return {"document": {
        "id": document_id,
        "filename": filename,
        "chunks": len(rows),
        "trusted_chunks": trusted,
        "quarantined_chunks": sum(row["trust"] == "untrusted" for row in rows),
        "review_required": trusted != len(rows),
        "created_at": min(row["created_at"] for row in rows),
        "revision": revision,
        "items": [
            {"id": row["id"], "content": row["content"], "trust": row["trust"]}
            for row in rows
        ],
    }}


@router.post("/knowledge/documents", status_code=201)
async def ingest_knowledge_document(payload: KnowledgeDocumentPayload) -> dict[str, Any]:
    # Only explicitly selected files are accepted; paths and original binaries
    # are never persisted. Binary formats are parsed locally from one bounded upload.
    filename = payload.filename.replace("\\", "/").split("/")[-1].strip()
    text_suffixes = {".txt", ".md", ".markdown", ".rst", ".csv", ".json"}
    binary_suffixes = {".pdf", ".docx", ".pptx"}
    suffix = Path(filename).suffix.lower()
    if suffix not in text_suffixes | binary_suffixes:
        raise HTTPException(status_code=415, detail="Choose TXT, Markdown, CSV, RST, JSON, PDF, DOCX, or PPTX.")
    if not filename or any(ord(char) < 32 for char in filename):
        raise HTTPException(status_code=400, detail="The selected filename is invalid.")
    if suffix in text_suffixes:
        if payload.text is None or payload.content_base64 is not None:
            raise HTTPException(status_code=400, detail="Send plain-text content for this file type.")
        text = payload.text.replace("\x00", "").strip()
    else:
        if payload.content_base64 is None or payload.text is not None:
            raise HTTPException(status_code=400, detail="Send this binary file as base64 content.")
        try:
            raw = base64.b64decode(payload.content_base64, validate=True)
        except (ValueError, base64.binascii.Error) as exc:
            raise HTTPException(status_code=400, detail="The file upload is not valid base64.") from exc
        if len(raw) > 5_000_000:
            raise HTTPException(status_code=413, detail="Binary documents are limited to 5 MB.")
        try:
            if suffix == ".pdf":
                with apply_configuration(
                    maximum_declared_stream_length=20_000_000,
                    array_based_stream_maximum_output_length=20_000_000,
                    jbig2_maximum_output_length=20_000_000,
                    lzw_maximum_output_length=20_000_000,
                    run_length_maximum_output_length=20_000_000,
                    zlib_maximum_output_length=20_000_000,
                    brotli_maximum_output_length=20_000_000,
                    image_maximum_buffer_size=20_000_000,
                    stream_decoding_work_maximum_length=40_000_000,
                ):
                    reader = PdfReader(
                        io.BytesIO(raw), strict=False, xref_stream_maximum_entries=100_000
                    )
                    if reader.is_encrypted:
                        raise HTTPException(status_code=415, detail="Password-protected PDFs are not indexed.")
                    if len(reader.pages) > 200:
                        raise HTTPException(status_code=413, detail="PDFs are limited to 200 pages.")
                    text = "\n\n".join(page.extract_text() or "" for page in reader.pages)
            else:
                with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                    infos = archive.infolist()
                    inflated_size = sum(info.file_size for info in infos)
                    suspicious_entries = any(
                        info.file_size > 10_000_000
                        or (
                            info.file_size > 100_000
                            and info.file_size / max(1, info.compress_size) > 250
                        )
                        for info in infos
                    )
                    if len(infos) > 2000 or inflated_size > 30_000_000 or suspicious_entries:
                        raise HTTPException(status_code=413, detail="This Office document has unsafe or excessive compressed content.")
                    names = set(archive.namelist())
                    main_part = "word/document.xml" if suffix == ".docx" else "ppt/presentation.xml"
                    if "[Content_Types].xml" not in names or main_part not in names:
                        raise HTTPException(status_code=400, detail=f"The selected file is not a valid {suffix[1:].upper()} document.")
                segments: list[str] = []
                if suffix == ".docx":
                    document = WordDocument(io.BytesIO(raw))
                    segments.extend(paragraph.text for paragraph in document.paragraphs if paragraph.text.strip())
                    for table in document.tables:
                        segments.extend(" | ".join(cell.text for cell in row.cells) for row in table.rows)
                else:
                    presentation = Presentation(io.BytesIO(raw))
                    if len(presentation.slides) > 200:
                        raise HTTPException(status_code=413, detail="Presentations are limited to 200 slides.")
                    for slide_index, slide in enumerate(presentation.slides, start=1):
                        slide_text = [shape.text for shape in slide.shapes if getattr(shape, "has_text_frame", False) and shape.text.strip()]
                        for shape in slide.shapes:
                            if getattr(shape, "has_table", False):
                                slide_text.extend(
                                    " | ".join(cell.text for cell in row.cells)
                                    for row in shape.table.rows
                                )
                        if slide_text:
                            segments.append(f"Slide {slide_index}: " + "\n".join(slide_text))
                text = "\n".join(segments)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Could not safely extract text from this document.") from exc
        if len(text) > 150_000:
            raise HTTPException(status_code=413, detail="Extracted document text is limited to 150,000 characters.")
        text = text.replace("\x00", "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="The selected document contains no readable text.")
    safe_name = "".join(char for char in filename if char.isalnum() or char in " ._-()").strip()[:48] or "document.txt"
    document_id = uuid.uuid4().hex[:12]
    source = f"doc:{document_id}:{safe_name}"
    # Bound chunk count and overlap. Paragraph boundaries are preferred; each
    # chunk remains small enough for reliable FTS search and model context.
    limit = 1800
    chunks: list[str] = []
    remaining = text
    while remaining and len(chunks) < 100:
        if len(remaining) <= limit:
            piece, remaining = remaining, ""
        else:
            boundary = remaining.rfind("\n\n", 0, limit)
            if boundary < limit // 2:
                boundary = remaining.rfind(" ", 0, limit)
            if boundary < limit // 2:
                boundary = limit
            piece = remaining[:boundary].strip()
            remaining = remaining[max(0, boundary - 160):].strip()
        if piece:
            chunks.append(piece)
    if remaining:
        raise HTTPException(status_code=413, detail="This document is too large to index in one pass (maximum 100 chunks).")
    saved: list[dict[str, Any]] = []
    try:
        for index, chunk in enumerate(chunks):
            saved.append(memory.add(
                f"Document: {safe_name} (chunk {index + 1}/{len(chunks)})\n{chunk}",
                tags=["document", f"docid-{document_id}"],
                source=source,
                trust="auto",
            ))
    except Exception:
        # Roll back a partial ingest if the memory index fails mid-document.
        for item in saved:
            memory.delete(item["id"])
        raise
    event = db.add_event("document_indexed", f"Document indexed · {safe_name}", f"{len(saved)} local text chunks; no original file retained.")
    await manager.broadcast({"type": "knowledge_changed", "document_id": document_id})
    await manager.broadcast({"type": "activity", "event": event})
    revision = document_revision(
        document_id, safe_name, [(item["id"], item["content"]) for item in saved]
    )
    trusted = sum(item["trust"] == "trusted" for item in saved)
    return {"document": {
        "id": document_id, "filename": safe_name, "chunks": len(saved),
        "trusted_chunks": trusted,
        "quarantined_chunks": sum(item["trust"] == "untrusted" for item in saved),
        "review_required": trusted != len(saved),
        "created_at": saved[0]["created_at"], "revision": revision,
    }}


@router.post("/knowledge/documents/{document_id}/review")
async def review_knowledge_document(document_id: str, payload: DocumentReviewPayload) -> dict[str, Any]:
    if len(document_id) != 12 or any(char not in "0123456789abcdef" for char in document_id.lower()):
        raise HTTPException(status_code=400, detail="Invalid document ID.")
    try:
        reviewed = memory.review_document(
            document_id, payload.filename, payload.chunks, payload.revision, payload.confirmation
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not reviewed:
        raise HTTPException(status_code=404, detail="Indexed document not found or its filename changed.")
    await manager.broadcast({"type": "knowledge_reviewed", "document_id": document_id, "chunks": reviewed})
    return {"reviewed": True, "chunks": reviewed, "recall_policy": "trusted_only"}


@router.delete("/knowledge/documents/{document_id}")
async def delete_knowledge_document(document_id: str) -> dict[str, Any]:
    if len(document_id) != 12 or any(char not in "0123456789abcdef" for char in document_id.lower()):
        raise HTTPException(status_code=400, detail="Invalid document ID.")
    rows = db.query("SELECT id FROM memories WHERE source LIKE ?", (f"doc:{document_id}:%",))
    if not rows:
        raise HTTPException(status_code=404, detail="Indexed document not found.")
    for row in rows:
        memory.delete(row["id"])
    await manager.broadcast({"type": "knowledge_changed", "document_id": document_id})
    return {"deleted": True, "chunks": len(rows)}


@router.get("/memory/graph")
async def memory_graph(limit: int = Query(default=60, ge=1, le=100)) -> dict[str, Any]:
    return memory.graph(limit)


@router.get("/proposals")
async def list_proposals() -> dict[str, Any]:
    return {
        "proposals": proposals.list(),
        "counts": proposals.counts(),
        "capabilities": tools.capabilities(),
    }


@router.post("/proposals", status_code=201)
async def create_proposal(payload: ProposalPayload) -> dict[str, Any]:
    try:
        proposal = proposals.create(
            payload.name,
            payload.description,
            payload.instructions,
            payload.allowed_tools,
            source="manual",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    event = db.add_event("proposal_created", f"Proposal drafted · {proposal['name']}", "Pending review; not active.")
    await manager.broadcast({"type": "proposal_created", "proposal": proposal})
    await manager.broadcast({"type": "activity", "event": event})
    return {"proposal": proposal}


@router.post("/proposals/{proposal_id}/revisions", status_code=201)
async def revise_proposal(proposal_id: str, payload: ProposalRevisionPayload) -> dict[str, Any]:
    try:
        proposal = proposals.revise(
            proposal_id,
            expected_version=payload.expected_version,
            expected_head_version=payload.expected_head_version,
            name=payload.name,
            description=payload.description,
            instructions=payload.instructions,
            allowed_tools=payload.allowed_tools,
            source="manual",
        )
    except ProposalConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    event = db.add_event(
        "proposal_revised",
        f"Skill revision drafted · {proposal['name']} v{proposal['version']}",
        "Pending review; the currently approved version remains unchanged.",
    )
    await manager.broadcast({"type": "proposal_created", "proposal": proposal})
    await manager.broadcast({"type": "activity", "event": event})
    return {"proposal": proposal}


@router.post("/proposals/{proposal_id}/review")
async def review_proposal(proposal_id: str, payload: ReviewPayload) -> dict[str, Any]:
    try:
        proposal = proposals.review(proposal_id, payload.approve, payload.expected_version)
    except ProposalConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    title = f"Skill activated · {proposal['name']} v{proposal['version']}" if payload.approve else f"Proposal rejected · {proposal['name']} v{proposal['version']}"
    event = db.add_event("proposal_reviewed", title, "Hot-loaded into the tool registry; the prior version is retained as superseded." if payload.approve else "No capability was activated; any prior active version remains unchanged.")
    await manager.broadcast({"type": "proposal_reviewed", "proposal": proposal})
    await manager.broadcast({"type": "activity", "event": event})
    return {"proposal": proposal}


@router.post("/proposals/{proposal_id}/archive")
async def archive_proposal(
    proposal_id: str,
    payload: ProposalArchivePayload | None = Body(default=None),
) -> dict[str, Any]:
    try:
        proposal = proposals.archive(proposal_id, payload.expected_version if payload else None)
    except ProposalConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    event = db.add_event("proposal_reviewed", f"Skill archived · {proposal['name']} v{proposal['version']}", "The selected revision was removed from the active registry if it was live; history is retained.")
    await manager.broadcast({"type": "proposal_reviewed", "proposal": proposal})
    await manager.broadcast({"type": "activity", "event": event})
    return {"proposal": proposal}


@router.get("/capabilities")
async def capabilities() -> dict[str, Any]:
    return {"capabilities": tools.capabilities()}


@router.get("/mcp/servers")
async def mcp_servers() -> dict[str, Any]:
    return {
        "servers": mcp_service.list_servers(),
        "policy": "Disabled by default. No startup network/process activity; every external tool call requires exact-plan approval.",
        "supported_protocol_versions": ["2025-03-26", "2025-06-18", "2025-11-25"],
    }


@router.post("/mcp/servers", status_code=201)
async def create_mcp_server(payload: MCPServerPayload) -> dict[str, Any]:
    server = mcp_service.create_server(
        name=payload.name,
        transport=payload.transport,
        url=payload.url,
        command=payload.command,
        args=payload.args,
        token=payload.token,
        allow_private_network=payload.allow_private_network,
        confirmation=payload.confirmation,
    )
    await manager.broadcast({"type": "mcp_changed", "server": server})
    return {"server": server}


@router.put("/mcp/servers/{server_id}")
async def update_mcp_server(server_id: str, payload: MCPServerUpdatePayload) -> dict[str, Any]:
    changes = payload.model_dump(exclude_unset=True)
    expected_revision = changes.pop("expected_revision")
    if set(changes) <= {"confirmation"}:
        raise HTTPException(status_code=400, detail="An MCP update needs at least one configuration change.")
    server = await mcp_service.update_server(server_id, expected_revision, changes)
    await manager.broadcast({"type": "mcp_changed", "server": server})
    return {"server": server}


@router.post("/mcp/servers/{server_id}/enable")
async def enable_mcp_server(server_id: str, payload: MCPServerEnablePayload) -> dict[str, Any]:
    server = await mcp_service.set_enabled(
        server_id, payload.enabled, payload.expected_revision, payload.confirmation,
    )
    await manager.broadcast({"type": "mcp_changed", "server": server})
    return {"server": server}


@router.post("/mcp/servers/{server_id}/connect")
async def connect_mcp_server(server_id: str, payload: MCPServerConnectPayload) -> dict[str, Any]:
    server = await mcp_service.connect(server_id, payload.expected_revision, payload.confirmation)
    await manager.broadcast({"type": "mcp_changed", "server": server})
    return {"server": server}


@router.post("/mcp/servers/{server_id}/tools")
async def set_mcp_tool_policy(server_id: str, payload: MCPToolPolicyPayload) -> dict[str, Any]:
    server = await mcp_service.set_tool_enabled(
        server_id,
        payload.remote_name,
        payload.enabled,
        payload.expected_revision,
        payload.expected_tool_revision,
        payload.confirmation,
    )
    await manager.broadcast({"type": "mcp_changed", "server": server})
    return {"server": server}


@router.delete("/mcp/servers/{server_id}")
async def delete_mcp_server(server_id: str, payload: MCPServerDeletePayload) -> dict[str, Any]:
    await mcp_service.delete_server(server_id, payload.expected_revision, payload.confirmation)
    await manager.broadcast({"type": "mcp_changed", "server_id": server_id, "deleted": True})
    return {"deleted": True, "id": server_id}


@router.get("/mcp/audit")
async def mcp_audit(
    server_id: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10_000),
) -> dict[str, Any]:
    return mcp_service.list_audit(server_id, limit=limit, offset=offset)


@router.get("/events")
async def events(limit: int = Query(default=40, ge=1, le=200)) -> dict[str, Any]:
    # Run-history journals have a separate metadata-only read model. Keep them
    # out of the live/general activity feed rather than doubling every event.
    rows = db.query(
        "SELECT * FROM events WHERE type != 'run_journal' ORDER BY id DESC LIMIT ?",
        (limit,),
    )
    return {"events": [event_row(row) for row in rows]}


@router.get("/stats")
async def stats() -> dict[str, Any]:
    settings = db.get_settings()
    run_rows = db.query("SELECT status, COUNT(*) AS count FROM runs GROUP BY status")
    session_count = db.query_one("SELECT COUNT(*) AS count FROM sessions")["count"]
    return {
        "memory": memory.stats(),
        "proposals": proposals.counts(),
        "capabilities": len(tools.capabilities()),
        "sessions": session_count,
        "runs": {row["status"]: row["count"] for row in run_rows},
        "active_provider": settings.get("active_provider"),
    }


@router.get("/desktop/status")
async def desktop_status(request: Request) -> dict[str, Any]:
    return desktop.status(native_requested(request))


@router.patch("/desktop/features")
async def toggle_desktop_feature(payload: DesktopTogglePayload, request: Request) -> dict[str, Any]:
    try:
        feature = desktop.set_enabled(
            payload.feature_id, payload.enabled, native_requested(request), payload.confirmation,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    await manager.broadcast({"type": "desktop_changed", "feature": feature})
    return {"feature": feature}


def require_desktop_feature(feature_id: str, native_shell: bool) -> None:
    if not desktop.is_enabled(feature_id, native_shell):
        raise HTTPException(status_code=403, detail=f"Enable '{feature_id}' in Desktop before using it.")


def require_pilot_generation(request: Request) -> int:
    try:
        return desktop.pilot_generation(native_requested(request))
    except PilotError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


def require_pilot_execution_generation(request: Request) -> int:
    try:
        return desktop.pilot_execution_generation(native_requested(request))
    except PilotError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/desktop/pilot/windows")
async def pilot_windows(request: Request) -> dict[str, Any]:
    generation = require_pilot_generation(request)
    try:
        return await asyncio.to_thread(desktop.pilot.list_windows, generation)
    except PilotError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/desktop/pilot/inspect")
async def pilot_inspect(payload: PilotInspectPayload, request: Request) -> dict[str, Any]:
    generation = require_pilot_generation(request)
    try:
        return await asyncio.to_thread(
            desktop.pilot.inspect_window,
            handle=payload.handle,
            title=payload.title,
            include_text=payload.include_text,
            generation=generation,
        )
    except PilotError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/desktop/pilot/plan")
async def pilot_plan(payload: PilotPlanPayload, request: Request) -> dict[str, Any]:
    generation = require_pilot_generation(request)
    try:
        return await asyncio.to_thread(
            desktop.pilot.plan,
            snapshot_id=payload.snapshot_id,
            plan_text=payload.plan,
            generation=generation,
        )
    except PilotError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/desktop/pilot/execute")
async def pilot_execute(payload: PilotExecutePayload, request: Request) -> dict[str, Any]:
    generation = require_pilot_execution_generation(request)
    try:
        return await asyncio.to_thread(
            desktop.pilot_executions.create,
            snapshot_id=payload.snapshot_id,
            plan_text=payload.plan,
            plan_digest=payload.plan_digest,
            mode=payload.mode,
            confirmation=payload.confirmation,
            generation=generation,
        )
    except PilotError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/desktop/pilot/approve")
async def pilot_approve(payload: PilotApprovePayload, request: Request) -> dict[str, Any]:
    generation = require_pilot_execution_generation(request)
    try:
        return await asyncio.to_thread(
            desktop.pilot_executions.approve,
            execution_id=payload.execution_id,
            action_index=payload.action_index,
            action_digest=payload.action_digest,
            generation=generation,
        )
    except PilotError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.get("/desktop/pilot/actions")
async def pilot_actions(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=5000),
    execution_id: str | None = Query(default=None, min_length=16, max_length=16, pattern=r"^[0-9a-f]{16}$"),
) -> dict[str, Any]:
    # Audit metadata remains readable after Stop/opt-out; this route never arms
    # inspection or execution and returns only explicit redacted columns.
    try:
        return await asyncio.to_thread(
            desktop.pilot_executions.actions,
            limit=limit,
            offset=offset,
            execution_id=execution_id,
        )
    except PilotError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/desktop/pilot/stop")
async def pilot_stop() -> dict[str, Any]:
    # Stop remains available after opt-out and persists the opt-out so pending
    # or future requests cannot continue without explicit reapproval.
    return await asyncio.to_thread(desktop.stop_pilot)


@router.get("/desktop/system")
async def desktop_system(request: Request, include_processes: bool = False) -> dict[str, Any]:
    native_shell = native_requested(request)
    include_window = desktop.is_enabled("system-monitor", native_shell)
    result = await asyncio.to_thread(snapshot, include_active_window=include_window)
    if include_processes:
        result["processes"] = await asyncio.to_thread(processes)
    return result


@router.get("/desktop/network-inventory")
async def desktop_network_inventory(request: Request, include_connections: bool = False) -> dict[str, Any]:
    require_desktop_feature("network-auditor", native_requested(request))
    # Explicit user request only. The implementation observes local OS tables;
    # it never sends packets, performs DNS lookups, or scans remote targets.
    return await asyncio.to_thread(network_inventory, include_connections=include_connections)


@router.get("/desktop/git-inspection")
async def desktop_git_inspection() -> dict[str, Any]:
    # Check saved consent without allowing the generic availability gate to
    # hide the inspector's specific unavailable/not-a-repository response.
    if not desktop.git_inspection_opted_in():
        raise HTTPException(status_code=403, detail="Enable 'git-sentinel' in Desktop before using it.")
    # The fixed-root inspector accepts no path or command from the client and
    # returns metadata only. Every report requires a separate explicit request.
    try:
        report = await asyncio.to_thread(desktop.git.inspect)
        if not desktop.git_inspection_opted_in():
            raise HTTPException(status_code=403, detail="Enable 'git-sentinel' in Desktop before using it.")
        return report
    except GitInspectionError as exc:
        if exc.kind == "unavailable":
            desktop.revoke_git_inspection()
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/desktop/open-app")
async def launch_desktop_app(payload: AppLaunchPayload, request: Request) -> dict[str, Any]:
    native_shell = native_requested(request)
    require_desktop_feature("open-app", native_shell)
    try:
        result = await asyncio.to_thread(open_application, payload.alias)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.add_event("app_launched", f"Application launched · {payload.alias}", f"PID {result['pid']}")
    return result


@router.post("/desktop/weather")
async def desktop_weather(payload: WeatherPayload, request: Request) -> dict[str, Any]:
    require_desktop_feature("weather-report", native_requested(request))
    try:
        result = await forecast(payload.location)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="The weather service is unavailable. Check your connection and try again.") from exc
    return {"weather": result}


@router.get("/desktop/reminders")
async def list_desktop_reminders() -> dict[str, Any]:
    return {"reminders": reminders.list()}


@router.get("/desktop/reminders/due")
async def list_due_desktop_reminders() -> dict[str, Any]:
    # HTTP recovery complements WebSocket retries after a restart or reconnect.
    return {"reminders": reminders.due(), "delivery": "persistent_until_acknowledged"}


@router.post("/desktop/reminders", status_code=201)
async def create_desktop_reminder(payload: ReminderPayload, request: Request) -> dict[str, Any]:
    require_desktop_feature("reminder", native_requested(request))
    try:
        item = reminders.create(
            payload.title,
            payload.due_at,
            payload.kind,
            payload.recurrence.model_dump(exclude_unset=True) if payload.recurrence else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await manager.broadcast({"type": "reminders_changed", "reminder": item})
    return {"reminder": item}


@router.patch("/desktop/reminders/{reminder_id}")
async def edit_desktop_reminder(reminder_id: str, payload: ReminderEditPayload, request: Request) -> dict[str, Any]:
    existing = reminders.get(reminder_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Reminder not found.")
    require_desktop_feature("quick-timer" if existing["kind"] == "timer" else "reminder", native_requested(request))
    try:
        item = reminders.edit(
            reminder_id,
            payload.title,
            payload.due_at,
            payload.recurrence.model_dump(exclude_unset=True) if payload.recurrence else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=409, detail="Only scheduled or due reminders can be edited.")
    await manager.broadcast({"type": "reminders_changed", "reminder": item})
    return {"reminder": item}


@router.post("/desktop/reminders/{reminder_id}/snooze")
async def snooze_desktop_reminder(reminder_id: str, payload: ReminderSnoozePayload, request: Request) -> dict[str, Any]:
    existing = reminders.get(reminder_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Reminder not found.")
    require_desktop_feature("quick-timer" if existing["kind"] == "timer" else "reminder", native_requested(request))
    try:
        item = reminders.snooze(reminder_id, payload.minutes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=409, detail="Only scheduled or due reminders can be snoozed.")
    await manager.broadcast({"type": "reminders_changed", "reminder": item})
    return {"reminder": item}


@router.post("/desktop/reminders/{reminder_id}/delivered")
async def acknowledge_desktop_reminder(reminder_id: str) -> dict[str, Any]:
    # Acknowledgment remains available even if the feature was disabled after
    # the item became due, so a connected client can always drain the outbox.
    if reminders.get(reminder_id) is None:
        raise HTTPException(status_code=404, detail="Reminder not found.")
    try:
        item = reminders.acknowledge(reminder_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=f"Reminder recurrence is invalid; edit or cancel it: {exc}") from exc
    if item is None:
        raise HTTPException(status_code=409, detail="Reminder is not awaiting delivery acknowledgment.")
    await manager.broadcast({"type": "reminders_changed", "reminder": item})
    return {"reminder": item}


@router.post("/desktop/timers", status_code=201)
async def create_desktop_timer(payload: TimerPayload, request: Request) -> dict[str, Any]:
    require_desktop_feature("quick-timer", native_requested(request))
    try:
        item = reminders.timer(payload.seconds, payload.label)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await manager.broadcast({"type": "reminders_changed", "reminder": item})
    return {"reminder": item}


@router.delete("/desktop/reminders/{reminder_id}")
async def cancel_desktop_reminder(reminder_id: str) -> dict[str, Any]:
    if not reminders.cancel(reminder_id):
        raise HTTPException(status_code=404, detail="Scheduled or due reminder not found.")
    item = reminders.get(reminder_id)
    await manager.broadcast({"type": "reminders_changed", "reminder": item})
    return {"cancelled": True, "id": reminder_id, "reminder": item}


@router.get("/settings")
async def get_settings() -> dict[str, Any]:
    return {"settings": db.get_settings()}


@router.patch("/settings")
async def update_settings(values: dict[str, Any] = Body(...)) -> dict[str, Any]:
    unknown = set(values) - BOOLEAN_SETTINGS - STRING_SETTINGS - INTEGER_SETTINGS - FLOAT_SETTINGS - LIST_SETTINGS
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown settings: {', '.join(sorted(unknown))}")
    for key in FLOAT_SETTINGS & set(values):
        value = values[key]
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise HTTPException(status_code=400, detail=f"{key} must be a finite number.")
        try:
            number = float(value)
        except (OverflowError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"{key} must be a finite number.") from exc
        if not math.isfinite(number):
            raise HTTPException(status_code=400, detail=f"{key} must be a finite number.")
        lower, upper = (0.5, 2.0) if key == "voice_reply_rate" else (0.0, 2.0)
        if not lower <= number <= upper:
            raise HTTPException(status_code=400, detail=f"{key} must be between {lower} and {upper}.")
        values[key] = number
    for key in INTEGER_SETTINGS & set(values):
        value = values[key]
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 3650:
            raise HTTPException(status_code=400, detail=f"{key} must be 0 or between 1 and 3650 days.")
    for key in BOOLEAN_SETTINGS & set(values):
        if not isinstance(values[key], bool):
            raise HTTPException(status_code=400, detail=f"{key} must be true or false.")
    for key in STRING_SETTINGS & set(values):
        if not isinstance(values[key], str):
            raise HTTPException(status_code=400, detail=f"{key} must be a string.")
        values[key] = values[key].strip()
    for key in ("assistant_name", "user_name"):
        if key in values and not 1 <= len(values[key]) <= 60:
            raise HTTPException(status_code=400, detail=f"{key} must contain 1–60 characters.")
    if "persona" in values and len(values["persona"]) > 1200:
        raise HTTPException(status_code=400, detail="Persona is limited to 1,200 characters.")
    if "voice_input_language" in values and (len(values["voice_input_language"]) > 35 or not re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*", values["voice_input_language"])):
        raise HTTPException(status_code=400, detail="Voice input language must be a BCP-47 tag such as en-US.")
    if "voice_reply_voice" in values and len(values["voice_reply_voice"]) > 500:
        raise HTTPException(status_code=400, detail="Voice identifier is limited to 500 characters.")
    if "timezone" in values:
        try:
            ZoneInfo(values["timezone"])
        except ZoneInfoNotFoundError as exc:
            raise HTTPException(status_code=400, detail="Unknown IANA timezone.") from exc
    if "tool_approval_mode" in values and values["tool_approval_mode"] not in {"automatic", "plan_first"}:
        raise HTTPException(status_code=400, detail="Tool approval mode must be 'automatic' or 'plan_first'.")
    if "tool_approval_required" in values:
        required = values["tool_approval_required"]
        if (
            not isinstance(required, list)
            or len(required) > 32
            or any(not isinstance(name, str) or not name for name in required)
        ):
            raise HTTPException(status_code=400, detail="Tool approval required must be a list of at most 32 tool names.")
        if len(set(required)) != len(required):
            raise HTTPException(status_code=400, detail="Tool approval required cannot contain duplicate tools.")
        known_names = {item["name"] for item in tools.capabilities()}
        known_names.update(row["name"] for row in db.query("SELECT name FROM proposals"))
        unknown_names = sorted(set(required) - known_names)
        if unknown_names:
            raise HTTPException(status_code=400, detail=f"Unknown tools in approval policy: {', '.join(unknown_names)}")
        values["tool_approval_required"] = sorted(required)
    if "active_provider" in values:
        selected = values["active_provider"]
        if selected != "demo" and not db.query_one("SELECT id FROM providers WHERE id = ?", (selected,)):
            raise HTTPException(status_code=400, detail="Selected provider does not exist.")
    updated = db.set_settings(values)
    removed = data_lifecycle.apply_retention() if RETENTION_SETTING_KEYS & set(values) else {"sessions": 0, "memories": 0}
    await manager.broadcast({"type": "settings_changed", "settings": updated})
    if any(removed.values()):
        await manager.broadcast({"type": "data_retention", "removed": removed})
    return {"settings": updated, "retention_removed": removed}


@router.post("/data/clear")
async def clear_local_data(payload: DataClearPayload) -> dict[str, Any]:
    try:
        DataLifecycle.validate_clear(payload.scope, payload.confirmation)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # Stop writers only after confirmation; otherwise a cancelled run or tool
    # could recreate data immediately after the user confirmed its removal.
    desktop.revoke_pilot()
    tasks = list(runtime.active_tasks.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    if payload.scope in {"mcp", "all"}:
        # Revoke live registry bindings and close children/clients before their
        # persisted configuration and encryption key material are removed.
        await mcp_service.reset()
    try:
        result = data_lifecycle.clear(payload.scope, payload.confirmation)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if payload.scope == "all":
        tools.deactivate_all_dynamic()
    result["credential_key_rotated"] = False
    if payload.scope in {"providers", "all"}:
        try:
            result["credential_key_rotated"] = vault.rotate_local_key()
        except OSError:
            result["warning"] = (
                "Saved credentials were removed, but the local key file could not be rotated. "
                "Protect or remove the old key file manually before adding new credentials."
            )
    result["mcp_credential_key_rotated"] = False
    if payload.scope in {"mcp", "all"}:
        try:
            result["mcp_credential_key_rotated"] = mcp_vault.rotate_local_key()
        except OSError:
            result["warning"] = (
                "MCP credentials were removed, but the separate MCP key file could not be rotated. "
                "Protect or remove the old MCP key file manually."
            )
    if payload.scope in {"providers", "mcp", "all"} and "warning" not in result:
        if payload.scope in {"providers", "all"} and not result["credential_key_rotated"]:
            result["note"] = "An externally managed ULTRON_MASTER_KEY was not changed."
        elif payload.scope == "mcp" and not result["mcp_credential_key_rotated"]:
            result["note"] = "An externally managed ULTRON_MASTER_KEY was not changed."
    await manager.broadcast({"type": "data_cleared", "scope": payload.scope, "removed": result["removed"]})
    return result


@router.get("/export")
async def export_data() -> dict[str, Any]:
    sessions = [dict(row) for row in db.query("SELECT * FROM sessions ORDER BY created_at")]
    messages = [message_row(row) for row in db.query("SELECT * FROM messages ORDER BY rowid")]
    return {
        "product": "ULTRON ONE",
        "schema_version": SCHEMA_VERSION,
        "version": __version__,
        "exported_at": utc_now(),
        "sessions": sessions,
        "messages": messages,
        "memories": memory.list(500),
        "memory_suppressions": memory.list_suppressions(500),
        "memory_curation": curator.list(200),
        "proposals": proposals.list(),
        "settings": {
            key: value for key, value in db.get_settings().items()
            if key not in provider_policy.ROUTING_SETTINGS
            and key not in {"tool_approval_mode", "tool_approval_required"}
        },
        "providers": [
            {
                key: value
                for key, value in public_provider_row(row, "").items()
                if key not in {"active", "local_only"}
            }
            for row in db.query("SELECT * FROM providers ORDER BY created_at")
        ],
        "note": "Provider and MCP API keys, both credential encryption keys, MCP endpoints/command lines/discovery caches/audit, local routing/failover policy, global/per-tool approval automation, graph edges, desktop feature switches, and Pilot action logs are intentionally excluded and remain local-only. Memory trust, feedback, and curation history are never restored. Exact-text suppression restrictions are portable so a backup cannot silently re-enable forgotten saves.",
    }


@router.post("/import")
async def import_data(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Merge a versioned export safely; never restores secrets or executable history."""
    try:
        encoded_size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Import file is not valid JSON data.") from exc
    if encoded_size > 8_000_000:
        raise HTTPException(status_code=413, detail="Import files are limited to 8 MB.")
    if payload.get("product") != "ULTRON ONE" or payload.get("schema_version", 1) not in set(range(1, SCHEMA_VERSION + 1)):
        raise HTTPException(status_code=400, detail="Unsupported Ultron One export format or schema version.")

    sessions_in = payload.get("sessions", [])
    messages_in = payload.get("messages", [])
    memories_in = payload.get("memories", [])
    memory_suppressions_in = payload.get("memory_suppressions", [])
    memory_curation_in = payload.get("memory_curation", [])
    memory_edges_in = payload.get("memory_edges", [])
    proposals_in = payload.get("proposals", [])
    if not all(isinstance(items, list) for items in (sessions_in, messages_in, memories_in, memory_suppressions_in, memory_curation_in, memory_edges_in, proposals_in)):
        raise HTTPException(status_code=400, detail="Export collections must be JSON arrays.")
    if len(sessions_in) > 500 or len(messages_in) > 10_000 or len(memories_in) > 2_000 or len(memory_suppressions_in) > 500 or len(memory_curation_in) > 200 or len(memory_edges_in) > 500 or len(proposals_in) > 200:
        raise HTTPException(status_code=413, detail="Export exceeds import limits (500 sessions, 10,000 messages, 2,000 memories, 500 suppressions, 200 curation records, 500 graph edges, 200 skills).")

    # Validate the entire package before writing anything. Imported message/tool
    # traces are not replayed: only plain user/assistant text is restored.
    try:
        session_entries: list[tuple[str, str]] = []
        session_map: dict[str, str] = {}
        for item in sessions_in:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                raise ValueError("Each session must have an ID and title.")
            old_id = item["id"]
            if old_id in session_map or len(old_id) > 100:
                raise ValueError("Session IDs must be unique and under 100 characters.")
            title = str(item.get("title") or "Imported conversation").strip()[:120] or "Imported conversation"
            session_map[old_id] = uuid.uuid4().hex
            session_entries.append((session_map[old_id], title))

        clean_messages: list[tuple[str, str, str]] = []
        skipped_messages = 0
        for item in messages_in:
            if not isinstance(item, dict):
                raise ValueError("Messages must be JSON objects.")
            role = item.get("role")
            old_session_id = item.get("session_id")
            content = item.get("content", "")
            if role not in {"user", "assistant"}:
                skipped_messages += 1
                continue
            if old_session_id not in session_map:
                skipped_messages += 1
                continue
            if not isinstance(content, str) or len(content) > 30_000:
                raise ValueError("Imported message text must be at most 30,000 characters.")
            if content.strip():
                clean_messages.append((session_map[old_session_id], role, content))

        clean_memories: list[tuple[str, list[str]]] = []
        for item in memories_in:
            if not isinstance(item, dict) or not isinstance(item.get("content"), str) or len(item["content"]) > 20_000:
                raise ValueError("Each memory must contain up to 20,000 characters of text.")
            tags = item.get("tags", [])
            if not isinstance(tags, list) or len(tags) > 8 or any(not isinstance(tag, str) for tag in tags):
                raise ValueError("Memory tags must be a list of at most eight strings.")
            clean_memories.append((item["content"], tags))

        clean_suppressions: list[tuple[str, str]] = []
        seen_suppressions: set[str] = set()
        for item in memory_suppressions_in:
            if not isinstance(item, dict) or not isinstance(item.get("content"), str):
                raise ValueError("Each memory suppression must contain text and a content hash.")
            content = item["content"].strip()
            if not content or len(content) > 20_000:
                raise ValueError("Suppression text must contain up to 20,000 characters.")
            content_hash = memory_content_hash(content)
            if item.get("content_hash") != content_hash:
                raise ValueError("Memory suppression content hash does not match its text.")
            if content_hash not in seen_suppressions:
                seen_suppressions.add(content_hash)
                clean_suppressions.append((content_hash, content))

        clean_proposals: list[dict[str, Any]] = []
        imported_names: set[str] = set()
        for item in proposals_in:
            if not isinstance(item, dict):
                raise ValueError("Skill proposals must be JSON objects.")
            clean = validate_proposal(
                str(item.get("name") or ""), str(item.get("description") or ""),
                str(item.get("instructions") or ""), item.get("allowed_tools", []),
            )
            if clean["name"] in imported_names:
                continue
            imported_names.add(clean["name"])
            clean_proposals.append(clean)

        incoming_settings = payload.get("settings", {})
        if not isinstance(incoming_settings, dict):
            raise ValueError("Settings must be a JSON object.")
        safe_settings: dict[str, Any] = {}
        # Automation and failover are local user choices, not portable data.
        # In particular, an import must not silently enable post-run organizing.
        for key in BOOLEAN_SETTINGS - {"provider_failover", "memory_curation"}:
            if key in incoming_settings and isinstance(incoming_settings[key], bool):
                safe_settings[key] = incoming_settings[key]
        for key in {"assistant_name", "user_name", "persona", "timezone"}:
            value = incoming_settings.get(key)
            if isinstance(value, str):
                value = value.strip()
                if len(value) <= (1200 if key == "persona" else 60) and value:
                    safe_settings[key] = value
        if "timezone" in safe_settings:
            ZoneInfo(safe_settings["timezone"])
    except (ValueError, TypeError, ZoneInfoNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=f"Export validation failed: {exc}") from exc

    created_sessions: list[str] = []
    created_memories: list[str] = []
    created_proposals: list[str] = []
    created_suppressions: list[str] = []
    suppressed_memories = 0
    known_suppression_hashes = {content_hash for content_hash, _ in clean_suppressions}
    known_suppression_hashes.update(
        row["content_hash"] for row in db.query("SELECT content_hash FROM memory_suppressions")
    )
    try:
        now = utc_now()
        for session_id, title in session_entries:
            db.execute("INSERT INTO sessions(id, title, created_at, updated_at) VALUES (?, ?, ?, ?)", (session_id, title, now, now))
            created_sessions.append(session_id)
        for session_id, role, content in clean_messages:
            runtime._store_message(session_id, role, content, metadata={"imported": True})
        for content, tags in clean_memories:
            # Imports are data, not proof of user review. Preserve their text
            # for inspection but require explicit trust before model recall.
            if memory_content_hash(content) in known_suppression_hashes:
                suppressed_memories += 1
                continue
            try:
                item = memory.add(content, tags, source="import", trust="auto")
            except MemorySuppressedError:
                suppressed_memories += 1
                continue
            created_memories.append(item["id"])
        imported_skills = 0
        for item in clean_proposals:
            try:
                proposal = proposals.create(item["name"], item["description"], item["instructions"], item["allowed_tools"], source="manual")
            except ValueError as exc:
                if "already exists" in str(exc):
                    continue
                raise
            created_proposals.append(proposal["id"])
            imported_skills += 1
        if safe_settings:
            db.set_settings(safe_settings)
        if clean_suppressions:
            # Apply restrictions last in one atomic store transaction. Matching
            # existing rows are quarantined; no imported trust is restored.
            created_suppressions = memory.restore_suppressions(clean_suppressions)
    except Exception as exc:
        for proposal_id in created_proposals:
            db.execute("DELETE FROM proposals WHERE id = ?", (proposal_id,))
        for memory_id in created_memories:
            memory.delete(memory_id)
        for session_id in created_sessions:
            db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        for content_hash in created_suppressions:
            db.execute("DELETE FROM memory_suppressions WHERE content_hash = ?", (content_hash,))
        if isinstance(exc, (ValueError, TypeError)):
            raise HTTPException(status_code=400, detail=f"Import was rolled back: {exc}") from exc
        raise

    imported = {"sessions": len(created_sessions), "messages": len(clean_messages), "memories": len(created_memories), "skills_pending_review": imported_skills, "messages_skipped": skipped_messages}
    if clean_suppressions:
        imported["suppressions_restored"] = len(created_suppressions)
        imported["suppressions_already_present"] = len(clean_suppressions) - len(created_suppressions)
    if suppressed_memories:
        imported["memories_suppressed"] = suppressed_memories
    if memory_curation_in:
        imported["memory_curation_skipped"] = len(memory_curation_in)
    if memory_edges_in:
        imported["memory_edges_skipped"] = len(memory_edges_in)
    event = db.add_event("data_imported", "Local data imported", json.dumps(imported))
    await manager.broadcast({"type": "data_imported", "counts": imported})
    await manager.broadcast({"type": "activity", "event": event})
    return {"imported": imported, "note": "Provider configurations, API keys, tool traces, Pilot action logs, desktop feature switches, active skill status, memory trust, feedback, curation history, graph edges, and the automatic-organizer setting were not imported. Exact-text suppression restrictions were restored and matching memories skipped. Other memories and skills were added as pending review; only fresh non-traversable lexical candidates may be computed locally."}


app.include_router(router)


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    host = websocket.headers.get("Host", "")
    origin = websocket.headers.get("Origin", "")
    if not host_allowed(host, ALLOWED_HOSTS) or not origin_allowed(
        origin, host, CORS_ORIGIN_KEYS, ALLOWED_HOSTS
    ):
        await websocket.close(code=1008, reason="Request origin or host is not allowed")
        return
    await websocket.accept()
    try:
        header_token = bearer_token(websocket.headers.get("Authorization", ""))
        authenticated = not API_TOKEN or tokens_match(header_token)
        if API_TOKEN and not authenticated:
            first = await asyncio.wait_for(websocket.receive_json(), timeout=15)
            supplied = str(first.get("token") or "") if isinstance(first, dict) and first.get("type") == "auth" else ""
            if not tokens_match(supplied):
                await websocket.close(code=4401, reason="Authentication required")
                return
        # Until this point the socket is absent from ConnectionManager and can
        # receive no broadcasts, reminders, memory events, or agent output.
        manager.register(websocket)
        await manager.send(websocket, {"type": "connected", "version": __version__})

        async def emit(event: dict[str, Any]) -> None:
            with suppress(Exception):
                await manager.send(websocket, event)
            if event.get("type") in {"activity", "proposal_created", "memory_created", "session_updated", "providers_changed"}:
                await manager.broadcast(event, exclude=websocket)

        while True:
            payload = await websocket.receive_json()
            message_type = payload.get("type")
            if message_type == "ping":
                await manager.send(websocket, {"type": "pong", "timestamp": utc_now()})
                continue
            if message_type == "cancel":
                run_id = str(payload.get("run_id") or "")
                cancelled = await runtime.cancel(run_id)
                await manager.send(websocket, {"type": "cancel_result", "run_id": run_id, "cancelled": cancelled})
                continue
            if message_type != "message":
                await manager.send(websocket, {"type": "error", "error": "Unknown WebSocket message type."})
                continue
            session_id = str(payload.get("session_id") or "")
            content = str(payload.get("content") or "").strip()
            if not content or len(content) > 30_000:
                await manager.send(websocket, {"type": "error", "error": "Message must contain 1–30,000 characters."})
                continue
            if not db.query_one("SELECT id FROM sessions WHERE id = ?", (session_id,)):
                await manager.send(websocket, {"type": "error", "error": "Conversation not found."})
                continue
            run_id = uuid.uuid4().hex

            async def accepted(
                accepted_run_id: str, accepted_session_id: str = session_id
            ) -> None:
                await manager.send(
                    websocket,
                    {"type": "run_accepted", "run_id": accepted_run_id, "session_id": accepted_session_id},
                )

            try:
                runtime.start(
                    session_id,
                    content,
                    emit,
                    provider_id=str(payload.get("provider_id") or "") or None,
                    run_id=run_id,
                    on_accepted=accepted,
                )
            except RunConflictError as exc:
                await manager.send(websocket, {
                    "type": "error",
                    "code": "run_conflict",
                    "error": str(exc),
                    "session_id": session_id,
                })
    except (WebSocketDisconnect, TimeoutError, json.JSONDecodeError):
        pass
    except Exception:
        with suppress(Exception):
            await websocket.close(code=1011, reason="Server error")
    finally:
        manager.disconnect(websocket)


# Production mode: build the frontend first, then run only the FastAPI server.
DIST_DIR = ROOT_DIR / "frontend" / "dist"
if (DIST_DIR / "index.html").exists():
    app.mount("/assets", StaticFiles(directory=DIST_DIR / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_frontend(full_path: str) -> FileResponse:
        if full_path.startswith("api/") or full_path == "ws":
            raise HTTPException(status_code=404, detail="Not found")
        requested = (DIST_DIR / full_path).resolve()
        if full_path and requested.is_file() and DIST_DIR in requested.parents:
            return FileResponse(requested)
        return FileResponse(DIST_DIR / "index.html")


if __name__ == "__main__":
    import uvicorn

    from .config import HOST, PORT

    uvicorn.run("backend.main:app", host=HOST, port=PORT, reload=False)
