from __future__ import annotations

import os
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("ULTRON_DATA_DIR", str(ROOT_DIR / "data"))).expanduser().resolve()
DB_PATH = Path(os.getenv("ULTRON_DB_PATH", str(DATA_DIR / "ultron.db"))).expanduser().resolve()
WORKSPACE_DIR = Path(os.getenv("ULTRON_WORKSPACE_DIR", str(ROOT_DIR / "workspace"))).expanduser().resolve()

HOST = os.getenv("ULTRON_HOST", "127.0.0.1")
PORT = int(os.getenv("ULTRON_PORT", "8765"))
API_TOKEN = os.getenv("ULTRON_API_TOKEN", "").strip()
NATIVE_SHELL = os.getenv("ULTRON_NATIVE_SHELL", "").strip().lower() in {"1", "true", "yes"}
TIMEZONE = os.getenv("ULTRON_TIMEZONE", "America/Chicago")

DEFAULT_SETTINGS: dict[str, object] = {
    "active_provider": "demo",
    "assistant_name": "Ultron",
    "user_name": "User",
    "persona": "Calm, precise, quietly ambitious. Be direct and helpful without claiming human feelings or consciousness.",
    "timezone": TIMEZONE,
    "auto_memory": False,
    "memory_retrieval": True,
    "self_evolution": True,
    "proactive_suggestions": False,
    "voice_replies": False,
    "provider_failover": False,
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
