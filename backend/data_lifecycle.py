"""Explicit, bounded local-data retention and clearing operations."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from .config import DEFAULT_SETTINGS
from .database import Database


class DataLifecycle:
    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _days(value: Any, name: str) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 3650:
            raise ValueError(f"{name} must be 0 (keep indefinitely) or between 1 and 3650 days.")
        return value

    @staticmethod
    def validate_clear(scope: str, confirmation: str) -> None:
        allowed = {"conversations", "memories", "documents", "reminders", "activity", "providers", "mcp", "all"}
        if scope not in allowed:
            raise ValueError("Unknown clear scope.")
        expected = "RESET" if scope == "all" else "DELETE"
        if confirmation != expected:
            raise ValueError(f"Type {expected} exactly to confirm this destructive action.")

    def apply_retention(self) -> dict[str, int]:
        """Apply opt-in retention using last activity, never file timestamps."""
        settings = self.db.get_settings()
        session_days = self._days(settings.get("session_retention_days", 0), "Session retention")
        memory_days = self._days(settings.get("memory_retention_days", 0), "Memory retention")
        now = datetime.now(timezone.utc)
        removed = {"sessions": 0, "memories": 0}
        with self.db.transaction() as conn:
            if session_days:
                cutoff = (now - timedelta(days=session_days)).isoformat()
                rows = list(conn.execute(
                    "SELECT id FROM sessions WHERE julianday(updated_at) < julianday(?)",
                    (cutoff,),
                ).fetchall())
                ids = [row["id"] for row in rows]
                conn.executemany("DELETE FROM events WHERE session_id = ?", ((item,) for item in ids))
                conn.executemany("DELETE FROM sessions WHERE id = ?", ((item,) for item in ids))
                removed["sessions"] = len(ids)
            if memory_days:
                cutoff = (now - timedelta(days=memory_days)).isoformat()
                rows = list(conn.execute(
                    "SELECT id FROM memories WHERE "
                    "julianday(COALESCE(last_used_at, updated_at, created_at)) < julianday(?)",
                    (cutoff,),
                ).fetchall())
                ids = [row["id"] for row in rows]
                if ids:
                    placeholders = ",".join("?" for _ in ids)
                    conn.execute(
                        "DELETE FROM memory_proposals WHERE id IN ("
                        "SELECT proposal_id FROM memory_proposal_targets "
                        f"WHERE memory_id IN ({placeholders}))",
                        tuple(ids),
                    )
                conn.executemany("DELETE FROM memory_edges WHERE source_id = ? OR target_id = ?", ((item, item) for item in ids))
                conn.executemany("DELETE FROM memories_fts WHERE id = ?", ((item,) for item in ids))
                conn.executemany("DELETE FROM memories WHERE id = ?", ((item,) for item in ids))
                removed["memories"] = len(ids)
        return removed

    def clear(self, scope: str, confirmation: str) -> dict[str, Any]:
        self.validate_clear(scope, confirmation)
        if scope == "all":
            return self._clear_all()

        removed: dict[str, int] = {}
        with self.db.transaction() as conn:
            if scope == "conversations":
                removed["sessions"] = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
                conn.execute("DELETE FROM events WHERE session_id IS NOT NULL")
                conn.execute("DELETE FROM sessions")
            elif scope in {"memories", "documents"}:
                where = "" if scope == "memories" else " WHERE source LIKE 'doc:%'"
                removed["memories"] = conn.execute(f"SELECT COUNT(*) FROM memories{where}").fetchone()[0]
                conn.execute(
                    "DELETE FROM memory_proposals WHERE id IN ("
                    "SELECT proposal_id FROM memory_proposal_targets WHERE memory_id IN "
                    f"(SELECT id FROM memories{where}))"
                )
                conn.execute(
                    f"DELETE FROM memory_edges WHERE source_id IN (SELECT id FROM memories{where}) "
                    f"OR target_id IN (SELECT id FROM memories{where})"
                )
                conn.execute(
                    f"DELETE FROM memories_fts WHERE id IN (SELECT id FROM memories{where})"
                )
                conn.execute(f"DELETE FROM memories{where}")
                if scope == "memories":
                    # An explicit full memory wipe also clears privacy choices;
                    # retention and document-only clears leave them intact.
                    removed["memory_suppressions"] = conn.execute(
                        "SELECT COUNT(*) FROM memory_suppressions"
                    ).fetchone()[0]
                    conn.execute("DELETE FROM memory_suppressions")
            elif scope == "reminders":
                removed["reminders"] = conn.execute("SELECT COUNT(*) FROM reminders").fetchone()[0]
                conn.execute("DELETE FROM reminders")
            elif scope == "activity":
                removed["events"] = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
                conn.execute("DELETE FROM events")
                removed["pilot_action_log"] = conn.execute("SELECT COUNT(*) FROM pilot_action_log").fetchone()[0]
                conn.execute("DELETE FROM pilot_action_log")
                removed["mcp_audit"] = conn.execute("SELECT COUNT(*) FROM mcp_audit").fetchone()[0]
                conn.execute("DELETE FROM mcp_audit")
            elif scope == "mcp":
                removed["mcp_servers"] = conn.execute("SELECT COUNT(*) FROM mcp_servers").fetchone()[0]
                removed["mcp_tools"] = conn.execute("SELECT COUNT(*) FROM mcp_tools").fetchone()[0]
                removed["mcp_audit"] = conn.execute("SELECT COUNT(*) FROM mcp_audit").fetchone()[0]
                conn.execute("DELETE FROM mcp_audit")
                conn.execute("DELETE FROM mcp_tools")
                conn.execute("DELETE FROM mcp_servers")
            elif scope == "providers":
                removed["providers"] = conn.execute("SELECT COUNT(*) FROM providers").fetchone()[0]
                conn.execute("DELETE FROM providers")
                removed["provider_telemetry"] = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE type = 'provider_telemetry'"
                ).fetchone()[0]
                conn.execute("DELETE FROM events WHERE type = 'provider_telemetry'")
                for key, value in (
                    ("active_provider", "demo"),
                    ("provider_failover", False),
                    ("provider_policies", {}),
                    ("provider_route_order", []),
                ):
                    conn.execute(
                        "INSERT INTO settings(key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (key, json.dumps(value)),
                    )
            else:
                raise ValueError("Unknown clear scope.")
        return {"scope": scope, "removed": removed}

    def _clear_all(self) -> dict[str, Any]:
        tables = (
            "sessions",
            "messages",
            "runs",
            "memories",
            "memory_proposals",
            "memory_suppressions",
            "providers",
            "proposals",
            "reminders",
            "events",
            "desktop_features",
            "pilot_action_log",
            "mcp_servers",
            "mcp_tools",
            "mcp_audit",
        )
        removed: dict[str, int] = {}
        with self.db.transaction() as conn:
            for table in tables:
                removed[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            # Child tables are explicit as well as protected by foreign keys so
            # reset remains correct if a legacy database has incomplete indexes.
            for table in (
                "events", "reminders", "desktop_features", "pilot_action_log", "proposals", "runs",
                "messages", "sessions", "memory_proposal_targets", "memory_proposals",
                "memory_edges", "memories_fts", "memories", "memory_suppressions",
                "providers", "mcp_audit", "mcp_tools", "mcp_servers", "settings",
            ):
                conn.execute(f"DELETE FROM {table}")
            for key, value in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES (?, ?)",
                    (key, json.dumps(value)),
                )
        return {"scope": "all", "removed": removed}
