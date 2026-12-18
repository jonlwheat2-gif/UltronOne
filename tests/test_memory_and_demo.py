from __future__ import annotations

import json

from fastapi.testclient import TestClient

from backend.memory import lexical_score


def test_preference_inflection_has_lexical_match() -> None:
    assert lexical_score("my preferences", "I prefer concise updates") > 0


def test_demo_memory_requires_review_before_recall(client: TestClient, session_id: str) -> None:
    saved = client.post(
        "/api/chat",
        json={
            "session_id": session_id,
            "content": "Remember that I prefer concise updates and dark dashboards",
            "provider_id": "demo",
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["demo"] is True
    assert "Saved for local review" in saved.json()["content"]
    pending = next(
        item for item in client.get("/api/memories").json()["memories"]
        if "concise updates and dark dashboards" in item["content"]
    )
    assert pending["trust"] == "auto"

    blocked = client.post(
        "/api/chat",
        json={"session_id": session_id, "content": "Recall my preferences", "provider_id": "demo"},
    )
    assert "concise updates and dark dashboards" not in blocked.json()["content"]
    reviewed = client.post(f"/api/memories/{pending['id']}/review", json={
        "trust": "trusted", "expected_content": pending["content"], "confirmation": "TRUST",
    })
    assert reviewed.status_code == 200, reviewed.text

    recalled = client.post(
        "/api/chat",
        json={"session_id": session_id, "content": "Recall my preferences", "provider_id": "demo"},
    )
    assert recalled.status_code == 200, recalled.text
    content = recalled.json()["content"]
    assert "concise updates and dark dashboards" in content
    assert "No trusted local memories" not in content
    assert client.delete(f"/api/memories/{pending['id']}").status_code == 200


def test_demo_chat_and_export_are_strict_json(client: TestClient, session_id: str) -> None:
    providers = client.get("/api/providers")
    assert providers.status_code == 200
    demo = next(item for item in providers.json()["providers"] if item["id"] == "demo")
    assert demo["demo"] is True
    assert demo["created_at"] == ""

    response = client.post(
        "/api/chat",
        json={"session_id": session_id, "content": "Calculate (42 * 3) + 8", "provider_id": "demo"},
    )
    assert response.status_code == 200, response.text
    assert "134" in response.json()["content"]
    assert response.json()["usage"] == {"input": 0, "output": 0, "total": 0}

    exported = client.get("/api/export")
    assert exported.status_code == 200
    # Allow-NaN false catches non-standard JSON numeric values as well as bad types.
    json.dumps(exported.json(), allow_nan=False)
    serialized = json.dumps(exported.json())
    assert "encrypted_key" not in serialized
    assert "api_key" not in serialized


def test_demo_evolution_remains_pending(client: TestClient, session_id: str) -> None:
    response = client.post(
        "/api/chat",
        json={
            "session_id": session_id,
            "content": "Create a skill to summarize local research notes",
            "provider_id": "demo",
        },
    )
    assert response.status_code == 200, response.text
    proposals = client.get("/api/proposals").json()["proposals"]
    drafted = next(item for item in proposals if item["source"] == "agent" and item["status"] == "pending")
    assert drafted["name"] in response.json()["content"]
    review = client.post(f"/api/proposals/{drafted['id']}/review", json={"approve": True})
    assert review.status_code == 200, review.text
    assert review.json()["proposal"]["status"] == "active"
