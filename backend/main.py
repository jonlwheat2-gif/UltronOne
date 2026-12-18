from __future__ import annotations

import asyncio
import json
import os
import secrets
import uuid
from contextlib import asynccontextmanager, suppress

import httpx
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import __version__
from .agent import AgentRuntime
from .config import API_TOKEN, ROOT_DIR
from .config import NATIVE_SHELL
from .database import Database, utc_now
from .desktop.reminders import ReminderService
from .desktop.service import DesktopService
from .desktop.system import open_application, processes, snapshot
from .desktop.weather import forecast
from .evolution import ProposalStore
from .memory import MemoryStore
from .providers import ProviderConfig, ProviderError, adapter_for, config_from_row, demo_provider, public_provider
from .security import CredentialVault
from .tools import ToolRegistry


# Composition root: one database and one registry shared by HTTP and WebSocket runs.
db = Database()
vault = CredentialVault()
memory = MemoryStore(db)
proposals = ProposalStore(db)
tools = ToolRegistry(db, memory, proposals)
proposals.on_activate = tools.activate
proposals.on_deactivate = tools.deactivate
runtime = AgentRuntime(db, memory, proposals, tools, vault)
desktop = DesktopService(db)
reminders = ReminderService(db)

PROVIDER_KINDS = {"openai", "openai_compatible", "anthropic", "gemini", "ollama"}
BOOLEAN_SETTINGS = {"auto_memory", "memory_retrieval", "self_evolution", "proactive_suggestions", "voice_replies", "provider_failover"}
STRING_SETTINGS = {"assistant_name", "user_name", "persona", "timezone", "active_provider"}


class ProviderPayload(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    kind: str
    base_url: str = Field(min_length=8, max_length=2000)
    model: str = Field(min_length=1, max_length=300)
    api_key: str | None = Field(default=None, max_length=20_000)
    make_active: bool = False

    @field_validator("kind")
    @classmethod
    def valid_kind(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in PROVIDER_KINDS:
            raise ValueError(f"Provider type must be one of: {', '.join(sorted(PROVIDER_KINDS))}")
        return value


class MemoryPayload(BaseModel):
    content: str = Field(min_length=1, max_length=20_000)
    tags: list[str] = Field(default_factory=list, max_length=8)


class ProposalPayload(BaseModel):
    name: str = Field(min_length=3, max_length=80)
    description: str = Field(min_length=10, max_length=600)
    instructions: str = Field(min_length=20, max_length=12_000)
    allowed_tools: list[str] = Field(default_factory=list, max_length=8)


class ReviewPayload(BaseModel):
    approve: bool


class SessionPayload(BaseModel):
    title: str | None = Field(default=None, max_length=120)


class ChatPayload(BaseModel):
    session_id: str
    content: str = Field(min_length=1, max_length=30_000)
    provider_id: str | None = None


class DesktopTogglePayload(BaseModel):
    feature_id: str
    enabled: bool


class AppLaunchPayload(BaseModel):
    alias: str = Field(min_length=1, max_length=40)


class WeatherPayload(BaseModel):
    location: str = Field(min_length=2, max_length=120)


class ReminderPayload(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    due_at: datetime
    kind: str = "reminder"


class TimerPayload(BaseModel):
    seconds: int = Field(ge=1, le=31_536_000)
    label: str = Field(default="Timer", min_length=1, max_length=200)


class ConnectionManager:
    def __init__(self) -> None:
        self.connections: set[WebSocket] = set()
        self.locks: dict[WebSocket, asyncio.Lock] = {}

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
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
    bootstrap()

    async def watch_reminders() -> None:
        while True:
            for item in reminders.pop_due():
                event = db.add_event("reminder_due", f"{item['kind'].title()} due · {item['title']}", item["due_at"])
                await manager.broadcast({"type": "reminder_due", "reminder": item})
                await manager.broadcast({"type": "activity", "event": event})
            await asyncio.sleep(1)

    reminder_task = asyncio.create_task(watch_reminders(), name="ultron-reminder-watcher")
    try:
        yield
    finally:
        reminder_task.cancel()
        with suppress(asyncio.CancelledError):
            await reminder_task
        tasks = list(runtime.active_tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(
    title="ULTRON ONE",
    version=__version__,
    description="Provider-agnostic personal agent runtime with local memory and supervised evolution.",
    lifespan=lifespan,
)


@app.exception_handler(ProviderError)
async def provider_error_handler(request: Request, exc: ProviderError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


cors_origins = [origin.strip() for origin in os.getenv("ULTRON_CORS_ORIGINS", "").split(",") if origin.strip()]
if cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


async def require_api_token(request: Request) -> None:
    if not API_TOKEN:
        return
    authorization = request.headers.get("Authorization", "")
    supplied = authorization.removeprefix("Bearer ").strip() or request.headers.get("X-Ultron-Token", "")
    if not secrets.compare_digest(supplied, API_TOKEN):
        raise HTTPException(status_code=401, detail="A valid ULTRON_API_TOKEN is required.")


router = APIRouter(prefix="/api", dependencies=[Depends(require_api_token)])


def native_requested(request: Request) -> bool:
    return NATIVE_SHELL or request.headers.get("X-Ultron-Native") == "1"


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
    )
    config.validate()
    return config


async def test_provider_config(config: ProviderConfig) -> dict[str, Any]:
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
            "content": response.content[:1000],
            "usage": response.usage,
        }
    except ProviderError as exc:
        message = str(exc)
        if config.api_key:
            message = message.replace(config.api_key, "••••")
        return {"ok": False, "provider": config.name, "model": config.model, "error": message}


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


@router.get("/providers")
async def list_providers() -> dict[str, Any]:
    active_id = str(db.get_settings().get("active_provider") or "demo")
    rows = db.query("SELECT * FROM providers ORDER BY created_at")
    items = [demo_provider(active_id == "demo")] + [public_provider(row, active_id) for row in rows]
    return {"providers": items, "active_id": active_id}


@router.post("/providers", status_code=201)
async def create_provider(payload: ProviderPayload) -> dict[str, Any]:
    provider_id = uuid.uuid4().hex
    api_key = (payload.api_key or "").strip()
    config = provider_config(payload, provider_id, api_key)
    now = utc_now()
    try:
        db.execute(
            "INSERT INTO providers(id, name, kind, base_url, model, encrypted_key, key_hint, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                provider_id,
                config.name,
                config.kind,
                config.base_url,
                config.model,
                vault.encrypt(api_key) if api_key else None,
                vault.hint(api_key) if api_key else "",
                now,
                now,
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if payload.make_active:
        db.set_settings({"active_provider": provider_id})
    row = db.query_one("SELECT * FROM providers WHERE id = ?", (provider_id,))
    assert row is not None
    db.add_event("provider_created", f"Provider added · {config.name}", config.model)
    return {"provider": public_provider(row, str(db.get_settings().get("active_provider")))}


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
    db.execute(
        "UPDATE providers SET name = ?, kind = ?, base_url = ?, model = ?, encrypted_key = ?, key_hint = ?, updated_at = ? "
        "WHERE id = ?",
        (config.name, config.kind, config.base_url, config.model, encrypted, hint, utc_now(), provider_id),
    )
    if payload.make_active:
        db.set_settings({"active_provider": provider_id})
    row = db.query_one("SELECT * FROM providers WHERE id = ?", (provider_id,))
    assert row is not None
    return {"provider": public_provider(row, str(db.get_settings().get("active_provider")))}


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
    db.execute("DELETE FROM providers WHERE id = ?", (provider_id,))
    if db.get_settings().get("active_provider") == provider_id:
        db.set_settings({"active_provider": "demo"})
    await manager.broadcast({"type": "providers_changed"})
    return {"deleted": True, "id": provider_id}


@router.post("/providers/{provider_id}/test")
async def test_saved_provider(provider_id: str) -> dict[str, Any]:
    row = db.query_one("SELECT * FROM providers WHERE id = ?", (provider_id,))
    if not row:
        raise HTTPException(status_code=404, detail="Provider not found.")
    return await test_provider_config(config_from_row(row, vault))


@router.post("/providers/test")
async def test_unsaved_provider(payload: ProviderPayload) -> dict[str, Any]:
    config = provider_config(payload, "test", (payload.api_key or "").strip())
    return await test_provider_config(config)


@router.post("/providers/models")
async def discover_provider_models(payload: ProviderPayload) -> dict[str, Any]:
    """Discover model IDs from OpenAI-compatible endpoints without saving credentials."""
    if payload.kind not in {"openai", "openai_compatible", "ollama"}:
        raise HTTPException(status_code=400, detail="Model discovery is available for OpenAI-compatible endpoints.")
    base_url = payload.base_url.strip().rstrip("/")
    if not base_url.startswith(("http://", "https://")) or "?" in base_url or "#" in base_url:
        raise HTTPException(status_code=400, detail="Enter a valid HTTP(S) base URL without query parameters.")
    headers = {"Accept": "application/json"}
    if payload.api_key:
        headers["Authorization"] = f"Bearer {payload.api_key.strip()}"
    try:
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=False) as client:
            response = await client.get(f"{base_url}/models", headers=headers)
        response.raise_for_status()
        body = response.json()
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=504, detail="Model discovery timed out.") from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"Could not load models: {exc}") from exc
    entries = body.get("data", body.get("models", [])) if isinstance(body, dict) else []
    models = sorted({str(item.get("id") or item.get("name") or "").strip() for item in entries if isinstance(item, dict)} - {""})
    if not models:
        raise HTTPException(status_code=502, detail="The endpoint responded, but did not return any model IDs.")
    return {"models": models}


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

    run_id = runtime.start(payload.session_id, payload.content, collect, payload.provider_id)
    task = runtime.active_tasks.get(run_id)
    if task:
        return await task
    return {"run_id": run_id, "status": "unknown"}


@router.get("/memories")
async def list_memories(query: str = "", limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
    items = memory.search(query, limit=min(limit, 50)) if query.strip() else memory.list(limit)
    return {"memories": items, "stats": memory.stats()}


@router.post("/memories", status_code=201)
async def create_memory(payload: MemoryPayload) -> dict[str, Any]:
    try:
        item = memory.add(payload.content, payload.tags, source="user")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    event = db.add_event("memory_created", "Memory saved locally", item["content"])
    await manager.broadcast({"type": "memory_created", "memory": item})
    await manager.broadcast({"type": "activity", "event": event})
    return {"memory": item}


@router.delete("/memories/{memory_id}")
async def delete_memory(memory_id: str) -> dict[str, Any]:
    if not memory.delete(memory_id):
        raise HTTPException(status_code=404, detail="Memory not found.")
    await manager.broadcast({"type": "memory_deleted", "memory_id": memory_id})
    return {"deleted": True, "id": memory_id}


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


@router.post("/proposals/{proposal_id}/review")
async def review_proposal(proposal_id: str, payload: ReviewPayload) -> dict[str, Any]:
    try:
        proposal = proposals.review(proposal_id, payload.approve)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    title = f"Skill activated · {proposal['name']}" if payload.approve else f"Proposal rejected · {proposal['name']}"
    event = db.add_event("proposal_reviewed", title, "Hot-loaded into the tool registry." if payload.approve else "No capability was activated.")
    await manager.broadcast({"type": "proposal_reviewed", "proposal": proposal})
    await manager.broadcast({"type": "activity", "event": event})
    return {"proposal": proposal}


@router.post("/proposals/{proposal_id}/archive")
async def archive_proposal(proposal_id: str) -> dict[str, Any]:
    try:
        proposal = proposals.archive(proposal_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await manager.broadcast({"type": "proposal_reviewed", "proposal": proposal})
    return {"proposal": proposal}


@router.get("/capabilities")
async def capabilities() -> dict[str, Any]:
    return {"capabilities": tools.capabilities()}


@router.get("/events")
async def events(limit: int = Query(default=40, ge=1, le=200)) -> dict[str, Any]:
    rows = db.query("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))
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
        feature = desktop.set_enabled(payload.feature_id, payload.enabled, native_requested(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    await manager.broadcast({"type": "desktop_changed", "feature": feature})
    return {"feature": feature}


def require_desktop_feature(feature_id: str, native_shell: bool) -> None:
    if not desktop.is_enabled(feature_id, native_shell):
        raise HTTPException(status_code=403, detail=f"Enable '{feature_id}' in Desktop before using it.")


@router.get("/desktop/system")
async def desktop_system(request: Request, include_processes: bool = False) -> dict[str, Any]:
    native_shell = native_requested(request)
    include_window = desktop.is_enabled("system-monitor", native_shell)
    result = await asyncio.to_thread(snapshot, include_active_window=include_window)
    if include_processes:
        result["processes"] = await asyncio.to_thread(processes)
    return result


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


@router.post("/desktop/reminders", status_code=201)
async def create_desktop_reminder(payload: ReminderPayload, request: Request) -> dict[str, Any]:
    require_desktop_feature("reminder", native_requested(request))
    try:
        item = reminders.create(payload.title, payload.due_at, payload.kind)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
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
        raise HTTPException(status_code=404, detail="Scheduled reminder not found.")
    await manager.broadcast({"type": "reminders_changed", "reminder_id": reminder_id})
    return {"cancelled": True, "id": reminder_id}


@router.get("/settings")
async def get_settings() -> dict[str, Any]:
    return {"settings": db.get_settings()}


@router.patch("/settings")
async def update_settings(values: dict[str, Any] = Body(...)) -> dict[str, Any]:
    unknown = set(values) - BOOLEAN_SETTINGS - STRING_SETTINGS
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown settings: {', '.join(sorted(unknown))}")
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
    if "timezone" in values:
        try:
            ZoneInfo(values["timezone"])
        except ZoneInfoNotFoundError as exc:
            raise HTTPException(status_code=400, detail="Unknown IANA timezone.") from exc
    if "active_provider" in values:
        selected = values["active_provider"]
        if selected != "demo" and not db.query_one("SELECT id FROM providers WHERE id = ?", (selected,)):
            raise HTTPException(status_code=400, detail="Selected provider does not exist.")
    updated = db.set_settings(values)
    await manager.broadcast({"type": "settings_changed", "settings": updated})
    return {"settings": updated}


@router.get("/export")
async def export_data() -> dict[str, Any]:
    sessions = [dict(row) for row in db.query("SELECT * FROM sessions ORDER BY created_at")]
    messages = [message_row(row) for row in db.query("SELECT * FROM messages ORDER BY rowid")]
    return {
        "product": "ULTRON ONE",
        "version": __version__,
        "exported_at": utc_now(),
        "sessions": sessions,
        "messages": messages,
        "memories": memory.list(500),
        "proposals": proposals.list(),
        "settings": db.get_settings(),
        "providers": [
            {key: value for key, value in public_provider(row, "").items() if key != "active"}
            for row in db.query("SELECT * FROM providers ORDER BY created_at")
        ],
        "note": "Provider API keys and the credential encryption key are intentionally excluded.",
    }


app.include_router(router)


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await manager.connect(websocket)
    try:
        if API_TOKEN:
            first = await asyncio.wait_for(websocket.receive_json(), timeout=15)
            supplied = str(first.get("token") or "") if first.get("type") == "auth" else ""
            if not secrets.compare_digest(supplied, API_TOKEN):
                await websocket.close(code=4401, reason="Authentication required")
                return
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
            await manager.send(
                websocket,
                {"type": "run_accepted", "run_id": run_id, "session_id": session_id},
            )
            runtime.start(
                session_id,
                content,
                emit,
                provider_id=str(payload.get("provider_id") or "") or None,
                run_id=run_id,
            )
    except (WebSocketDisconnect, asyncio.TimeoutException, json.JSONDecodeError):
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
