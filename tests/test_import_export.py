from __future__ import annotations

from fastapi.testclient import TestClient

import backend.main as main


def test_export_import_merges_safe_data_only(client: TestClient) -> None:
    original_active = main.db.get_settings()["active_provider"]
    payload = {
        "product": "ULTRON ONE",
        "schema_version": 1,
        "sessions": [{"id": "old-session", "title": "Imported thread"}],
        "messages": [
            {"session_id": "old-session", "role": "user", "content": "Remember the comet project."},
            {"session_id": "old-session", "role": "assistant", "content": "I can keep that context."},
            {"session_id": "old-session", "role": "tool", "name": "system_command", "content": "must not replay", "tool_calls": [{"name": "system_command"}]},
        ],
        "memories": [{"content": "The comet project is local-only.", "tags": ["project"]}],
        "proposals": [{
            "name": "safe_import_skill", "description": "A harmless imported pending skill.",
            "instructions": "Use only approved read-only context to answer the user's request.",
            "allowed_tools": ["memory_search"], "status": "active",
        }],
        "settings": {
            "assistant_name": "Imported Ultron", "active_provider": "missing-provider",
            "provider_failover": True, "memory_retention_days": 1, "session_retention_days": 1,
        },
        "providers": [{"name": "Imported provider", "api_key": "must-not-import"}],
    }
    response = client.post("/api/import", json=payload)
    assert response.status_code == 200, response.text
    result = response.json()["imported"]
    assert result == {"sessions": 1, "messages": 2, "memories": 1, "skills_pending_review": 1, "messages_skipped": 1}
    session = client.get("/api/sessions").json()["sessions"][0]
    assert session["title"] == "Imported thread"
    restored = client.get(f"/api/sessions/{session['id']}/messages").json()["messages"]
    assert [item["role"] for item in restored] == ["user", "assistant"]
    assert all("system_command" not in item["content"] for item in restored)
    assert any(item["content"] == "The comet project is local-only." for item in client.get("/api/memories").json()["memories"])
    skills = client.get("/api/proposals").json()["proposals"]
    assert any(item["name"] == "safe_import_skill" and item["status"] == "pending" for item in skills)
    settings = client.get("/api/settings").json()["settings"]
    assert settings["assistant_name"] == "Imported Ultron"
    assert settings["active_provider"] == original_active
    assert settings["provider_failover"] is False
    assert settings["memory_retention_days"] == 0
    assert settings["session_retention_days"] == 0
    exported = client.get("/api/export").text
    assert "must-not-import" not in exported


def test_import_rejects_bad_schema_and_invalid_proposals_without_partial_writes(client: TestClient) -> None:
    before = len(client.get("/api/sessions").json()["sessions"])
    wrong_version = client.post("/api/import", json={"product": "ULTRON ONE", "schema_version": 99})
    assert wrong_version.status_code == 400

    invalid = client.post("/api/import", json={
        "product": "ULTRON ONE",
        "sessions": [{"id": "safe-id", "title": "Should roll back"}],
        "proposals": [{"name": "unsafe", "description": "bad", "instructions": "too short", "allowed_tools": ["system_command"]}],
    })
    assert invalid.status_code == 400
    assert len(client.get("/api/sessions").json()["sessions"]) == before


def test_version_four_import_never_restores_memory_state_or_automation(client: TestClient) -> None:
    content = "Version four import must remain neutral unique pherion"
    other_content = "Completely separate zebra quotient"
    original_curation = main.db.get_settings()["memory_curation"]
    response = client.post("/api/import", json={
        "product": "ULTRON ONE",
        "schema_version": 4,
        "memories": [{
            "id": "old-memory", "content": content, "tags": [],
            "trust": "trusted", "reinforcement": 5.0,
            "feedback_count": 9, "feedback_signal": "helpful",
        }, {
            "id": "other-memory", "content": other_content, "tags": [], "trust": "trusted",
        }],
        "memory_edges": [{
            "source_id": "old-memory", "target_id": "other-memory",
            "relation": "related", "weight": 1.0,
        }],
        "settings": {"memory_curation": True},
        "memory_curation": [{
            "id": "audit-only-proposal", "kind": "forget", "status": "applied",
            "revision": "0" * 64, "targets": [{"id": "old-memory", "content": content}],
        }],
    })
    assert response.status_code == 200, response.text
    assert response.json()["imported"]["memory_curation_skipped"] == 1
    assert response.json()["imported"]["memory_edges_skipped"] == 1
    restored_items = client.get("/api/memories").json()["memories"]
    restored = next(item for item in restored_items if item["content"] == content)
    other_restored = next(item for item in restored_items if item["content"] == other_content)
    try:
        assert restored["trust"] == "auto"
        assert restored["recallable"] is False
        assert restored["reinforcement"] == 0
        assert restored["feedback_count"] == 0
        assert restored["feedback_signal"] == ""
        assert other_restored["trust"] == "auto"
        assert main.db.get_settings()["memory_curation"] == original_curation
        placeholders = ",".join("?" for _ in (restored["id"], other_restored["id"]))
        assert main.db.query(
            f"SELECT * FROM memory_edges WHERE relation = 'related' "
            f"AND (source_id IN ({placeholders}) OR target_id IN ({placeholders}))",
            (restored["id"], other_restored["id"], restored["id"], other_restored["id"]),
        ) == []
        assert all(
            item["id"] != "audit-only-proposal"
            for item in client.get("/api/memory/curation").json()["proposals"]
        )
        exported = client.get("/api/export").json()
        assert exported["schema_version"] == 8
        assert "pilot_action_log" not in exported
        assert "pilot_action_logs" not in exported
        assert "memory_curation" in exported
        assert "memory_suppressions" in exported
        assert "memory_edges" not in exported
    finally:
        client.delete(f"/api/memories/{restored['id']}")
        client.delete(f"/api/memories/{other_restored['id']}")
