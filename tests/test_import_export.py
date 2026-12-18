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
