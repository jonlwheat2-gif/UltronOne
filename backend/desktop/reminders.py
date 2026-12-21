from __future__ import annotations

import uuid
from datetime import datetime, time, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..database import Database


DUE_BATCH_SIZE = 20
RECURRENCE_TYPES = {"none", "interval", "daily", "weekly"}
INTERVAL_UNITS = {"minutes", "hours", "days"}
RECURRENCE_LIMITS = {
    "minutes": 10_080,
    "hours": 168,
    "days": 365,
    "daily": 365,
    "weekly": 52,
}
MAX_CALENDAR_STEPS = 100_000


class ReminderService:
    """Durable reminders with explicit, bounded recurrence rules.

    A recurring row has only one live occurrence. It remains in the due outbox
    until acknowledgment; acknowledgment atomically moves that same row to the
    first occurrence after the acknowledgment time. Missed occurrences therefore
    coalesce instead of producing a catch-up burst.
    """

    def __init__(self, db: Database, clock: Callable[[], datetime] | None = None) -> None:
        self.db = db
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def _now(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    @staticmethod
    def _value(row: Any, key: str, default: Any) -> Any:
        return row[key] if key in row.keys() else default

    @classmethod
    def _row(cls, row: Any) -> dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "kind": row["kind"],
            "due_at": row["due_at"],
            "created_at": row["created_at"],
            "status": row["status"],
            "recurrence_type": cls._value(row, "recurrence_type", "none"),
            "recurrence_interval": cls._value(row, "recurrence_interval", 1),
            "recurrence_unit": cls._value(row, "recurrence_unit", "minutes"),
            "recurrence_timezone": cls._value(row, "recurrence_timezone", "UTC"),
            "revision": cls._value(row, "revision", 1),
            "last_acknowledged_at": cls._value(row, "last_acknowledged_at", None),
        }

    @staticmethod
    def _zone(name: Any, message: str = "Recurrence timezone must be a valid IANA timezone.") -> ZoneInfo:
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 100:
            raise ValueError(message)
        try:
            return ZoneInfo(name.strip())
        except (ZoneInfoNotFoundError, TypeError, ValueError, UnicodeError) as exc:
            raise ValueError(message) from exc

    def _settings_timezone(self, settings: dict[str, Any] | None = None) -> str:
        values = settings if settings is not None else self.db.get_settings()
        return str(values.get("timezone") or "UTC")

    @classmethod
    def _rule_from_row(cls, row: Any) -> dict[str, Any]:
        return {
            "type": cls._value(row, "recurrence_type", "none"),
            "interval": cls._value(row, "recurrence_interval", 1),
            "unit": cls._value(row, "recurrence_unit", "minutes"),
            "timezone": cls._value(row, "recurrence_timezone", "UTC"),
        }

    def _validate_recurrence(
        self,
        value: dict[str, Any] | None,
        settings: dict[str, Any] | None = None,
        existing: Any | None = None,
    ) -> dict[str, Any]:
        """Return a canonical rule, rejecting ambiguous or unbounded input."""
        base = self._rule_from_row(existing) if existing is not None else {
            "type": "none",
            "interval": 1,
            "unit": "minutes",
            "timezone": self._settings_timezone(settings),
        }
        if value is None:
            return dict(base)
        if not isinstance(value, dict):
            raise ValueError("Recurrence must be an object.")
        unknown = set(value) - {"type", "interval", "unit", "timezone"}
        if unknown:
            raise ValueError(f"Unknown recurrence fields: {', '.join(sorted(unknown))}.")

        rule = dict(base)
        for key in ("type", "interval", "unit", "timezone"):
            if key in value:
                rule[key] = value[key]
        if rule["type"] is None:
            rule["type"] = "none"
        if not isinstance(rule["type"], str):
            raise ValueError("Unknown recurrence type.")
        rule["type"] = rule["type"].strip().lower()
        if rule["type"] not in RECURRENCE_TYPES:
            raise ValueError("Recurrence type must be none, interval, daily, or weekly.")

        interval = rule["interval"]
        if not isinstance(interval, int) or isinstance(interval, bool) or interval < 1:
            raise ValueError("Recurrence interval must be a positive integer.")
        rule["interval"] = interval

        if rule["type"] == "none":
            rule["interval"] = 1
            rule["unit"] = "minutes"
        elif rule["type"] == "interval":
            if not isinstance(rule["unit"], str):
                raise ValueError("Interval recurrence unit must be minutes, hours, or days.")
            rule["unit"] = rule["unit"].strip().lower()
            if rule["unit"] not in INTERVAL_UNITS:
                raise ValueError("Interval recurrence unit must be minutes, hours, or days.")
            limit = RECURRENCE_LIMITS[rule["unit"]]
            if interval > limit:
                raise ValueError(f"Recurrence interval must be between 1 and {limit} {rule['unit']}.")
        else:
            # Calendar rules have an explicit canonical unit; an input unit is
            # not allowed to silently turn a daily rule into an elapsed rule.
            rule["unit"] = "days" if rule["type"] == "daily" else "weeks"
            limit = RECURRENCE_LIMITS[rule["type"]]
            if interval > limit:
                raise ValueError(f"Recurrence interval must be between 1 and {limit} for {rule['type']} rules.")

        timezone_name = rule["timezone"]
        if timezone_name is None:
            timezone_name = self._settings_timezone(settings)
        if not isinstance(timezone_name, str):
            raise ValueError("Recurrence timezone must be a valid IANA timezone.")
        timezone_name = timezone_name.strip()
        try:
            self._zone(timezone_name)
        except ValueError:
            # A one-shot row does not use its stored recurrence zone. Preserve
            # legacy one-shot edits even if an old settings value was invalid,
            # but never accept an invalid zone for an actual recurring rule or
            # an explicitly supplied zone.
            if rule["type"] != "none" or "timezone" in value:
                raise
            timezone_name = "UTC"
        rule["timezone"] = timezone_name
        return rule

    @staticmethod
    def _localize(naive: datetime, zone: ZoneInfo) -> datetime:
        """Resolve a local wall time using the documented DST policy.

        Valid ambiguous times use the earlier UTC instant (normally fold=0).
        For a spring-forward gap, the fold=0 round trip moves forward by the
        gap (for example 02:30 becomes 03:30), rather than silently choosing a
        different offset. The original wall time is stored separately by the
        calendar scheduler so the following day can return to that wall time.
        """
        naive = naive.replace(tzinfo=None)
        candidates: set[datetime] = set()
        round_trips: list[tuple[datetime, datetime]] = []
        for fold in (0, 1):
            aware = naive.replace(tzinfo=zone, fold=fold)
            utc_value = aware.astimezone(timezone.utc)
            back = utc_value.astimezone(zone)
            round_trips.append((utc_value, back))
            if back.replace(tzinfo=None) == naive and back.fold == fold:
                candidates.add(utc_value)
        if candidates:
            return min(candidates)

        # round_trips is fold=0 then fold=1. Prefer the fold=0 round trip
        # when it moves forward, matching the documented gap policy exactly.
        forward = next((utc_value for utc_value, back in round_trips if back.replace(tzinfo=None) > naive), None)
        if forward is not None:
            return forward
        raise ValueError("The local recurrence time could not be resolved in its timezone.")

    def _due_utc(
        self,
        due_at: datetime,
        zone_name: str | None = None,
        settings: dict[str, Any] | None = None,
        recurring: bool = False,
    ) -> datetime:
        if not isinstance(due_at, datetime):
            raise ValueError("A valid due time is required.")
        if due_at.tzinfo is None:
            name = zone_name or self._settings_timezone(settings)
            zone = self._zone(name, "The configured timezone is not a valid IANA timezone.")
            if recurring:
                due_utc = self._localize(due_at, zone)
            else:
                due_utc = due_at.replace(tzinfo=zone).astimezone(timezone.utc)
        else:
            due_utc = due_at.astimezone(timezone.utc)
        now = self._now()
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

    def _wall_time(self, due_at: datetime, due_utc: datetime, rule: dict[str, Any]) -> str:
        if rule["type"] not in {"daily", "weekly"}:
            return ""
        zone = self._zone(rule["timezone"])
        # For a naive gap time, retain the requested wall time rather than the
        # shifted instant so the next calendar occurrence can return to it.
        local = due_at if due_at.tzinfo is None else due_utc.astimezone(zone)
        return local.time().replace(tzinfo=None).isoformat()

    def _stored_wall_time(self, row: Any, due_utc: datetime, rule: dict[str, Any]) -> time:
        raw = self._value(row, "recurrence_wall_time", "")
        if raw:
            try:
                parsed = time.fromisoformat(str(raw))
                return parsed.replace(tzinfo=None)
            except ValueError:
                pass
        return due_utc.astimezone(self._zone(rule["timezone"])).time().replace(tzinfo=None)

    @staticmethod
    def _as_utc(value: str) -> datetime:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    def _next_occurrence(self, row: Any, now: datetime) -> datetime:
        """Calculate one future occurrence, coalescing all missed occurrences."""
        rule = self._rule_from_row(row)
        due = self._as_utc(row["due_at"])
        now = now.astimezone(timezone.utc)
        if rule["type"] == "interval":
            unit = rule["unit"]
            if unit not in INTERVAL_UNITS:
                raise ValueError("The stored interval recurrence unit is invalid.")
            interval = rule["interval"]
            if not isinstance(interval, int) or isinstance(interval, bool) or not 1 <= interval <= RECURRENCE_LIMITS[unit]:
                raise ValueError("The stored interval recurrence is invalid.")
            delta = timedelta(**{unit: interval})
            # Floor division skips all elapsed occurrences in constant time;
            # the strict +1 also handles acknowledgment exactly at a boundary.
            steps = max(1, (now - due) // delta + 1)
            candidate = due + steps * delta
            while candidate <= now or candidate <= due:
                steps += 1
                candidate = due + steps * delta
            return candidate

        if rule["type"] not in {"daily", "weekly"}:
            raise ValueError("The stored recurrence rule is invalid.")
        interval = rule["interval"]
        limit = RECURRENCE_LIMITS[rule["type"]]
        if not isinstance(interval, int) or isinstance(interval, bool) or not 1 <= interval <= limit:
            raise ValueError("The stored calendar recurrence is invalid.")
        zone = self._zone(rule["timezone"])
        wall_time = self._stored_wall_time(row, due, rule)
        interval_days = interval if rule["type"] == "daily" else interval * 7
        local_due = due.astimezone(zone)
        local_now = now.astimezone(zone)
        elapsed_days = (local_now.date() - local_due.date()).days
        steps = max(1, elapsed_days // interval_days)
        for _ in range(MAX_CALENDAR_STEPS):
            target_date = local_due.date() + timedelta(days=steps * interval_days)
            candidate = self._localize(datetime.combine(target_date, wall_time), zone)
            if candidate > due and candidate > now:
                return candidate
            steps += 1
        raise ValueError("The recurrence is too far behind; edit or cancel the reminder.")

    def create(
        self,
        title: str,
        due_at: datetime,
        kind: str = "reminder",
        recurrence: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        title = self._title(title)
        if kind not in {"reminder", "timer"}:
            raise ValueError("Unknown reminder kind.")
        settings = self.db.get_settings()
        rule = self._validate_recurrence(recurrence, settings)
        recurring = rule["type"] != "none"
        zone_name = rule["timezone"] if recurring or (recurrence and "timezone" in recurrence) else None
        due_utc = self._due_utc(due_at, zone_name, settings, recurring)
        wall_time = self._wall_time(due_at, due_utc, rule)
        item_id = uuid.uuid4().hex
        created = self._now().isoformat()
        self.db.execute(
            "INSERT INTO reminders("
            "id, title, kind, due_at, created_at, status, recurrence_type, "
            "recurrence_interval, recurrence_unit, recurrence_timezone, "
            "recurrence_wall_time, revision, last_acknowledged_at"
            ") VALUES (?, ?, ?, ?, ?, 'scheduled', ?, ?, ?, ?, ?, 1, NULL)",
            (
                item_id, title, kind, due_utc.isoformat(), created,
                rule["type"], rule["interval"], rule["unit"], rule["timezone"], wall_time,
            ),
        )
        row = self.db.query_one("SELECT * FROM reminders WHERE id = ?", (item_id,))
        return self._row(row)

    def timer(self, seconds: int, label: str) -> dict[str, Any]:
        if not isinstance(seconds, int) or isinstance(seconds, bool) or not 1 <= seconds <= 31_536_000:
            raise ValueError("Timer seconds must be between 1 and 31,536,000.")
        return self.create(label or f"{seconds}-second timer", self._now() + timedelta(seconds=seconds), "timer")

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

    def edit(
        self,
        item_id: str,
        title: str,
        due_at: datetime,
        recurrence: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        title = self._title(title)
        settings = self.db.get_settings()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM reminders WHERE id = ? AND status IN ('scheduled', 'due')",
                (item_id,),
            ).fetchone()
            if row is None:
                return None
            old_rule = self._rule_from_row(row)
            rule = self._validate_recurrence(recurrence, settings, row) if recurrence is not None else old_rule
            recurring = rule["type"] != "none"
            explicit_zone = recurrence is not None and "timezone" in recurrence
            zone_name = rule["timezone"] if recurring or explicit_zone else None
            due_utc = self._due_utc(due_at, zone_name, settings, recurring)
            old_due = self._as_utc(row["due_at"])
            due_changed = due_utc != old_due
            if (
                rule["type"] in {"daily", "weekly"}
                and old_rule["type"] in {"daily", "weekly"}
                and old_rule["timezone"] == rule["timezone"]
                and not due_changed
            ):
                # Title/frequency-only edits retain the original wall-time
                # anchor, including after a DST gap adjustment.
                wall_time = self._value(row, "recurrence_wall_time", "") or self._wall_time(due_at, due_utc, rule)
            else:
                # Due/timezone/rule-type edits and snoozes explicitly re-anchor.
                wall_time = self._wall_time(due_at, due_utc, rule)
            conn.execute(
                "UPDATE reminders SET title = ?, due_at = ?, status = 'scheduled', "
                "recurrence_type = ?, recurrence_interval = ?, recurrence_unit = ?, "
                "recurrence_timezone = ?, recurrence_wall_time = ?, revision = revision + 1 "
                "WHERE id = ? AND status IN ('scheduled', 'due')",
                (
                    title, due_utc.isoformat(), rule["type"], rule["interval"], rule["unit"],
                    rule["timezone"], wall_time, item_id,
                ),
            )
            updated = conn.execute("SELECT * FROM reminders WHERE id = ?", (item_id,)).fetchone()
        return self._row(updated)

    def snooze(self, item_id: str, minutes: int) -> dict[str, Any] | None:
        if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= 10_080:
            raise ValueError("Snooze minutes must be between 1 and 10,080.")
        due_utc = self._now() + timedelta(minutes=minutes)
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM reminders WHERE id = ? AND status IN ('scheduled', 'due')",
                (item_id,),
            ).fetchone()
            if row is None:
                return None
            rule = self._rule_from_row(row)
            wall_time = self._wall_time(due_utc, due_utc, rule)
            changed = conn.execute(
                "UPDATE reminders SET due_at = ?, status = 'scheduled', recurrence_wall_time = ?, "
                "revision = revision + 1 WHERE id = ? AND status IN ('scheduled', 'due')",
                (due_utc.isoformat(), wall_time, item_id),
            )
            if changed.rowcount != 1:
                return None
            updated = conn.execute("SELECT * FROM reminders WHERE id = ?", (item_id,)).fetchone()
        return self._row(updated)

    def cancel(self, item_id: str) -> bool:
        with self.db.transaction() as conn:
            changed = conn.execute(
                "UPDATE reminders SET status = 'cancelled', revision = revision + 1 "
                "WHERE id = ? AND status IN ('scheduled', 'due')",
                (item_id,),
            )
            return changed.rowcount == 1

    def acknowledge(self, item_id: str) -> dict[str, Any] | None:
        """Acknowledge one due occurrence and atomically claim any next occurrence."""
        now = self._now()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM reminders WHERE id = ? AND status = 'due'", (item_id,)
            ).fetchone()
            if row is None:
                return None
            rule = self._rule_from_row(row)
            if rule["type"] == "none":
                next_due = row["due_at"]
                next_status = "delivered"
                wall_time = self._value(row, "recurrence_wall_time", "")
            else:
                next_due = self._next_occurrence(row, now).isoformat()
                next_status = "scheduled"
                # Calendar acknowledgment preserves the wall-time anchor;
                # fixed intervals simply retain their elapsed-time phase.
                wall_time = self._value(row, "recurrence_wall_time", "")
            changed = conn.execute(
                "UPDATE reminders SET status = ?, due_at = ?, recurrence_wall_time = ?, "
                "last_acknowledged_at = ?, revision = revision + 1 "
                "WHERE id = ? AND status = 'due'",
                (next_status, next_due, wall_time, now.isoformat(), item_id),
            )
            if changed.rowcount != 1:
                return None
            updated = conn.execute("SELECT * FROM reminders WHERE id = ?", (item_id,)).fetchone()
        return self._row(updated)

    def _activity(self, conn: Any, row: Any) -> dict[str, Any]:
        """Insert the one history record for a scheduled→due transition."""
        created_at = self._now().isoformat()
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
        now = self._now().isoformat()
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
                    "UPDATE reminders SET status = 'due', revision = revision + 1 "
                    "WHERE id = ? AND status = 'scheduled'",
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
