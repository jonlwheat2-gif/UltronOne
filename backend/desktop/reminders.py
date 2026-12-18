from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from ..database import Database, utc_now


class ReminderService:
    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _row(row: Any) -> dict[str, Any]:
        return {
            "id": row["id"], "title": row["title"], "kind": row["kind"],
            "due_at": row["due_at"], "created_at": row["created_at"], "status": row["status"],
        }

    def create(self, title: str, due_at: datetime, kind: str = "reminder") -> dict[str, Any]:
        title = (title or "").strip()
        if not 1 <= len(title) <= 200:
            raise ValueError("Reminder title must contain 1–200 characters.")
        if kind not in {"reminder", "timer"}:
            raise ValueError("Unknown reminder kind.")
        settings = self.db.get_settings()
        if due_at.tzinfo is None:
            due_at = due_at.replace(tzinfo=ZoneInfo(str(settings.get("timezone") or "UTC")))
        due_utc = due_at.astimezone(timezone.utc)
        now = datetime.now(timezone.utc)
        if due_utc <= now:
            raise ValueError("The due time must be in the future.")
        if due_utc > now + timedelta(days=365 * 5):
            raise ValueError("Reminders cannot be more than five years in the future.")
        item_id = uuid.uuid4().hex
        created = utc_now()
        self.db.execute(
            "INSERT INTO reminders(id, title, kind, due_at, created_at, status) VALUES (?, ?, ?, ?, ?, 'scheduled')",
            (item_id, title, kind, due_utc.isoformat(), created),
        )
        row = self.db.query_one("SELECT * FROM reminders WHERE id = ?", (item_id,))
        return self._row(row)

    def timer(self, seconds: int, label: str) -> dict[str, Any]:
        if not 1 <= seconds <= 31_536_000:
            raise ValueError("Timer seconds must be between 1 and 31,536,000.")
        return self.create(label or f"{seconds}-second timer", datetime.now(timezone.utc) + timedelta(seconds=seconds), "timer")

    def list(self) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT * FROM reminders ORDER BY due_at DESC LIMIT 200")
        return [self._row(row) for row in rows]

    def cancel(self, item_id: str) -> bool:
        row = self.db.query_one("SELECT id FROM reminders WHERE id = ? AND status = 'scheduled'", (item_id,))
        if not row:
            return False
        self.db.execute("UPDATE reminders SET status = 'cancelled' WHERE id = ?", (item_id,))
        return True

    def pop_due(self) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc).isoformat()
        with self.db.transaction() as conn:
            rows = list(conn.execute("SELECT * FROM reminders WHERE status = 'scheduled' AND due_at <= ? ORDER BY due_at LIMIT 20", (now,)).fetchall())
            for row in rows:
                conn.execute("UPDATE reminders SET status = 'delivered' WHERE id = ?", (row["id"],))
        # The SELECT predates the UPDATE; do not emit a stale "scheduled" state.
        return [{**self._row(row), "status": "delivered"} for row in rows]
