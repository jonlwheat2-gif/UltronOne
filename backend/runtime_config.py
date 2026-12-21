"""Non-secret, read-only diagnostics for the effective process configuration."""
from __future__ import annotations

import os
from typing import Any

from .config import (
    API_DOCS,
    API_TOKEN,
    ALLOWED_HOSTS,
    CORS_ALLOWLIST,
    DATA_DIR,
    DB_PATH,
    HOST,
    NATIVE_SHELL,
    PORT,
    TIMEZONE,
    VITE_PORT,
    VITE_PREVIEW_PORT,
    WORKSPACE_DIR,
)
from .runtime_security import is_loopback_host


def build_runtime_configuration(
    settings: dict[str, Any],
    *,
    provider_count: int,
    schema_version: int,
) -> dict[str, Any]:
    """Describe configuration without returning credentials or key material.

    Environment values are process-start inputs. This function never changes them
    and callers must not present the result as a live configuration editor.
    """
    loopback = is_loopback_host(HOST)
    environment_key = bool(os.getenv("ULTRON_MASTER_KEY", "").strip())
    local_key = (DATA_DIR / ".master.key").is_file()
    key_source = "environment" if environment_key else "local_file" if local_key else "missing"
    active_provider = str(settings.get("active_provider") or "demo")
    provider_failover = bool(settings.get("provider_failover"))
    storage_ready = DATA_DIR.is_dir() and DB_PATH.is_file() and WORKSPACE_DIR.is_dir()
    token_ready = loopback or len(API_TOKEN) >= 32

    checks = [
        {
            "id": "listener",
            "label": "Listener boundary",
            "status": "ready" if loopback else "attention",
            "detail": (
                "The backend is bound to loopback. Keep it there for normal local use."
                if loopback
                else "Non-loopback binding is explicitly configured; verify the host and origin allowlists before use."
            ),
        },
        {
            "id": "authentication",
            "label": "API authentication",
            "status": "ready" if token_ready else "attention",
            "detail": (
                "An API token is configured; its value is never included in this diagnostic."
                if API_TOKEN
                else "No API token is configured. Loopback defaults remain protected by Host/Origin guards; non-loopback startup requires a token of at least 32 characters."
            ),
        },
        {
            "id": "credential-key",
            "label": "Encrypted credential key",
            "status": "ready" if key_source != "missing" else "attention",
            "detail": (
                "The key comes from the external environment; Ultron One cannot rotate or recover it."
                if key_source == "environment"
                else "A local key file for the encrypted credential vault is present. Back it up separately and protect it like a credential."
                if key_source == "local_file"
                else "No external key or local key file is visible. Saved credentials may be unavailable; restart after correcting the key configuration."
            ),
        },
        {
            "id": "storage",
            "label": "Local storage",
            "status": "ready" if storage_ready else "attention",
            "detail": (
                "The data directory, database, and workspace directory are present."
                if storage_ready
                else "One or more configured storage paths are missing. Check path permissions and restart; no files were changed by this check."
            ),
        },
        {
            "id": "provider",
            "label": "Model provider",
            "status": "info" if active_provider == "demo" else "ready" if provider_count > 0 else "attention",
            "detail": (
                "The deterministic local demo is active; no provider key or network model is required."
                if active_provider == "demo"
                else f"Active provider {active_provider!r} has {provider_count} saved provider configuration(s). Connectivity was not tested."
                if provider_count > 0
                else f"Active provider {active_provider!r} has no saved provider row. Choose and test a provider in Settings."
            ),
        },
        {
            "id": "native-shell",
            "label": "Native shell supervision",
            "status": "info",
            "detail": (
                "The supervised native-shell marker is enabled. Individual desktop features still require their own approvals."
                if NATIVE_SHELL
                else "Browser mode is active. Native-only desktop controls remain unavailable without the supervised shell."
            ),
        },
    ]

    return {
        "listener": {"host": HOST, "port": PORT, "loopback": loopback},
        "frontend": {"development_port": VITE_PORT, "preview_port": VITE_PREVIEW_PORT},
        "storage": {
            "data_dir": str(DATA_DIR),
            "database_path": str(DB_PATH),
            "workspace_dir": str(WORKSPACE_DIR),
            "schema_version": schema_version,
        },
        "security": {
            "api_token_configured": bool(API_TOKEN),
            "master_key_source": key_source,
            "allowed_hosts": sorted(ALLOWED_HOSTS),
            "cors_origins": sorted(CORS_ALLOWLIST),
            "api_docs_enabled": API_DOCS,
        },
        "runtime": {
            "native_shell": NATIVE_SHELL,
            "timezone": TIMEZONE,
            "active_provider": active_provider,
            "provider_failover": provider_failover,
            "configured_provider_count": provider_count,
        },
        "checks": checks,
        "note": "Read-only process-start diagnostics. Secrets and provider credentials are never returned. Environment changes require a restart; provider connectivity was not tested. Frontend ports are backend environment values, not live inspection of a separately launched Vite process.",
    }
