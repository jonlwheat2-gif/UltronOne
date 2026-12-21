from __future__ import annotations

import os
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .runtime_security import (
    DEFAULT_ALLOWED_ORIGINS,
    configured_origins,
    host_allowed,
    validate_bind,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("ULTRON_DATA_DIR", str(ROOT_DIR / "data"))).expanduser().resolve()
DB_PATH = Path(os.getenv("ULTRON_DB_PATH", str(DATA_DIR / "ultron.db"))).expanduser().resolve()
WORKSPACE_DIR = Path(os.getenv("ULTRON_WORKSPACE_DIR", str(ROOT_DIR / "workspace"))).expanduser().resolve()

HOST = os.getenv("ULTRON_HOST", "127.0.0.1").strip() or "127.0.0.1"


def _integer(name: str, default: int) -> int:
    raw = os.getenv(name, str(default)).strip()
    if not raw:
        return default
    try:
        if not raw.isascii() or not raw.isdigit():
            raise ValueError("Port must contain ASCII digits only")
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer from 1 to 65535") from exc
    if not 1 <= value <= 65535:
        raise RuntimeError(f"{name} must be an integer from 1 to 65535")
    return value


def _boolean(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise RuntimeError(f"{name} must be one of: 1, 0, true, false, yes, no, on, off")


def _timezone() -> str:
    value = os.getenv("ULTRON_TIMEZONE", "America/Chicago").strip() or "America/Chicago"
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise RuntimeError(f"ULTRON_TIMEZONE is not a valid IANA timezone: {value}") from exc
    return value


PORT = _integer("ULTRON_PORT", 8765)
VITE_PORT = _integer("ULTRON_VITE_PORT", 5173)
VITE_PREVIEW_PORT = _integer("ULTRON_VITE_PREVIEW_PORT", 4173)
TIMEZONE = _timezone()
API_TOKEN = os.getenv("ULTRON_API_TOKEN", "").strip()
NATIVE_SHELL = _boolean("ULTRON_NATIVE_SHELL")
ALLOWED_HOSTS = frozenset(
    host.strip().lower() for host in os.getenv("ULTRON_ALLOWED_HOSTS", "").split(",") if host.strip()
)
CORS_ORIGINS = frozenset(
    origin.strip() for origin in os.getenv("ULTRON_CORS_ORIGINS", "").split(",") if origin.strip()
)
CORS_ALLOWLIST = DEFAULT_ALLOWED_ORIGINS | CORS_ORIGINS
try:
    CORS_ORIGIN_KEYS = configured_origins(CORS_ALLOWLIST)
    validate_bind(HOST, API_TOKEN, ALLOWED_HOSTS)
    # Validate configured host entries at startup rather than failing each request.
    if any(not host_allowed(host, ALLOWED_HOSTS) for host in ALLOWED_HOSTS):
        raise ValueError("ULTRON_ALLOWED_HOSTS contains an invalid hostname.")
except ValueError as exc:
    raise RuntimeError(str(exc)) from exc
API_DOCS = _boolean("ULTRON_API_DOCS")

DEFAULT_SETTINGS: dict[str, object] = {
    "active_provider": "demo",
    "assistant_name": "Ultron",
    "user_name": "User",
    "persona": "Calm, precise, quietly ambitious. Be direct and helpful without claiming human feelings or consciousness.",
    "timezone": TIMEZONE,
    "auto_memory": False,
    "memory_curation": False,
    "memory_retrieval": True,
    "self_evolution": True,
    "proactive_suggestions": False,
    "voice_replies": False,
    "voice_push_to_talk": False,
    "voice_input_language": "en-US",
    "voice_reply_voice": "",
    "voice_reply_rate": 1.0,
    "voice_reply_pitch": 1.0,
    "provider_failover": False,
    # Automatic preserves the original agent loop. Approval automation choices
    # are local-only and are never enabled by an imported file.
    "tool_approval_mode": "automatic",
    # Additive per-tool review opt-ins; these can never bypass plan-first mode.
    "tool_approval_required": [],
    # Local routing choices are settings data, not portable automation policy.
    "provider_policies": {},
    "provider_route_order": [],
    # Zero keeps data indefinitely. Nonzero retention is always opt-in.
    "session_retention_days": 0,
    "memory_retention_days": 0,
}

# Capabilities that generated skills may compose. Deliberately no shell, arbitrary
# URL fetch, desktop control, credential access, or self-modifying code tools.
SAFE_SKILL_TOOLS = {
    "memory_search",
    "memory_save",
    "web_search",
    "calculate",
    "get_datetime",
    "list_capabilities",
    "workspace_list",
    "workspace_read",
}
