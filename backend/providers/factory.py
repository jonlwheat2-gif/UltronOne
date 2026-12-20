from __future__ import annotations

import sqlite3
from typing import Any

import httpx

from ..security import CredentialVault
from .anthropic import AnthropicAdapter
from .base import ProviderAdapter, ProviderConfig, ProviderError
from .gemini import GeminiAdapter
from .openai_compatible import OpenAICompatibleAdapter


def config_from_row(row: sqlite3.Row, vault: CredentialVault, *, local_only: bool = False) -> ProviderConfig:
    encrypted = row["encrypted_key"]
    return ProviderConfig(
        id=row["id"],
        name=row["name"],
        kind=row["kind"],
        base_url=row["base_url"],
        model=row["model"],
        api_key=vault.decrypt(encrypted) if encrypted else "",
        allow_private_network=bool(row["allow_private_network"]),
        local_only=local_only,
    )


def adapter_for(
    config: ProviderConfig,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ProviderAdapter:
    if config.kind in {"openai", "openai_compatible", "ollama"}:
        return OpenAICompatibleAdapter(config, transport)
    if config.kind == "anthropic":
        return AnthropicAdapter(config, transport)
    if config.kind == "gemini":
        return GeminiAdapter(config, transport)
    raise ProviderError(f"Unsupported provider type: {config.kind}")


def public_provider(row: sqlite3.Row, active_id: str, *, local_only: bool = False) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "kind": row["kind"],
        "demo": False,
        "base_url": row["base_url"],
        "model": row["model"],
        "key_hint": row["key_hint"],
        "has_key": bool(row["encrypted_key"]),
        "allow_private_network": bool(row["allow_private_network"]),
        "local_only": local_only,
        "enabled": bool(row["enabled"]),
        "active": row["id"] == active_id,
        "created_at": row["created_at"],
    }


def demo_provider(active: bool) -> dict[str, Any]:
    return {
        "id": "demo",
        "name": "Local demo runtime",
        "kind": "demo",
        "demo": True,
        "base_url": "Built into ULTRON ONE",
        "model": "Deterministic · no network",
        "key_hint": "",
        "has_key": False,
        "allow_private_network": False,
        "local_only": True,
        "enabled": True,
        "active": active,
        "created_at": "",
    }
