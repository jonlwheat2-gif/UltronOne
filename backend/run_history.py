"""Bounded, metadata-only agent run history over the existing local tables.

Run rows remain authoritative for status. Journal entries use the existing events
store, but are excluded from the general activity feed and neutral data export.
No prompt, tool argument, tool result, credential, or raw exception is accepted
by this module's journal writer or returned by its read models.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Iterable

from .database import Database, utc_now

logger = logging.getLogger(__name__)

JOURNAL_TYPE = "run_journal"
JOURNAL_VERSION = 1
DEFAULT_JOURNAL_LIMIT = 5_000
DEFAULT_RUN_JOURNAL_LIMIT = 100
DEFAULT_HISTORY_LIMIT = 50
MAX_HISTORY_LIMIT = 100

RUN_STATUSES = {"running", "awaiting_approval", "completed", "cancelled", "failed"}

JOURNAL_TITLES = {
    "run_started": "Run started",
    "provider_selected": "Provider selected",
    "approval_requested": "Exact tool plan awaiting approval",
    "approval_decided": "Tool plan decision recorded",
    "provider_fallback": "Provider fallback before tool execution",
    "tool_started": "Tool execution started",
    "tool_completed": "Tool execution finished",
    "cancel_requested": "Run cancellation requested",
    "run_completed": "Run completed",
    "run_cancelled": "Run cancelled",
    "run_failed": "Run failed",
    "runtime_restarted": "Runtime restart recovery",
}

# Each kind has an explicit read/write allowlist. In particular, never replace
# this with a generic data passthrough: the stored JSON is not a trust boundary.
JOURNAL_FIELDS = {
    "run_started": {"status"},
    "provider_selected": {"provider", "model"},
    "approval_requested": {"call_count", "tool_names"},
    "approval_decided": {"decision", "call_count"},
    "provider_fallback": {"provider", "model", "before_tools"},
    "tool_started": {"tool"},
    "tool_completed": {"tool", "status"},
    "cancel_requested": {"source"},
    "run_completed": {"status"},
    "run_cancelled": {"reason"},
    "run_failed": {"error_kind"},
    "runtime_restarted": {"error_kind", "authorization_resumed"},
}

# Damaged or older payloads must not turn fixed lifecycle facts into contrary
# claims. These rules complement, rather than replace, the per-kind allowlist.
JOURNAL_VALUE_RULES: dict[tuple[str, str], tuple[type, frozenset[Any]]] = {
    ("run_started", "status"): (str, frozenset({"running"})),
    ("approval_decided", "decision"): (
        str, frozenset({"approved", "rejected", "expired", "cancelled"})
    ),
    ("provider_fallback", "before_tools"): (bool, frozenset({True})),
    ("tool_completed", "status"): (str, frozenset({"completed", "error"})),
    ("run_completed", "status"): (str, frozenset({"completed"})),
    ("runtime_restarted", "authorization_resumed"): (bool, frozenset({False})),
}

RUN_COLUMNS = "id, session_id, status, provider, model, created_at, completed_at"


def _bounded_text(value: Any, limit: int = 200) -> str | None:
    if not isinstance(value, str):
        return None
    return value[:limit]


def _bounded_int(value: Any, maximum: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
        return None
    return value


def _value_allowed(kind: str, key: str, value: Any) -> bool:
    rule = JOURNAL_VALUE_RULES.get((kind, key))
    if rule is None:
        return True
    expected_type, allowed = rule
    return type(value) is expected_type and value in allowed


class RunHistoryStore:
    def __init__(
        self,
        db: Database,
        *,
        journal_limit: int = DEFAULT_JOURNAL_LIMIT,
        run_journal_limit: int = DEFAULT_RUN_JOURNAL_LIMIT,
    ) -> None:
        for name, value in (
            ("journal_limit", journal_limit),
            ("run_journal_limit", run_journal_limit),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer.")
        if run_journal_limit > journal_limit:
            raise ValueError("run_journal_limit cannot exceed journal_limit.")
        self.db = db
        self.journal_limit = journal_limit
        self.run_journal_limit = run_journal_limit

    def record(
        self,
        run_id: str,
        session_id: str,
        kind: str,
        *,
        status: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        call_count: int | None = None,
        tool_names: Iterable[str] | None = None,
        decision: str | None = None,
        before_tools: bool | None = None,
        tool: str | None = None,
        source: str | None = None,
        reason: str | None = None,
        error_kind: str | None = None,
        authorization_resumed: bool | None = None,
    ) -> bool:
        """Best-effort journal write; observability must never weaken cancellation."""
        if kind not in JOURNAL_FIELDS:
            raise ValueError(f"Unknown run journal kind: {kind}")
        candidates: dict[str, Any] = {
            "status": _bounded_text(status, 32),
            "provider": _bounded_text(provider),
            "model": _bounded_text(model),
            "call_count": _bounded_int(call_count, 8),
            "decision": _bounded_text(decision, 32),
            "before_tools": before_tools if isinstance(before_tools, bool) else None,
            "tool": _bounded_text(tool),
            "source": _bounded_text(source, 32),
            "reason": _bounded_text(reason, 32),
            "error_kind": _bounded_text(error_kind, 32),
            "authorization_resumed": (
                authorization_resumed if isinstance(authorization_resumed, bool) else None
            ),
        }
        if tool_names is not None:
            names = [_bounded_text(name) for name in tool_names]
            candidates["tool_names"] = [name for name in names if name is not None][:8]
        data = {
            key: value
            for key, value in candidates.items()
            if key in JOURNAL_FIELDS[kind] and value is not None
        }
        missing = JOURNAL_FIELDS[kind] - set(data)
        if missing:
            raise ValueError(f"Missing required {kind} journal fields: {sorted(missing)}")
        invalid = sorted(
            key for key, value in data.items() if not _value_allowed(kind, key, value)
        )
        if invalid:
            raise ValueError(f"Invalid {kind} journal fields: {invalid}")
        payload = json.dumps(
            {"version": JOURNAL_VERSION, "kind": kind, "data": data},
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        try:
            with self.db.transaction() as conn:
                cursor = conn.execute(
                    "INSERT INTO events(run_id, session_id, type, title, detail, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (run_id, session_id, JOURNAL_TYPE, JOURNAL_TITLES[kind], payload, utc_now()),
                )
                event_id = cursor.lastrowid
                # Both retention rules commit with the insert. IDs, rather than
                # timestamps, give deterministic ordering for equal-time events.
                conn.execute(
                    "DELETE FROM events WHERE type = ? AND run_id = ? AND id NOT IN ("
                    "SELECT id FROM events WHERE type = ? AND run_id = ? ORDER BY id DESC LIMIT ?"
                    ")",
                    (JOURNAL_TYPE, run_id, JOURNAL_TYPE, run_id, self.run_journal_limit),
                )
                conn.execute(
                    "DELETE FROM events WHERE type = ? AND id NOT IN ("
                    "SELECT id FROM events WHERE type = ? ORDER BY id DESC LIMIT ?"
                    ")",
                    (JOURNAL_TYPE, JOURNAL_TYPE, self.journal_limit),
                )
            return bool(event_id)
        except Exception:
            # In particular, a full or damaged journal database must not prevent
            # a user cancellation or change an approval/provider decision.
            logger.exception("Could not record %s journal for run %s", kind, run_id)
            return False

    @staticmethod
    def _run_row(row: Any, active_run_ids: set[str] | None = None) -> dict[str, Any]:
        status = row["status"] if row["status"] in RUN_STATUSES else "unknown"
        return {
            "id": row["id"],
            "session_id": row["session_id"],
            "status": status,
            "provider": row["provider"] or "",
            "model": row["model"] or "",
            "created_at": row["created_at"],
            "completed_at": row["completed_at"],
            "active": row["id"] in (active_run_ids or set()),
        }

    @staticmethod
    def _decode_entry(row: Any) -> tuple[dict[str, Any] | None, bool]:
        """Return a sanitized entry and whether the stored payload was invalid."""
        try:
            payload = json.loads(row["detail"])
            if (
                not isinstance(payload, dict)
                or type(payload.get("version")) is not int
                or payload.get("version") != JOURNAL_VERSION
            ):
                return None, True
            kind = payload.get("kind")
            raw = payload.get("data")
            if kind not in JOURNAL_FIELDS or not isinstance(raw, dict):
                return None, True
            data: dict[str, Any] = {}
            for key in JOURNAL_FIELDS[kind]:
                if key not in raw:
                    continue
                value = raw[key]
                if key in {"call_count"}:
                    value = _bounded_int(value, 8)
                elif key in {"before_tools", "authorization_resumed"}:
                    value = value if isinstance(value, bool) else None
                elif key == "tool_names":
                    if not isinstance(value, list):
                        value = None
                    else:
                        value = [_bounded_text(item) for item in value[:8]]
                        value = [item for item in value if item is not None]
                else:
                    value = _bounded_text(value, 200 if key in {"provider", "model", "tool"} else 32)
                if value is not None and not _value_allowed(kind, key, value):
                    value = None
                if value is not None:
                    data[key] = value
            if JOURNAL_FIELDS[kind] - set(data):
                return None, True
            return {
                "id": row["id"],
                "kind": kind,
                "title": JOURNAL_TITLES[kind],
                "created_at": row["created_at"],
                "data": data,
            }, False
        except (TypeError, ValueError, json.JSONDecodeError):
            return None, True

    def _entries(self, run_id: str) -> tuple[list[dict[str, Any]], bool, int]:
        rows = self.db.query(
            "SELECT id, detail, created_at FROM events "
            "WHERE run_id = ? AND type = ? ORDER BY id DESC LIMIT ?",
            (run_id, JOURNAL_TYPE, self.run_journal_limit + 1),
        )
        truncated = len(rows) > self.run_journal_limit
        entries: list[dict[str, Any]] = []
        invalid = 0
        for row in reversed(rows[: self.run_journal_limit]):
            entry, was_invalid = self._decode_entry(row)
            if was_invalid:
                invalid += 1
            if entry is not None:
                entries.append(entry)
        return entries, truncated, invalid

    def list(
        self,
        *,
        limit: int = DEFAULT_HISTORY_LIMIT,
        offset: int = 0,
        active_run_ids: set[str] | None = None,
    ) -> dict[str, Any]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_HISTORY_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_HISTORY_LIMIT}.")
        if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= 10_000:
            raise ValueError("offset must be between 0 and 10,000.")
        rows = self.db.query(
            f"SELECT {RUN_COLUMNS}, "
            "(SELECT COUNT(*) FROM events WHERE run_id = runs.id AND type = ?) AS journal_entries "
            "FROM runs ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
            (JOURNAL_TYPE, limit, offset),
        )
        total = int(self.db.query_one("SELECT COUNT(*) AS count FROM runs")["count"])
        runs = []
        for row in rows:
            item = self._run_row(row, active_run_ids)
            item["journal_entries"] = int(row["journal_entries"])
            item["error_kind"] = None
            runs.append(item)
        # Only terminal categories are lifted into the list; raw run.error is
        # deliberately neither selected nor consulted.
        if runs:
            ids = [item["id"] for item in runs]
            placeholders = ",".join("?" for _ in ids)
            journal_rows = self.db.query(
                "SELECT run_id, detail, id, created_at FROM events WHERE type = ? "
                f"AND run_id IN ({placeholders}) ORDER BY id DESC",
                (JOURNAL_TYPE, *ids),
            )
            by_run = {item["id"]: item for item in runs}
            resolved: set[str] = set()
            for row in journal_rows:
                run_id = row["run_id"]
                if run_id in resolved or by_run[run_id]["status"] != "failed":
                    continue
                entry, invalid = self._decode_entry(row)
                if invalid or entry is None:
                    continue
                if entry["kind"] == "run_failed":
                    by_run[run_id]["error_kind"] = entry["data"].get("error_kind") or "unexpected"
                    resolved.add(run_id)
                elif entry["kind"] == "runtime_restarted":
                    by_run[run_id]["error_kind"] = "restart"
                    resolved.add(run_id)
        return {
            "runs": runs,
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": offset + len(runs) < total,
            "journal_limit": self.journal_limit,
            "run_journal_limit": self.run_journal_limit,
            "note": "Metadata only. Prompts, tool arguments/results, credentials, and raw errors are omitted. Journal writes are best effort; run status is authoritative.",
        }

    def detail(self, run_id: str, *, active: bool = False) -> dict[str, Any] | None:
        row = self.db.query_one(
            f"SELECT {RUN_COLUMNS}, "
            "(SELECT COUNT(*) FROM events WHERE run_id = runs.id AND type = ?) AS journal_entries "
            "FROM runs WHERE id = ?",
            (JOURNAL_TYPE, run_id),
        )
        if row is None:
            return None
        run = self._run_row(row, {run_id} if active else set())
        run["journal_entries"] = int(row["journal_entries"])
        entries, truncated, invalid = self._entries(run_id)
        retained_journal_rows = int(self.db.query_one(
            "SELECT COUNT(*) AS count FROM events WHERE type = ?", (JOURNAL_TYPE,)
        )["count"])
        # Reaching either cap means older entries may have been removed. The
        # current row count cannot prove whether a deletion already occurred,
        # so completeness is deliberately conservative at the boundary.
        retention_may_have_truncated = (
            truncated
            or int(row["journal_entries"]) >= self.run_journal_limit
            or retained_journal_rows >= self.journal_limit
        )
        error_kind = None
        if run["status"] == "failed":
            for entry in reversed(entries):
                if entry["kind"] == "run_failed":
                    error_kind = entry["data"].get("error_kind") or "unexpected"
                    break
                if entry["kind"] == "runtime_restarted":
                    error_kind = "restart"
                    break
        run["error_kind"] = error_kind
        # No journal means no basis for complete tool accounting. When entries
        # exist, this flag means no *known* retention/readability gap; best-effort
        # writes can still be missing and this is never a side-effect audit.
        counts_complete = bool(entries) and not retention_may_have_truncated and invalid == 0
        tools = self._tool_counts(entries, active=active, complete=counts_complete)
        return {
            "run": run,
            "journal": entries,
            "tools": tools,
            "journal_available": bool(entries) or invalid > 0,
            "journal_truncated": retention_may_have_truncated,
            "counts_complete": counts_complete,
            "invalid_journal_entries": invalid,
            "note": "No conversation content, exact arguments, tool results, credentials, raw errors, or pending authorization are included. A started tool without a retained finish is outcome unknown after termination; do not retry it automatically. counts_complete means no known retention/readability gap, not guaranteed write completeness or a side-effect audit.",
        }

    @staticmethod
    def _tool_counts(entries: list[dict[str, Any]], *, active: bool, complete: bool) -> list[dict[str, Any]]:
        counts: dict[str, dict[str, Any]] = {}
        for entry in entries:
            kind = entry["kind"]
            if kind not in {"tool_started", "tool_completed"}:
                continue
            name = entry["data"].get("tool")
            if not name:
                continue
            item = counts.setdefault(name, {
                "name": name,
                "started": 0,
                "completed": 0,
                "failed": 0,
                "in_progress": 0,
                "outcome_unknown": 0,
            })
            if kind == "tool_started":
                item["started"] += 1
            elif entry["data"].get("status") == "completed":
                item["completed"] += 1
            else:
                item["failed"] += 1
        result = []
        for item in counts.values():
            unfinished = max(0, item["started"] - item["completed"] - item["failed"])
            if complete and active:
                item["in_progress"] = unfinished
            elif complete:
                item["outcome_unknown"] = unfinished
            result.append(item)
        return sorted(result, key=lambda item: item["name"])
