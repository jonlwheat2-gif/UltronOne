from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..database import Database, utc_now


DUE_BATCH_SIZE = 20


class ReminderService:
    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _row(row: Any) -> dict[str, Any]:
        return {
            "id": row["id"], "title": row["title"], "kind": row["kind"],
            "due_at": row["due_at"], "created_at": row["created_at"], "status": row["status"],
        }

    def _due_utc(self, due_at: datetime) -> datetime:
        settings = self.db.get_settings()
        if due_at.tzinfo is None:
            try:
                due_at = due_at.replace(tzinfo=ZoneInfo(str(settings.get("timezone") or "UTC")))
            except ZoneInfoNotFoundError as exc:
                raise ValueError("The configured timezone is not a valid IANA timezone.") from exc
        due_utc = due_at.astimezone(timezone.utc)
        now = datetime.now(timezone.utc)
        if due_utc <= now:
            raise ValueError("The due time must be in the future.")
        if due_utc > now + timedelta(days=365 * 5):
            raise ValueError("Reminders cannot be more than five years in the future.")
        return due_utc

    @staticmethod
    def _title(title: str) -> str:
        title = (title or "").strip()
        if not 1 <= len(title) <= 200:
            raise ValueError("Reminder title must contain 1–200 characters.")
        return title

    def create(self, title: str, due_at: datetime, kind: str = "reminder") -> dict[str, Any]:
        title = self._title(title)
        if kind not in {"reminder", "timer"}:
            raise ValueError("Unknown reminder kind.")
        due_utc = self._due_utc(due_at)
        item_id = uuid.uuid4().hex
        created = utc_now()
        self.db.execute(
            "INSERT INTO reminders(id, title, kind, due_at, created_at, status) VALUES (?, ?, ?, ?, ?, 'scheduled')",
            (item_id, title, kind, due_utc.isoformat(), created),
        )
        row = self.db.query_one("SELECT * FROM reminders WHERE id = ?", (item_id,))
        return self._row(row)

    def timer(self, seconds: int, label: str) -> dict[str, Any]:
        if not isinstance(seconds, int) or isinstance(seconds, bool) or not 1 <= seconds <= 31_536_000:
            raise ValueError("Timer seconds must be between 1 and 31,536,000.")
        return self.create(label or f"{seconds}-second timer", datetime.now(timezone.utc) + timedelta(seconds=seconds), "timer")

    def list(self) -> list[dict[str, Any]]:
        # Due work is shown first so a large future schedule cannot hide the
        # persistent outbox from the recovery UI.
        rows = self.db.query(
            "SELECT * FROM reminders ORDER BY CASE status WHEN 'due' THEN 0 "
            "WHEN 'scheduled' THEN 1 ELSE 2 END, due_at DESC LIMIT 200"
        )
        return [self._row(row) for row in rows]

    def due(self) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM reminders WHERE status = 'due' ORDER BY due_at, id LIMIT 200"
        )
        return [self._row(row) for row in rows]

    def get(self, item_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM reminders WHERE id = ?", (item_id,))
        return self._row(row) if row else None

    def edit(self, item_id: str, title: str, due_at: datetime) -> dict[str, Any] | None:
        title = self._title(title)
        due_utc = self._due_utc(due_at)
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM reminders WHERE id = ? AND status IN ('scheduled', 'due')",
                (item_id,),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE reminders SET title = ?, due_at = ?, status = 'scheduled' WHERE id = ?",
                (title, due_utc.isoformat(), item_id),
            )
            updated = conn.execute("SELECT * FROM reminders WHERE id = ?", (item_id,)).fetchone()
        return self._row(updated)

    def snooze(self, item_id: str, minutes: int) -> dict[str, Any] | None:
        if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= 10_080:
            raise ValueError("Snooze minutes must be between 1 and 10,080.")
        due_utc = datetime.now(timezone.utc) + timedelta(minutes=minutes)
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM reminders WHERE id = ? AND status IN ('scheduled', 'due', 'delivered')",
                (item_id,),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE reminders SET due_at = ?, status = 'scheduled' WHERE id = ?",
                (due_utc.isoformat(), item_id),
            )
            updated = conn.execute("SELECT * FROM reminders WHERE id = ?", (item_id,)).fetchone()
        return self._row(updated)

    def cancel(self, item_id: str) -> bool:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT id FROM reminders WHERE id = ? AND status IN ('scheduled', 'due')",
                (item_id,),
            ).fetchone()
            if not row:
                return False
            conn.execute("UPDATE reminders SET status = 'cancelled' WHERE id = ?", (item_id,))
        return True

    def acknowledge(self, item_id: str) -> dict[str, Any] | None:
        """Mark an item delivered only after a user explicitly acknowledges it."""
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM reminders WHERE id = ? AND status = 'due'", (item_id,)
            ).fetchone()
            if row is None:
                return None
            conn.execute("UPDATE reminders SET status = 'delivered' WHERE id = ?", (item_id,))
            updated = conn.execute("SELECT * FROM reminders WHERE id = ?", (item_id,)).fetchone()
        return self._row(updated)

    @staticmethod
    def _activity(conn: Any, row: Any) -> dict[str, Any]:
        """Insert the one history record for a scheduled→due transition."""
        created_at = utc_now()
        title = f"{row['kind'].title()} due · {row['title']}"
        cursor = conn.execute(
            "INSERT INTO events(run_id, session_id, type, title, detail, created_at) "
            "VALUES (NULL, NULL, 'reminder_due', ?, ?, ?)",
            (title, row["due_at"], created_at),
        )
        return {
            "id": cursor.lastrowid,
            "run_id": None,
            "session_id": None,
            "type": "reminder_due",
            "title": title,
            "detail": row["due_at"],
            "created_at": created_at,
        }

    def pop_due(self) -> list[dict[str, Any]]:
        """Return a bounded persistent outbox, including unacknowledged retries.

        Newly due rows are prioritized so a full retry batch cannot postpone
        their first delivery indefinitely. The activity insert and status
        transition commit together; a retry never creates another history row.
        The optional ``activity`` member is internal to the runtime watcher.
        """
        now = datetime.now(timezone.utc).isoformat()
        with self.db.transaction() as conn:
            new_rows = list(conn.execute(
                "SELECT * FROM reminders WHERE status = 'scheduled' AND due_at <= ? "
                "ORDER BY due_at, id LIMIT ?",
                (now, DUE_BATCH_SIZE),
            ).fetchall())
            result: list[dict[str, Any]] = []
            new_ids: set[str] = set()
            for row in new_rows:
                # The immediate transaction serializes this transition with
                # editors, acknowledgments, cancellation, and other watchers.
                changed = conn.execute(
                    "UPDATE reminders SET status = 'due' WHERE id = ? AND status = 'scheduled'",
                    (row["id"],),
                )
                if changed.rowcount != 1:
                    continue
                updated = conn.execute(
                    "SELECT * FROM reminders WHERE id = ?", (row["id"],)
                ).fetchone()
                new_ids.add(row["id"])
                result.append({**self._row(updated), "activity": self._activity(conn, updated)})

            remaining = DUE_BATCH_SIZE - len(result)
            if remaining:
                # New rows are already in result. Fill unused slots with the
                # oldest retries; all due rows remain in SQLite regardless of
                # whether they fit in this particular broadcast batch.
                if new_ids:
                    placeholders = ",".join("?" for _ in new_ids)
                    retry_rows = list(conn.execute(
                        f"SELECT * FROM reminders WHERE status = 'due' "
                        f"AND id NOT IN ({placeholders}) ORDER BY due_at, id LIMIT ?",
                        (*new_ids, remaining),
                    ).fetchall())
                else:
                    retry_rows = list(conn.execute(
                        "SELECT * FROM reminders WHERE status = 'due' "
                        "ORDER BY due_at, id LIMIT ?",
                        (remaining,),
                    ).fetchall())
                result.extend(self._row(row) for row in retry_rows)
        return result
