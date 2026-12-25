from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

import backend.main as main
from backend.data_lifecycle import DataLifecycle
from backend.database import SCHEMA_VERSION, Database
from backend.memory import MemoryStore
from backend.memory_curation import MemoryCurator
from backend.providers.telemetry import EVENT_TYPE, ProviderTelemetry
from backend.security import CredentialVault


def add_session(db: Database, session_id: str, timestamp: str) -> None:
    db.execute(
        "INSERT INTO sessions(id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
        (session_id, session_id, timestamp, timestamp),
    )


def test_schema_six_migrates_legacy_columns_and_preserves_data(tmp_path) -> None:
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE memories (
            id TEXT PRIMARY KEY, content TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '[]',
            source TEXT NOT NULL DEFAULT 'user', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE providers (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, base_url TEXT NOT NULL,
            model TEXT NOT NULL, encrypted_key TEXT, key_hint TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        INSERT INTO memories(id, content, tags, source, created_at, updated_at)
        VALUES ('legacy-memory', 'Legacy retained fact', '[]', 'user', '2024-01-01T00:00:00+00:00', '2024-01-01T00:00:00+00:00');
        PRAGMA user_version = 1;
        """
    )
    conn.close()

    db = Database(path)
    assert db.query_one("PRAGMA user_version")[0] == SCHEMA_VERSION
    memory = db.query_one("SELECT * FROM memories WHERE id = 'legacy-memory'")
    assert memory["content"] == "Legacy retained fact"
    assert memory["last_used_at"] == memory["created_at"]
    assert memory["trust"] == "auto"
    assert memory["trust_reason"] == "legacy_unreviewed"
    assert memory["reviewed_at"] is None
    assert MemoryStore(db).recall("Legacy retained") == []
    provider_columns = {row["name"] for row in db.query("PRAGMA table_info(providers)")}
    assert "allow_private_network" in provider_columns
    assert {row["version"] for row in db.query("SELECT version FROM schema_migrations")} == set(range(1, SCHEMA_VERSION + 1))
    assert db.query_one("SELECT COUNT(*) AS count FROM pilot_action_log")["count"] == 0


def test_schema_five_to_current_adds_pilot_log_and_recurrence_and_preserves_data(tmp_path) -> None:
    path = tmp_path / "version-five.db"
    db = Database(path)
    db.execute(
        "INSERT INTO sessions(id, title, created_at, updated_at) VALUES ('kept', 'Kept session', '2026-01-01', '2026-01-01')"
    )
    db.execute("DROP TABLE pilot_action_log")
    db.execute("DELETE FROM schema_migrations WHERE version IN (6, 7, 8, 9)")
    db.execute("PRAGMA user_version = 5")

    reopened = Database(path)
    assert reopened.query_one("PRAGMA user_version")[0] == SCHEMA_VERSION
    assert reopened.query_one("SELECT title FROM sessions WHERE id = 'kept'")[0] == "Kept session"
    assert reopened.query_one("SELECT COUNT(*) AS count FROM pilot_action_log")["count"] == 0
    assert {row["version"] for row in reopened.query("SELECT version FROM schema_migrations")} == set(range(1, SCHEMA_VERSION + 1))


def test_schema_six_to_seven_adds_recurrence_without_converting_existing_rows(tmp_path) -> None:
    path = tmp_path / "version-six-reminders.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE reminders (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'reminder',
            due_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'scheduled'
        );
        INSERT INTO reminders(id, title, kind, due_at, created_at, status)
        VALUES ('old-reminder', 'Keep one shot', 'reminder', '2026-01-01T00:00:00+00:00',
                '2025-12-01T00:00:00+00:00', 'scheduled');
        PRAGMA user_version = 6;
        """
    )
    conn.close()

    db = Database(path)
    row = db.query_one("SELECT * FROM reminders WHERE id = 'old-reminder'")
    assert db.query_one("PRAGMA user_version")[0] == SCHEMA_VERSION
    assert row["title"] == "Keep one shot"
    assert row["recurrence_type"] == "none"
    assert row["recurrence_interval"] == 1
    assert row["recurrence_unit"] == "minutes"
    assert row["recurrence_timezone"] == "UTC"
    assert row["recurrence_wall_time"] == ""
    assert row["revision"] == 1
    assert row["last_acknowledged_at"] is None
    assert {item["version"] for item in db.query("SELECT version FROM schema_migrations")} == set(range(1, SCHEMA_VERSION + 1))


def test_schema_seven_to_eight_preserves_existing_skill_as_lineage_root(tmp_path) -> None:
    path = tmp_path / "version-seven-skills.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE proposals (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT NOT NULL,
            instructions TEXT NOT NULL,
            allowed_tools TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'pending',
            source TEXT NOT NULL DEFAULT 'manual',
            version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            reviewed_at TEXT
        );
        INSERT INTO proposals(id, name, description, instructions, allowed_tools, status, source, version, created_at, reviewed_at)
        VALUES ('legacy-skill', 'legacy_skill', 'Legacy reviewed skill description.',
                'Use only the approved local context and state uncertainty in the answer.',
                '["memory_search"]', 'active', 'manual', 1,
                '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
        PRAGMA user_version = 7;
        """
    )
    conn.close()

    db = Database(path)
    row = db.query_one("SELECT * FROM proposals WHERE id = 'legacy-skill'")
    assert db.query_one("PRAGMA user_version")[0] == SCHEMA_VERSION
    assert row["status"] == "active"
    assert row["version"] == 1
    assert row["lineage_id"] == "legacy-skill"
    assert row["supersedes_id"] is None
    assert row["superseded_by_id"] is None
    assert row["reviewed_at"] == "2026-01-01T00:00:00+00:00"
    assert db.query_one("SELECT COUNT(*) AS count FROM proposals")["count"] == 1
    reopened = Database(path)
    assert reopened.query_one("SELECT lineage_id FROM proposals WHERE id = 'legacy-skill'")[0] == "legacy-skill"
    assert {item["version"] for item in reopened.query("SELECT version FROM schema_migrations")} == set(range(1, SCHEMA_VERSION + 1))


def test_corrupt_database_is_never_overwritten(tmp_path) -> None:
    path = tmp_path / "corrupt.db"
    original = b"this is not a sqlite database\x00\x01\x02"
    path.write_bytes(original)
    with pytest.raises(RuntimeError, match="preserved"):
        Database(path)
    assert path.read_bytes() == original


def test_newer_schema_requires_an_upgrade(tmp_path) -> None:
    path = tmp_path / "future.db"
    db = Database(path)
    db.execute("PRAGMA user_version = 99")
    with pytest.raises(RuntimeError, match="newer than this runtime"):
        Database(path)


def test_retention_is_opt_in_and_uses_last_activity(tmp_path) -> None:
    db = Database(tmp_path / "retention.db")
    memories = MemoryStore(db)
    lifecycle = DataLifecycle(db)
    old_memory = memories.add("ancient comet trajectory", source="user")
    new_memory = memories.add("current compact summary preference", source="user")
    feedback = MemoryCurator(db, memories).feedback(
        old_memory["id"], "not_helpful", old_memory["content"]
    )
    assert feedback is not None and feedback["proposal"] is not None
    proposal_id = feedback["proposal"]["id"]
    old_time = "2000-01-01T00:00:00+00:00"
    db.execute(
        "UPDATE memories SET created_at = ?, updated_at = ?, last_used_at = ? WHERE id = ?",
        (old_time, old_time, old_time, old_memory["id"]),
    )
    add_session(db, "old-session", old_time)
    add_session(db, "new-session", "2999-01-01T00:00:00+00:00")

    assert lifecycle.apply_retention() == {"sessions": 0, "memories": 0}
    db.set_settings({"session_retention_days": 30, "memory_retention_days": 30})
    assert lifecycle.apply_retention() == {"sessions": 1, "memories": 1}
    assert db.query_one("SELECT id FROM memories WHERE id = ?", (old_memory["id"],)) is None
    assert db.query_one("SELECT id FROM memory_proposals WHERE id = ?", (proposal_id,)) is None
    assert db.query_one("SELECT id FROM memories WHERE id = ?", (new_memory["id"],)) is not None
    assert db.query_one("SELECT id FROM sessions WHERE id = 'old-session'") is None
    assert db.query_one("SELECT id FROM sessions WHERE id = 'new-session'") is not None
    assert memories.search("ancient comet") == []


def test_scoped_clear_and_full_reset_are_bounded(tmp_path) -> None:
    db = Database(tmp_path / "clear.db")
    memories = MemoryStore(db)
    lifecycle = DataLifecycle(db)
    now = "2026-01-01T00:00:00+00:00"
    user_memory = memories.add("ordinary user fact", source="user")
    document_memory = memories.add("indexed document passage", source="doc:abc123def456:notes.txt")
    feedback = MemoryCurator(db, memories).feedback(
        document_memory["id"], "not_helpful", document_memory["content"]
    )
    assert feedback is not None and feedback["proposal"] is not None
    proposal_id = feedback["proposal"]["id"]
    add_session(db, "session-to-clear", now)
    db.execute(
        "INSERT INTO reminders(id, title, due_at, created_at) VALUES ('reminder', 'Test', ?, ?)",
        (now, now),
    )
    db.execute(
        "INSERT INTO providers(id, name, kind, base_url, model, created_at, updated_at) "
        "VALUES ('provider', 'Provider', 'openai_compatible', 'https://example.com/v1', 'model', ?, ?)",
        (now, now),
    )
    db.set_settings({
        "active_provider": "provider",
        "provider_failover": True,
        "provider_policies": {"provider": {"local_only": True}},
        "provider_route_order": ["provider"],
    })
    ProviderTelemetry(db).record(
        provider_id="provider",
        provider_name="Provider",
        model="model",
        local_only=True,
        fallback=False,
        status="success",
        latency_ms=1,
    )
    db.add_event("unrelated", "Keep until full reset")
    document = db.query_one("SELECT id FROM memories WHERE source LIKE 'doc:%'")
    db.execute(
        "INSERT INTO memory_edges(source_id, target_id, relation, created_at) VALUES (?, ?, 'related', ?)",
        (document["id"], user_memory["id"], now),
    )

    removed = lifecycle.clear("documents", "DELETE")
    assert removed["removed"]["memories"] == 1
    assert db.query_one("SELECT id FROM memories WHERE id = ?", (user_memory["id"],)) is not None
    assert db.query_one("SELECT id FROM memories WHERE id = ?", (document_memory["id"],)) is None
    assert db.query_one("SELECT id FROM memory_proposals WHERE id = ?", (proposal_id,)) is None
    assert db.query("SELECT * FROM memory_edges") == []

    with pytest.raises(ValueError, match="RESET"):
        lifecycle.clear("all", "DELETE")
    assert db.query_one("SELECT id FROM sessions WHERE id = 'session-to-clear'") is not None

    provider_removed = lifecycle.clear("providers", "DELETE")
    assert provider_removed["removed"]["provider_telemetry"] == 1
    assert db.get_settings()["active_provider"] == "demo"
    assert db.get_settings()["provider_failover"] is False
    assert db.get_settings()["provider_policies"] == {}
    assert db.get_settings()["provider_route_order"] == []
    assert db.query("SELECT id FROM events WHERE type = ?", (EVENT_TYPE,)) == []
    assert db.query_one("SELECT id FROM events WHERE type = 'unrelated'") is not None
    db.execute(
        "INSERT INTO mcp_servers(id, name, transport, destination, encrypted_config, created_at, updated_at) "
        "VALUES ('mcp-server', 'MCP', 'streamable_http', 'https://example.com', 'encrypted', ?, ?)",
        (now, now),
    )
    db.execute(
        "INSERT INTO mcp_tools(server_id, remote_name, public_name, input_schema, definition_digest, discovered_revision, last_seen_at) "
        "VALUES ('mcp-server', 'remote', 'mcp_remote', '{}', 'digest', 1, ?)",
        (now,),
    )
    db.execute(
        "INSERT INTO mcp_audit(server_id, server_name, event, created_at) VALUES ('mcp-server', 'MCP', 'connected', ?)",
        (now,),
    )
    result = lifecycle.clear("all", "RESET")
    assert result["scope"] == "all"
    assert result["removed"]["mcp_servers"] == 1
    assert result["removed"]["mcp_tools"] == 1
    assert result["removed"]["mcp_audit"] == 1
    for table in ("sessions", "messages", "runs", "memories", "memory_proposals", "memory_proposal_targets", "memory_suppressions", "providers", "proposals", "reminders", "events", "desktop_features", "pilot_action_log", "mcp_servers", "mcp_tools", "mcp_audit"):
        assert db.query_one(f"SELECT COUNT(*) AS count FROM {table}")["count"] == 0
    assert db.get_settings()["active_provider"] == "demo"
    assert db.get_settings()["memory_retention_days"] == 0
    assert db.query_one("PRAGMA user_version")[0] == SCHEMA_VERSION


def test_file_backed_credential_key_rotation_is_atomic(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ULTRON_MASTER_KEY", raising=False)
    vault = CredentialVault(tmp_path)
    old_ciphertext = vault.encrypt("old-provider-key")
    assert vault.rotate_local_key() is True
    with pytest.raises(RuntimeError, match="cannot be decrypted"):
        vault.decrypt(old_ciphertext)
    new_ciphertext = vault.encrypt("new-provider-key")
    assert CredentialVault(tmp_path).decrypt(new_ciphertext) == "new-provider-key"
    assert not list(tmp_path.glob(".master-rotate-*"))


def test_external_master_key_is_never_rotated(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ULTRON_MASTER_KEY", "externally-managed-test-key")
    vault = CredentialVault(tmp_path)
    assert vault.rotate_local_key() is False
    assert not (tmp_path / ".master.key").exists()


def test_provider_and_mcp_key_domains_are_separate(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ULTRON_MASTER_KEY", "shared-external-test-key")
    provider = CredentialVault(tmp_path / "provider")
    mcp = CredentialVault(tmp_path / "mcp", key_domain="mcp")
    provider_ciphertext = provider.encrypt("provider-secret")
    mcp_ciphertext = mcp.encrypt("mcp-secret")
    assert provider.decrypt(provider_ciphertext) == "provider-secret"
    assert mcp.decrypt(mcp_ciphertext) == "mcp-secret"
    with pytest.raises(RuntimeError):
        provider.decrypt(mcp_ciphertext)
    with pytest.raises(RuntimeError):
        mcp.decrypt(provider_ciphertext)
    assert provider.rotate_local_key() is False
    assert mcp.rotate_local_key() is False
    assert provider.decrypt(provider_ciphertext) == "provider-secret"
    assert mcp.decrypt(mcp_ciphertext) == "mcp-secret"


def test_file_backed_provider_rotation_does_not_rotate_mcp(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ULTRON_MASTER_KEY", raising=False)
    provider = CredentialVault(tmp_path / "provider")
    mcp = CredentialVault(tmp_path / "mcp", key_domain="mcp")
    old_provider = provider.encrypt("old-provider")
    mcp_ciphertext = mcp.encrypt("mcp-secret")
    assert provider.rotate_local_key() is True
    with pytest.raises(RuntimeError):
        provider.decrypt(old_provider)
    assert mcp.decrypt(mcp_ciphertext) == "mcp-secret"
    new_provider = provider.encrypt("new-provider")
    assert mcp.rotate_local_key() is True
    assert provider.decrypt(new_provider) == "new-provider"
    with pytest.raises(RuntimeError):
        mcp.decrypt(mcp_ciphertext)


def test_clear_api_requires_confirmation_and_uses_lifecycle_service(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeLifecycle:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []

        def clear(self, scope: str, confirmation: str):
            self.calls.append((scope, confirmation))
            if confirmation != "DELETE":
                raise ValueError("Type DELETE exactly to confirm this destructive action.")
            return {"scope": scope, "removed": {"memories": 2}}

    fake = FakeLifecycle()
    monkeypatch.setattr(main, "data_lifecycle", fake)
    monkeypatch.setattr(main.runtime, "active_tasks", {})
    rejected = client.post("/api/data/clear", json={"scope": "memories", "confirmation": "no"})
    assert rejected.status_code == 400
    response = client.post("/api/data/clear", json={"scope": "memories", "confirmation": "DELETE"})
    assert response.status_code == 200, response.text
    assert response.json()["removed"] == {"memories": 2}
    assert fake.calls == [("memories", "DELETE")]


@pytest.mark.asyncio
async def test_rejected_clear_does_not_cancel_active_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    class TaskThatMustNotBeCancelled:
        def cancel(self) -> None:
            raise AssertionError("A rejected clear must not cancel active runs")

    monkeypatch.setattr(main.runtime, "active_tasks", {"run": TaskThatMustNotBeCancelled()})
    with pytest.raises(main.HTTPException) as rejected:
        await main.clear_local_data(main.DataClearPayload(scope="all", confirmation="wrong"))
    assert rejected.value.status_code == 400


def test_retention_settings_validation_and_export_version(client: TestClient) -> None:
    rejected = client.patch("/api/settings", json={"memory_retention_days": -1})
    assert rejected.status_code == 400
    accepted = client.patch("/api/settings", json={"memory_retention_days": 0, "session_retention_days": 0})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["retention_removed"] == {"sessions": 0, "memories": 0}
    exported = client.get("/api/export").json()
    assert exported["schema_version"] == SCHEMA_VERSION
    assert "pilot_action_log" not in exported
    assert "pilot_action_logs" not in exported
