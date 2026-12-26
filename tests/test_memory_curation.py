from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from backend.agent import AgentRuntime
from backend.database import SCHEMA_VERSION, Database, utc_now
from backend.evolution import ProposalStore
from backend.memory import MemoryStore, reinforced_score
from backend.memory_curation import (
    APPLY_CONFIRMATION,
    DISMISS_CONFIRMATION,
    MemoryCurator,
)
from backend.security import CredentialVault
from backend.tools import ToolRegistry


def test_feedback_is_idempotent_and_forget_requires_review(tmp_path) -> None:
    db = Database(tmp_path / "feedback.db")
    store = MemoryStore(db)
    curator = MemoryCurator(db, store)
    item = store.add("Trusted feedback fact with unique meladius", source="user", trust="trusted")

    helpful = curator.feedback(item["id"], "helpful", item["content"])
    assert helpful is not None and helpful["changed"] is True
    assert helpful["memory"]["reinforcement"] == 1.0
    assert helpful["memory"]["trust"] == "trusted"
    assert helpful["proposal"] is None
    repeated = curator.feedback(item["id"], "helpful", item["content"])
    assert repeated is not None and repeated["changed"] is False
    assert repeated["memory"]["feedback_count"] == 1

    negative = curator.feedback(item["id"], "not_helpful", item["content"])
    assert negative is not None and negative["changed"] is True
    assert negative["memory"]["reinforcement"] == -2.0
    assert negative["memory"]["trust"] == "trusted"
    assert negative["proposal"]["kind"] == "forget"
    assert negative["proposal"]["status"] == "pending"
    # Feedback changes ranking, not eligibility. The suggestion has not fired.
    assert [row["id"] for row in store.recall("meladius")] == [item["id"]]
    assert reinforced_score(1.0, -2.0) == 0.9
    assert reinforced_score(1.0, 100.0) == 1.25

    proposal = negative["proposal"]
    helpful_again = curator.feedback(item["id"], "helpful", item["content"])
    assert helpful_again is not None and helpful_again["memory"]["reinforcement"] == 1.0
    stale = curator.get(proposal["id"])
    assert stale is not None and stale["stale"] is True
    with pytest.raises(ValueError, match="targets changed"):
        curator.review(proposal["id"], True, proposal["revision"], APPLY_CONFIRMATION)
    negative_again = curator.feedback(item["id"], "not_helpful", item["content"])
    assert negative_again is not None and negative_again["proposal"] is None
    current = curator.get(proposal["id"])
    assert current is not None and current["stale"] is False

    with pytest.raises(ValueError, match="APPLY MEMORY CHANGE"):
        curator.review(proposal["id"], True, proposal["revision"], "yes")
    applied = curator.review(
        proposal["id"], True, proposal["revision"], APPLY_CONFIRMATION
    )
    assert applied is not None and applied["status"] == "applied"
    quarantined = db.query_one("SELECT * FROM memories WHERE id = ?", (item["id"],))
    assert quarantined is not None
    assert quarantined["trust"] == "untrusted"
    assert quarantined["trust_reason"] == "user_approved_forget"
    assert store.recall("meladius") == []

    # Even positive feedback cannot undo quarantine or grant trust.
    after = curator.feedback(item["id"], "helpful", item["content"])
    assert after is not None and after["memory"]["trust"] == "untrusted"
    assert store.recall("meladius") == []


def test_stale_curation_can_be_dismissed_but_not_applied(tmp_path) -> None:
    db = Database(tmp_path / "stale.db")
    store = MemoryStore(db)
    curator = MemoryCurator(db, store)
    item = store.add("Original stale target text", source="agent", trust="auto")
    result = curator.feedback(item["id"], "not_helpful", item["content"])
    assert result is not None and result["proposal"] is not None
    proposal = result["proposal"]
    db.execute("UPDATE memories SET content = ? WHERE id = ?", ("Changed target text", item["id"]))

    with pytest.raises(ValueError, match="targets changed"):
        curator.review(proposal["id"], True, proposal["revision"], APPLY_CONFIRMATION)
    dismissed = curator.review(
        proposal["id"], False, proposal["revision"], DISMISS_CONFIRMATION
    )
    assert dismissed is not None and dismissed["status"] == "rejected"
    assert db.query_one("SELECT trust FROM memories WHERE id = ?", (item["id"],))[0] == "auto"
    assert db.query_one("SELECT content FROM memories WHERE id = ?", (item["id"],))[0] == "Changed target text"


def test_exact_duplicate_is_quarantined_only_after_approval(tmp_path) -> None:
    db = Database(tmp_path / "duplicates.db")
    store = MemoryStore(db)
    curator = MemoryCurator(db, store)
    text = "Exact duplicate cobalt preference"
    keep = store.add(text, source="user", trust="trusted")
    duplicate = store.add(text, source="agent", trust="auto")

    proposals = curator.organize()
    deduplicates = [item for item in proposals if item["kind"] == "deduplicate"]
    assert len(deduplicates) == 1
    proposal = deduplicates[0]
    assert [target["id"] for target in proposal["targets"]] == [keep["id"], duplicate["id"]]
    assert db.query_one("SELECT trust FROM memories WHERE id = ?", (duplicate["id"],))[0] == "auto"

    applied = curator.review(proposal["id"], True, proposal["revision"], APPLY_CONFIRMATION)
    assert applied is not None and applied["status"] == "applied"
    assert db.query_one("SELECT trust FROM memories WHERE id = ?", (keep["id"],))[0] == "trusted"
    assert db.query_one("SELECT trust FROM memories WHERE id = ?", (duplicate["id"],))[0] == "untrusted"
    edge = db.query_one(
        "SELECT * FROM memory_edges WHERE source_id = ? AND target_id = ? AND relation = 'duplicate_of'",
        (duplicate["id"], keep["id"]),
    )
    assert edge is not None
    assert [row["id"] for row in store.recall("duplicate cobalt")] == [keep["id"]]
    assert curator.organize() == []


def test_link_approval_controls_bounded_multi_hop_recall(tmp_path) -> None:
    db = Database(tmp_path / "links.db")
    store = MemoryStore(db)
    curator = MemoryCurator(db, store)
    left = store.add(
        "uniquezephyr concise status updates for cobalt project weekly",
        source="user", trust="trusted",
    )
    right = store.add(
        "concise status updates for cobalt project weekly are preferred",
        source="user", trust="trusted",
    )
    assert db.query_one(
        "SELECT * FROM memory_edges WHERE relation = 'lexical_candidate'"
    ) is not None
    before = store.recall("uniquezephyr", limit=4, depth=1)
    assert [row["id"] for row in before] == [left["id"]]

    proposals = curator.organize()
    links = [item for item in proposals if item["kind"] == "link"]
    assert len(links) == 1
    proposal = links[0]
    applied = curator.review(proposal["id"], True, proposal["revision"], APPLY_CONFIRMATION)
    assert applied is not None and applied["status"] == "applied"
    assert db.query_one(
        "SELECT * FROM memory_edges WHERE relation = 'lexical_candidate'"
    ) is None
    assert db.query_one(
        "SELECT * FROM memory_edges WHERE relation = 'related'"
    ) is not None

    recalled = store.recall("uniquezephyr", limit=4, depth=1)
    assert {row["id"] for row in recalled} == {left["id"], right["id"]}
    neighbor = next(row for row in recalled if row["id"] == right["id"])
    assert neighbor["hop"] == 1
    assert neighbor["relation"] == "related"
    assert neighbor["recallable"] is True
    assert [row["id"] for row in store.recall("uniquezephyr", limit=4, depth=0)] == [left["id"]]
    assert len(store.recall("uniquezephyr", limit=1, depth=2)) == 1


def test_graph_recall_never_traverses_an_untrusted_intermediate(tmp_path) -> None:
    db = Database(tmp_path / "graph-trust.db")
    store = MemoryStore(db)
    root = store.add("Root uniquequasar fact", source="user", trust="trusted")
    middle = store.add("Middle bridge with separate words", source="agent", trust="auto")
    leaf = store.add("Leaf destination with separate words", source="user", trust="trusted")
    now = utc_now()
    for source, target in ((root["id"], middle["id"]), (middle["id"], leaf["id"])):
        db.execute(
            "INSERT INTO memory_edges(source_id, target_id, relation, weight, created_at) "
            "VALUES (?, ?, 'related', 1.0, ?)",
            (source, target, now),
        )

    blocked = store.recall("uniquequasar", limit=6, depth=2)
    assert [row["id"] for row in blocked] == [root["id"]]
    reviewed = store.review(middle["id"], "trusted", middle["content"], "TRUST")
    assert reviewed is not None
    expanded = store.recall("uniquequasar", limit=6, depth=2)
    assert {row["id"] for row in expanded} == {root["id"], middle["id"], leaf["id"]}
    assert {row["id"]: row["hop"] for row in expanded} == {
        root["id"]: 0, middle["id"]: 1, leaf["id"]: 2,
    }
    assert all(row["recallable"] for row in expanded)

    store.review(leaf["id"], "untrusted", leaf["content"], "QUARANTINE")
    assert {row["id"] for row in store.recall("uniquequasar", limit=6, depth=2)} == {
        root["id"], middle["id"],
    }


@pytest.mark.asyncio
async def test_post_run_organizer_is_opt_in_and_never_auto_applies(tmp_path) -> None:
    db = Database(tmp_path / "runtime-curation.db")
    store = MemoryStore(db)
    proposals = ProposalStore(db)
    curator = MemoryCurator(db, store)
    tools = ToolRegistry(db, store, proposals, workspace_dir=tmp_path)
    runtime = AgentRuntime(db, store, proposals, tools, CredentialVault(tmp_path), curator)
    now = utc_now()
    db.execute(
        "INSERT INTO sessions(id, title, created_at, updated_at) VALUES ('session', 'Test', ?, ?)",
        (now, now),
    )
    text = "Repeated post-run organizer fact"
    store.add(text, source="user", trust="trusted")
    store.add(text, source="agent", trust="auto")
    events: list[dict] = []

    async def emit(event: dict) -> None:
        events.append(event)

    db.set_settings({"memory_curation": False})
    await runtime.run("session", "hello", emit, provider_id="demo")
    assert curator.list() == []
    db.set_settings({"memory_curation": True})
    result = await runtime.run("session", "hello again", emit, provider_id="demo")
    assert result["status"] == "completed"
    pending = curator.list()
    assert len(pending) == 1 and pending[0]["status"] == "pending"
    assert db.query_one("SELECT trust FROM memories WHERE source = 'agent'")[0] == "auto"
    assert any(event["type"] == "memory_curation_changed" for event in events)


def test_curation_http_api_binds_revision_and_preserves_row(client: TestClient) -> None:
    import backend.main as main

    created = client.post("/api/memories", json={"content": "API curation unique noreth fact", "tags": []})
    assert created.status_code == 201, created.text
    item = created.json()["memory"]
    proposal_id = ""
    try:
        feedback = client.post(f"/api/memories/{item['id']}/feedback", json={
            "signal": "not_helpful", "expected_content": item["content"],
        })
        assert feedback.status_code == 200, feedback.text
        proposal = feedback.json()["proposal"]
        proposal_id = proposal["id"]
        assert feedback.json()["memory"]["trust"] == "auto"
        listing = client.get("/api/memory/curation")
        assert listing.status_code == 200
        assert any(row["id"] == proposal_id for row in listing.json()["proposals"])
        rejected = client.post(f"/api/memory/curation/{proposal_id}/review", json={
            "approve": True, "expected_revision": proposal["revision"], "confirmation": "yes",
        })
        assert rejected.status_code == 400
        applied = client.post(f"/api/memory/curation/{proposal_id}/review", json={
            "approve": True, "expected_revision": proposal["revision"],
            "confirmation": APPLY_CONFIRMATION,
        })
        assert applied.status_code == 200, applied.text
        assert applied.json()["proposal"]["status"] == "applied"
        remaining = client.get("/api/memories").json()["memories"]
        stored = next(row for row in remaining if row["id"] == item["id"])
        assert stored["trust"] == "untrusted"
    finally:
        if proposal_id:
            main.db.execute("DELETE FROM memory_proposals WHERE id = ?", (proposal_id,))
        client.delete(f"/api/memories/{item['id']}")


def test_version_three_trust_survives_but_automatic_edges_become_candidates(tmp_path) -> None:
    path = tmp_path / "version-three.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE memories (
            id TEXT PRIMARY KEY, content TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '[]',
            source TEXT NOT NULL DEFAULT 'user', trust TEXT NOT NULL DEFAULT 'auto',
            trust_reason TEXT NOT NULL DEFAULT '', reviewed_at TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL, last_used_at TEXT
        );
        CREATE TABLE memory_edges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
            target_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
            relation TEXT NOT NULL, weight REAL NOT NULL DEFAULT 1.0,
            created_at TEXT NOT NULL, UNIQUE(source_id, target_id, relation)
        );
        INSERT INTO memories(id, content, source, trust, created_at, updated_at)
        VALUES
            ('root', 'v3root unique trusted fact', 'user', 'trusted', '2025-01-01', '2025-01-01'),
            ('neighbor', 'neighbor separate destination', 'user', 'trusted', '2025-01-01', '2025-01-01');
        INSERT INTO memory_edges(source_id, target_id, relation, weight, created_at)
        VALUES ('root', 'neighbor', 'related', 0.8, '2025-01-01');
        PRAGMA user_version = 3;
        """
    )
    conn.close()

    db = Database(path)
    assert db.query_one("PRAGMA user_version")[0] == SCHEMA_VERSION
    assert db.query_one("SELECT trust FROM memories WHERE id = 'root'")[0] == "trusted"
    assert db.query_one("SELECT reinforcement FROM memories WHERE id = 'root'")[0] == 0
    assert db.query_one("SELECT relation FROM memory_edges")[0] == "lexical_candidate"
    recalled = MemoryStore(db).recall("v3root", limit=4, depth=1)
    assert [row["id"] for row in recalled] == ["root"]
    reopened = Database(path)
    assert reopened.query_one("SELECT trust FROM memories WHERE id = 'root'")[0] == "trusted"
    assert reopened.query_one("SELECT relation FROM memory_edges")[0] == "lexical_candidate"
