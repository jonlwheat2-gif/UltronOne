from __future__ import annotations

import os
from pathlib import Path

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

HOST = os.getenv("ULTRON_HOST", "127.0.0.1")
PORT = int(os.getenv("ULTRON_PORT", "8765"))
API_TOKEN = os.getenv("ULTRON_API_TOKEN", "").strip()
NATIVE_SHELL = os.getenv("ULTRON_NATIVE_SHELL", "").strip().lower() in {"1", "true", "yes"}
TIMEZONE = os.getenv("ULTRON_TIMEZONE", "America/Chicago")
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
API_DOCS = os.getenv("ULTRON_API_DOCS", "").strip().lower() in {"1", "true", "yes"}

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
    # Automatic preserves the original agent loop. Plan-first is an explicit
    # local automation choice and is never enabled by an imported file.
    "tool_approval_mode": "automatic",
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
