from __future__ import annotations

import json
import math
import sqlite3
from typing import Any

from ..database import Database
from . import policy as provider_policy

EVENT_TYPE = "provider_telemetry"
EVENT_VERSION = 1
EVENT_LIMIT = 5000
MAX_PROVIDERS = 100


def _bounded_int(value: Any, *, maximum: int = 1_000_000_000) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, float):
        if not math.isfinite(value):
            return 0
        value = int(value)
    if not isinstance(value, int):
        return 0
    return max(0, min(value, maximum))


class ProviderTelemetry:
    """Bounded model-call metadata; prompts, responses, tools, and keys are excluded."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def record(
        self,
        *,
        provider_id: str,
        provider_name: str,
        model: str,
        local_only: bool,
        fallback: bool,
        status: str,
        latency_ms: int,
        usage: dict[str, Any] | None = None,
        error_kind: str = "",
        run_id: str | None = None,
        session_id: str | None = None,
    ) -> None:
        if status not in {"success", "error"}:
            raise ValueError("Unknown provider telemetry status.")
        usage = usage or {}
        detail = {
            "version": EVENT_VERSION,
            "provider_id": provider_id[:100],
            "provider_name": provider_name[:80],
            "model": model[:300],
            "local_only": bool(local_only),
            "fallback": bool(fallback),
            "status": status,
            "latency_ms": _bounded_int(latency_ms, maximum=86_400_000),
            "usage": {
                "input": _bounded_int(usage.get("input")),
                "output": _bounded_int(usage.get("output")),
                "total": _bounded_int(usage.get("total")),
            },
            "error_kind": error_kind[:40] if status == "error" else "",
        }
        self.db.add_event(
            EVENT_TYPE,
            "Provider call telemetry",
            json.dumps(detail, separators=(",", ":"), ensure_ascii=False),
            run_id=run_id,
            session_id=session_id,
            retention_limit=EVENT_LIMIT,
        )

    @staticmethod
    def remove_provider(conn: sqlite3.Connection, provider_id: str) -> int:
        """Delete only this provider's valid telemetry inside the caller's transaction."""
        rows = conn.execute(
            "SELECT id, detail FROM events WHERE type = ?", (EVENT_TYPE,)
        ).fetchall()
        event_ids: list[int] = []
        for row in rows:
            try:
                detail = json.loads(row["detail"])
            except (TypeError, json.JSONDecodeError):
                continue
            if isinstance(detail, dict) and detail.get("provider_id") == provider_id:
                event_ids.append(int(row["id"]))
        conn.executemany("DELETE FROM events WHERE id = ?", ((event_id,) for event_id in event_ids))
        return len(event_ids)

    def summary(self) -> dict[str, Any]:
        rows = self.db.query(
            "SELECT detail, created_at FROM events WHERE type = ? ORDER BY id DESC LIMIT ?",
            (EVENT_TYPE, EVENT_LIMIT),
        )
        settings = self.db.get_settings()
        configured = {
            row["id"]: provider_policy.local_only(settings, row["id"])
            for row in self.db.query("SELECT id FROM providers")
        }
        aggregates: dict[str, dict[str, Any]] = {}
        for row in rows:
            try:
                item = json.loads(row["detail"])
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(item, dict) or item.get("version") != EVENT_VERSION:
                continue
            provider_id = item.get("provider_id")
            status = item.get("status")
            if not isinstance(provider_id, str) or not provider_id or status not in {"success", "error"}:
                continue
            aggregate = aggregates.setdefault(provider_id, {
                "provider_id": provider_id,
                "provider_name": str(item.get("provider_name") or "Unknown provider")[:80],
                "model": str(item.get("model") or "")[:300],
                "configured": provider_id in configured,
                "local_only": configured.get(provider_id, item.get("local_only") is True),
                "last_call_local_only": item.get("local_only") is True,
                "calls": 0,
                "successful": 0,
                "errors": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "latency_ms_total": 0,
                "fallback_attempts": 0,
                "fallback_successes": 0,
                "last_used_at": row["created_at"],
                "models": set(),
                "error_kinds": set(),
            })
            aggregate["calls"] += 1
            aggregate["successful" if status == "success" else "errors"] += 1
            aggregate["latency_ms_total"] += _bounded_int(item.get("latency_ms"), maximum=86_400_000)
            aggregate["fallback_attempts"] += int(item.get("fallback") is True)
            aggregate["fallback_successes"] += int(item.get("fallback") is True and status == "success")
            model = str(item.get("model") or "")
            if model:
                aggregate["models"].add(model[:300])
            error_kind = str(item.get("error_kind") or "")
            if status == "error" and error_kind:
                aggregate["error_kinds"].add(error_kind[:40])
            usage = item.get("usage")
            if isinstance(usage, dict):
                aggregate["input_tokens"] += _bounded_int(usage.get("input"))
                aggregate["output_tokens"] += _bounded_int(usage.get("output"))
                aggregate["total_tokens"] += _bounded_int(usage.get("total"))
        items = []
        for aggregate in sorted(aggregates.values(), key=lambda value: value["last_used_at"], reverse=True)[:MAX_PROVIDERS]:
            calls = aggregate["calls"]
            items.append({
                **{key: value for key, value in aggregate.items() if key not in {"models", "error_kinds", "latency_ms_total"}},
                "average_latency_ms": round(aggregate["latency_ms_total"] / calls) if calls else 0,
                "models": sorted(aggregate["models"])[:20],
                "error_kinds": sorted(aggregate["error_kinds"])[:10],
            })
        return {
            "providers": items,
            "event_limit": EVENT_LIMIT,
            "limit_reached": len(rows) >= EVENT_LIMIT,
            "cost": "not_inferred",
            "note": "Metadata for recorded model calls only. Prompts, responses, tool arguments, credentials, and test-connection calls are excluded. Cost is never inferred.",
        }

    def clear(self) -> int:
        with self.db.transaction() as conn:
            removed = conn.execute("SELECT COUNT(*) FROM events WHERE type = ?", (EVENT_TYPE,)).fetchone()[0]
            conn.execute("DELETE FROM events WHERE type = ?", (EVENT_TYPE,))
        return int(removed)
