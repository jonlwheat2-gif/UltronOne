from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .config import DB_PATH, DEFAULT_SETTINGS


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


SCHEMA_VERSION = 9

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT 'New conversation',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    tool_calls TEXT,
    tool_call_id TEXT,
    name TEXT,
    metadata TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, created_at);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    error TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE TABLE IF NOT EXISTS providers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    base_url TEXT NOT NULL,
    model TEXT NOT NULL,
    encrypted_key TEXT,
    allow_private_network INTEGER NOT NULL DEFAULT 0,
    key_hint TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    tags TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'user',
    trust TEXT NOT NULL DEFAULT 'auto',
    trust_reason TEXT NOT NULL DEFAULT '',
    reviewed_at TEXT,
    reinforcement REAL NOT NULL DEFAULT 0,
    feedback_count INTEGER NOT NULL DEFAULT 0,
    feedback_signal TEXT NOT NULL DEFAULT '',
    last_feedback_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_used_at TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    id UNINDEXED,
    content,
    tags
);

CREATE TABLE IF NOT EXISTS memory_edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    target_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    relation TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 1.0,
    created_at TEXT NOT NULL,
    UNIQUE(source_id, target_id, relation)
);

CREATE TABLE IF NOT EXISTS memory_proposals (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    reason TEXT NOT NULL,
    revision TEXT NOT NULL,
    target_count INTEGER NOT NULL,
    weight REAL NOT NULL DEFAULT 1.0,
    created_at TEXT NOT NULL,
    reviewed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_memory_proposals_status ON memory_proposals(status, created_at);

CREATE TABLE IF NOT EXISTS memory_suppressions (
    content_hash TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'user',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memory_suppressions_created ON memory_suppressions(created_at);

CREATE TABLE IF NOT EXISTS memory_proposal_targets (
    proposal_id TEXT NOT NULL REFERENCES memory_proposals(id) ON DELETE CASCADE,
    memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    PRIMARY KEY(proposal_id, memory_id),
    UNIQUE(proposal_id, position)
);

CREATE TABLE IF NOT EXISTS proposals (
    id TEXT PRIMARY KEY,
    lineage_id TEXT,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    instructions TEXT NOT NULL,
    allowed_tools TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',
    source TEXT NOT NULL DEFAULT 'manual',
    version INTEGER NOT NULL DEFAULT 1,
    supersedes_id TEXT,
    superseded_by_id TEXT,
    created_at TEXT NOT NULL,
    reviewed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_proposals_status ON proposals(status);

CREATE TABLE IF NOT EXISTS desktop_features (
    feature_id TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pilot_action_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    execution_id TEXT NOT NULL,
    plan_digest TEXT NOT NULL,
    mode TEXT NOT NULL,
    action_index INTEGER NOT NULL,
    command TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    risk TEXT NOT NULL,
    status TEXT NOT NULL,
    window_handle TEXT NOT NULL DEFAULT '',
    window_title TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    completed_at TEXT,
    UNIQUE(execution_id, action_index)
);
CREATE INDEX IF NOT EXISTS idx_pilot_action_log_execution ON pilot_action_log(execution_id, action_index);
CREATE INDEX IF NOT EXISTS idx_pilot_action_log_created ON pilot_action_log(id DESC);

CREATE TABLE IF NOT EXISTS reminders (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'reminder',
    due_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'scheduled',
    recurrence_type TEXT NOT NULL DEFAULT 'none',
    recurrence_interval INTEGER NOT NULL DEFAULT 1,
    recurrence_unit TEXT NOT NULL DEFAULT 'minutes',
    recurrence_timezone TEXT NOT NULL DEFAULT 'UTC',
    recurrence_wall_time TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 1,
    last_acknowledged_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(status, due_at);

CREATE TABLE IF NOT EXISTS mcp_servers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    transport TEXT NOT NULL,
    destination TEXT NOT NULL,
    encrypted_config TEXT NOT NULL,
    credential_hint TEXT NOT NULL DEFAULT '',
    allow_private_network INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    connection_state TEXT NOT NULL DEFAULT 'disconnected',
    last_error_kind TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_connected_at TEXT
);

CREATE TABLE IF NOT EXISTS mcp_tools (
    server_id TEXT NOT NULL REFERENCES mcp_servers(id) ON DELETE CASCADE,
    remote_name TEXT NOT NULL,
    public_name TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    input_schema TEXT NOT NULL,
    output_schema TEXT,
    annotations TEXT NOT NULL DEFAULT '{}',
    definition_digest TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    discovered_revision INTEGER NOT NULL,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(server_id, remote_name)
);
CREATE INDEX IF NOT EXISTS idx_mcp_tools_server ON mcp_tools(server_id, enabled);

CREATE TABLE IF NOT EXISTS mcp_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id TEXT NOT NULL,
    server_name TEXT NOT NULL,
    event TEXT NOT NULL,
    tool_name TEXT NOT NULL DEFAULT '',
    remote_name TEXT NOT NULL DEFAULT '',
    run_id TEXT,
    session_id TEXT,
    destination TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 0,
    outcome TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mcp_audit_created ON mcp_audit(id DESC);
CREATE INDEX IF NOT EXISTS idx_mcp_audit_server ON mcp_audit(server_id, id DESC);

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT,
    session_id TEXT,
    type TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_created ON events(id DESC);
"""


class Database:
    def __init__(self, path: Path = DB_PATH) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.initialize()
        except sqlite3.DatabaseError as exc:
            # Never delete or overwrite a damaged database during startup. The
            # original remains available for forensic recovery or manual restore.
            raise RuntimeError(
                f"The local database at {self.path} could not be opened or migrated. "
                "The original file was preserved and no data was intentionally deleted. "
                "Restore a known-good backup or move the file aside before starting a fresh runtime."
            ) from exc

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=20, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self.connect() as conn:
            # sqlite3's legacy mode does not begin a transaction for SELECT or
            # DDL. Acquire the write lock explicitly so validation and update
            # are one atomic operation, including schema migrations.
            conn.execute("BEGIN IMMEDIATE")
            with conn:
                yield conn

    @staticmethod
    def _execute_schema(conn: sqlite3.Connection) -> None:
        """Execute the static schema without executescript's implicit COMMIT."""
        statement = ""
        for line in SCHEMA.splitlines(keepends=True):
            statement += line
            if sqlite3.complete_statement(statement):
                conn.execute(statement)
                statement = ""
        if statement.strip():
            conn.execute(statement)

    def initialize(self) -> None:
        with self.transaction() as conn:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version > SCHEMA_VERSION:
                raise RuntimeError(
                    f"Database schema {version} is newer than this runtime supports ({SCHEMA_VERSION}). "
                    "Upgrade ULTRON ONE before opening this data directory."
                )
            self._execute_schema(conn)
            memory_columns = {row["name"] for row in conn.execute("PRAGMA table_info(memories)")}
            if version < 2:
                # Version 1 databases predate explicit network permission and
                # memory last-used timestamps. ALTER only when the column is
                # absent so new and legacy databases converge on schema 2.
                if "last_used_at" not in memory_columns:
                    conn.execute("ALTER TABLE memories ADD COLUMN last_used_at TEXT")
                conn.execute("UPDATE memories SET last_used_at = created_at WHERE last_used_at IS NULL")
                provider_columns = {row["name"] for row in conn.execute("PRAGMA table_info(providers)")}
                if "allow_private_network" not in provider_columns:
                    conn.execute(
                        "ALTER TABLE providers ADD COLUMN allow_private_network INTEGER NOT NULL DEFAULT 0"
                    )
            if version < 3:
                # Provenance is fail-closed: rows written before trust existed
                # stay inspectable but cannot enter a model prompt until the
                # user reviews them. Never infer trust from a source label.
                had_trust = "trust" in memory_columns
                if not had_trust:
                    conn.execute("ALTER TABLE memories ADD COLUMN trust TEXT NOT NULL DEFAULT 'auto'")
                if "trust_reason" not in memory_columns:
                    conn.execute("ALTER TABLE memories ADD COLUMN trust_reason TEXT NOT NULL DEFAULT ''")
                if "reviewed_at" not in memory_columns:
                    conn.execute("ALTER TABLE memories ADD COLUMN reviewed_at TEXT")
                # Even a syntactically valid pre-v3 `trusted` value is not
                # evidence of user review. Demote every row unconditionally;
                # reopening an already migrated v3 database does not repeat it.
                conn.execute(
                    "UPDATE memories SET trust = 'auto', trust_reason = 'legacy_unreviewed', reviewed_at = NULL"
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_trust ON memories(trust)")
            if version < 4:
                # Pre-v4 word-overlap edges were never user-approved semantics.
                # Preserve them as candidates, collapsing any duplicate pair
                # safely before approved-only graph traversal is introduced.
                conn.execute(
                    "DELETE FROM memory_edges WHERE relation = 'related' AND EXISTS ("
                    "SELECT 1 FROM memory_edges AS candidate "
                    "WHERE candidate.source_id = memory_edges.source_id "
                    "AND candidate.target_id = memory_edges.target_id "
                    "AND candidate.relation = 'lexical_candidate')"
                )
                conn.execute(
                    "UPDATE memory_edges SET relation = 'lexical_candidate' WHERE relation = 'related'"
                )
                # Feedback changes ranking only; it never grants trust or
                # deletes a row. Curation proposals remain separate pending
                # records with exact, ordered targets.
                current_memory_columns = {
                    row["name"] for row in conn.execute("PRAGMA table_info(memories)")
                }
                if "reinforcement" not in current_memory_columns:
                    conn.execute("ALTER TABLE memories ADD COLUMN reinforcement REAL NOT NULL DEFAULT 0")
                if "feedback_count" not in current_memory_columns:
                    conn.execute("ALTER TABLE memories ADD COLUMN feedback_count INTEGER NOT NULL DEFAULT 0")
                if "feedback_signal" not in current_memory_columns:
                    conn.execute("ALTER TABLE memories ADD COLUMN feedback_signal TEXT NOT NULL DEFAULT ''")
                if "last_feedback_at" not in current_memory_columns:
                    conn.execute("ALTER TABLE memories ADD COLUMN last_feedback_at TEXT")
            if version < 6:
                # v6 adds only the bounded, redacted Pilot action log. The
                # static CREATE IF NOT EXISTS above upgrades existing v5 files
                # in this same transaction; no existing user table is rewritten.
                conn.execute(
                    "DELETE FROM pilot_action_log WHERE id NOT IN "
                    "(SELECT id FROM pilot_action_log ORDER BY id DESC LIMIT 5000)"
                )
            if version < 7:
                # v7 adds explicit recurrence metadata and a monotonic revision
                # to the existing durable outbox row. Existing rows remain
                # one-shot; no schedule is inferred from an old due timestamp.
                reminder_columns = {row["name"] for row in conn.execute("PRAGMA table_info(reminders)")}
                recurrence_columns = (
                    ("recurrence_type", "TEXT NOT NULL DEFAULT 'none'"),
                    ("recurrence_interval", "INTEGER NOT NULL DEFAULT 1"),
                    ("recurrence_unit", "TEXT NOT NULL DEFAULT 'minutes'"),
                    ("recurrence_timezone", "TEXT NOT NULL DEFAULT 'UTC'"),
                    ("recurrence_wall_time", "TEXT NOT NULL DEFAULT ''"),
                    ("revision", "INTEGER NOT NULL DEFAULT 1"),
                    ("last_acknowledged_at", "TEXT"),
                )
                for name, definition in recurrence_columns:
                    if name not in reminder_columns:
                        conn.execute(f"ALTER TABLE reminders ADD COLUMN {name} {definition}")
            if version < 8:
                # v8 adds append-only declarative-skill lineage metadata. Old
                # rows become independent version-1 roots; no status or live
                # registry authorization is inferred or changed.
                proposal_columns = {row["name"] for row in conn.execute("PRAGMA table_info(proposals)")}
                for name, definition in (
                    ("lineage_id", "TEXT"),
                    ("supersedes_id", "TEXT"),
                    ("superseded_by_id", "TEXT"),
                ):
                    if name not in proposal_columns:
                        conn.execute(f"ALTER TABLE proposals ADD COLUMN {name} {definition}")
                conn.execute(
                    "UPDATE proposals SET lineage_id = id WHERE lineage_id IS NULL OR lineage_id = ''"
                )
            if version < 9:
                # MCP authorization is never inferred from a legacy/imported
                # row. Existing configuration remains inspectable but disabled.
                conn.execute("UPDATE mcp_servers SET enabled = 0, connection_state = 'disconnected'")
                conn.execute("UPDATE mcp_tools SET enabled = 0")
            # This index is created after ALTER for legacy databases; putting
            # it in the static schema would fail before the new columns exist.
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_proposals_lineage_version "
                "ON proposals(lineage_id, version)"
            )
            if version < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            for migration in range(1, SCHEMA_VERSION + 1):
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                    (migration, utc_now()),
                )
            for key, value in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (key, json.dumps(value)),
                )

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return list(conn.execute(sql, params).fetchall())

    def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(sql, params).fetchone()

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        with self.transaction() as conn:
            conn.execute(sql, params)

    def get_settings(self) -> dict[str, Any]:
        rows = self.query("SELECT key, value FROM settings")
        settings = dict(DEFAULT_SETTINGS)
        for row in rows:
            try:
                settings[row["key"]] = json.loads(row["value"])
            except json.JSONDecodeError:
                settings[row["key"]] = row["value"]
        return settings

    def set_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        allowed = set(DEFAULT_SETTINGS)
        unknown = set(values) - allowed
        if unknown:
            raise ValueError(f"Unknown settings: {', '.join(sorted(unknown))}")
        with self.transaction() as conn:
            for key, value in values.items():
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, json.dumps(value)),
                )
        return self.get_settings()

    def add_event(
        self,
        type: str,
        title: str,
        detail: str = "",
        run_id: str | None = None,
        session_id: str | None = None,
        retention_limit: int | None = None,
    ) -> dict[str, Any]:
        if retention_limit is not None and (
            isinstance(retention_limit, bool)
            or not isinstance(retention_limit, int)
            or retention_limit < 1
        ):
            raise ValueError("Event retention_limit must be a positive integer.")
        event_id = None
        created_at = utc_now()
        with self.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO events(run_id, session_id, type, title, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, session_id, type, title, detail[:4000], created_at),
            )
            event_id = cur.lastrowid
            if retention_limit is not None:
                conn.execute(
                    "DELETE FROM events WHERE type = ? AND id NOT IN ("
                    "SELECT id FROM events WHERE type = ? ORDER BY id DESC LIMIT ?"
                    ")",
                    (type, type, retention_limit),
                )
        return {
            "id": event_id,
            "run_id": run_id,
            "session_id": session_id,
            "type": type,
            "title": title,
            "detail": detail[:4000],
            "created_at": created_at,
        }
