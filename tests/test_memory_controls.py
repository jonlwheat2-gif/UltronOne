from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.data_lifecycle import DataLifecycle
from backend.database import Database, utc_now
from backend.memory import MemoryStore, MemorySuppressedError, memory_content_hash
from backend.memory_curation import (
    APPLY_CONFIRMATION,
    DISMISS_CONFIRMATION,
    MemoryCurator,
)


def test_edit_binds_exact_text_and_demotes_old_trust_feedback_and_edges(tmp_path) -> None:
    db = Database(tmp_path / "edit.db")
    store = MemoryStore(db)
    curator = MemoryCurator(db, store)
    item = store.add("Original editable cobalt fact", source="user", trust="trusted")
    other = store.add("Separate editable neighbor fact", source="user", trust="trusted")
    feedback = curator.feedback(item["id"], "helpful", item["content"])
    assert feedback is not None and feedback["memory"]["reinforcement"] == 1.0
    db.execute(
        "INSERT INTO memory_edges(source_id, target_id, relation, weight, created_at) "
        "VALUES (?, ?, 'related', 1.0, ?)",
        (item["id"], other["id"], utc_now()),
    )

    unchanged = store.edit(item["id"], item["content"], item["content"], [])
    assert unchanged is not None and unchanged["trust"] == "trusted"
    with pytest.raises(ValueError, match="changed"):
        store.edit(item["id"], "stale displayed text", "Replacement text", [])

    edited = store.edit(
        item["id"], item["content"], "Edited pending tungsten fact", ["New", "Tag"]
    )
    assert edited is not None
    assert edited["trust"] == "auto"
    assert edited["trust_reason"] == "user_edited_requires_review"
    assert edited["recallable"] is False
    assert edited["reviewed_at"] is None
    assert edited["reinforcement"] == 0
    assert edited["feedback_count"] == 0
    assert edited["feedback_signal"] == ""
    assert edited["tags"] == ["new", "tag"]
    assert db.query_one("SELECT * FROM memory_edges WHERE relation = 'related'") is None
    assert store.recall("Edited pending tungsten") == []
    assert [row["id"] for row in store.search("Edited pending tungsten")] == [item["id"]]

    reviewed = store.review(item["id"], "trusted", edited["content"], "TRUST")
    assert reviewed is not None and reviewed["recallable"] is True
    assert [row["id"] for row in store.recall("Edited pending tungsten")] == [item["id"]]

    document = store.add("Document chunk cannot be edited", source="doc:abc123def456:notes.txt")
    with pytest.raises(ValueError, match="Document chunks"):
        store.edit(document["id"], document["content"], "Replacement document chunk", [])


def test_suppression_survives_row_deletion_and_allow_is_explicit(tmp_path) -> None:
    db = Database(tmp_path / "suppression.db")
    store = MemoryStore(db)
    item = store.add("Suppress exact unique text", source="user", trust="trusted")
    duplicate = store.add("  suppress   EXACT unique text ", source="agent", trust="trusted")
    now = utc_now()
    with db.transaction() as conn:
        conn.executemany(
            "INSERT INTO memories(id, content, tags, source, created_at, updated_at) "
            "VALUES (?, ?, '[]', 'filler', ?, ?)",
            [
                (f"filler-{index}", f"Filler{index}unexpectedtoken", now, now)
                for index in range(275)
            ],
        )
    suppressed = store.suppress(item["id"], item["content"])
    assert suppressed is not None
    assert suppressed["trust"] == "untrusted"
    assert suppressed["trust_reason"] == "user_do_not_remember"
    assert suppressed["suppressed"] is True
    duplicate_row = db.query_one("SELECT * FROM memories WHERE id = ?", (duplicate["id"],))
    assert duplicate_row["trust"] == "untrusted"
    assert duplicate_row["trust_reason"] == "user_do_not_remember"
    assert store.recall("Suppress exact unique") == []

    with pytest.raises(MemorySuppressedError):
        store.add("  suppress   EXACT unique text ", source="agent")
    content_hash = memory_content_hash(item["content"])
    assert [row["content_hash"] for row in store.list_suppressions()] == [content_hash]

    assert store.delete(item["id"]) is True
    assert len(store.list_suppressions()) == 1
    with pytest.raises(MemorySuppressedError):
        store.add(item["content"], source="import")

    allowed = store.allow_suppression(content_hash, item["content"])
    assert allowed is not None and allowed["content_hash"] == content_hash
    assert store.list_suppressions() == []
    duplicate_allowed = db.query_one("SELECT * FROM memories WHERE id = ?", (duplicate["id"],))
    assert duplicate_allowed["trust"] == "untrusted"
    assert duplicate_allowed["trust_reason"] == "suppression_allowed_requires_review"
    restored = store.add(item["content"], source="agent")
    assert restored["trust"] == "auto"
    assert restored["recallable"] is False


def test_exact_trust_review_reverses_suppression_without_automatic_recall(tmp_path) -> None:
    db = Database(tmp_path / "suppression-review.db")
    store = MemoryStore(db)
    item = store.add("Review reversal unique fact", source="user")
    duplicate = store.add(" review   REVERSAL unique fact ", source="agent")
    store.suppress(item["id"], item["content"])
    assert store.recall("Review reversal unique") == []

    reviewed = store.review(item["id"], "trusted", item["content"], "TRUST")
    assert reviewed is not None and reviewed["recallable"] is True
    assert reviewed["suppressed"] is False
    assert store.list_suppressions() == []
    duplicate_row = db.query_one("SELECT * FROM memories WHERE id = ?", (duplicate["id"],))
    assert duplicate_row["trust"] == "untrusted"
    assert duplicate_row["trust_reason"] == "suppression_allowed_requires_review"
    assert [row["id"] for row in store.recall("Review reversal unique")] == [item["id"]]


def test_retention_preserves_suppression_but_explicit_memory_wipe_clears_it(tmp_path) -> None:
    db = Database(tmp_path / "suppression-lifecycle.db")
    store = MemoryStore(db)
    lifecycle = DataLifecycle(db)
    item = store.add("Retention suppression unique fact", source="user")
    store.suppress(item["id"], item["content"])
    old = "2000-01-01T00:00:00+00:00"
    db.execute(
        "UPDATE memories SET created_at = ?, updated_at = ?, last_used_at = ? WHERE id = ?",
        (old, old, old, item["id"]),
    )
    db.set_settings({"memory_retention_days": 1})
    assert lifecycle.apply_retention()["memories"] == 1
    assert db.query_one("SELECT * FROM memories WHERE id = ?", (item["id"],)) is None
    assert len(store.list_suppressions()) == 1

    lifecycle.clear("documents", "DELETE")
    assert len(store.list_suppressions()) == 1
    removed = lifecycle.clear("memories", "DELETE")
    assert removed["removed"]["memory_suppressions"] == 1
    assert store.list_suppressions() == []


def test_conflict_suggestions_are_narrow_and_require_explicit_resolution(tmp_path) -> None:
    db = Database(tmp_path / "conflicts.db")
    store = MemoryStore(db)
    curator = MemoryCurator(db, store)
    store.add("I prefer alpha", source="user", trust="trusted")
    store.add("I dislike beta", source="user", trust="trusted")
    assert curator.organize() == []

    left = store.add("I prefer concise updates for cobalt reporting", source="user", trust="trusted")
    right = store.add("I dislike concise updates for cobalt reporting", source="user", trust="trusted")
    proposals = curator.organize()
    conflicts = [item for item in proposals if item["kind"] == "conflict"]
    assert len(conflicts) == 1
    proposal = conflicts[0]
    assert "not verified semantics" in proposal["reason"]
    assert store.recall("concise updates cobalt") != []
    assert db.query_one("SELECT trust FROM memories WHERE id = ?", (left["id"],))[0] == "trusted"
    assert db.query_one("SELECT trust FROM memories WHERE id = ?", (right["id"],))[0] == "trusted"

    dismissed = curator.review(
        proposal["id"], False, proposal["revision"], DISMISS_CONFIRMATION
    )
    assert dismissed is not None and dismissed["status"] == "rejected"
    assert db.query_one("SELECT trust FROM memories WHERE id = ?", (left["id"],))[0] == "trusted"
    assert db.query_one("SELECT trust FROM memories WHERE id = ?", (right["id"],))[0] == "trusted"

    replacement = next(
        item for item in curator.organize() if item["kind"] == "conflict"
    )
    keep_id, quarantine_id = [target["id"] for target in replacement["targets"]]
    applied = curator.review(
        replacement["id"], True, replacement["revision"], APPLY_CONFIRMATION
    )
    assert applied is not None and applied["status"] == "applied"
    assert db.query_one("SELECT trust FROM memories WHERE id = ?", (keep_id,))[0] == "trusted"
    quarantined = db.query_one("SELECT * FROM memories WHERE id = ?", (quarantine_id,))
    assert quarantined["trust"] == "untrusted"
    assert quarantined["trust_reason"] == "user_approved_conflict"
    edge = db.query_one("SELECT * FROM memory_edges WHERE relation = 'conflicts_with'")
    assert edge is not None
    assert {edge["source_id"], edge["target_id"]} == {keep_id, quarantine_id}
    assert quarantine_id not in {row["id"] for row in store.recall("concise updates cobalt", depth=2)}


def test_normalized_suppression_and_allow_scan_past_the_first_250_rows(tmp_path) -> None:
    db = Database(tmp_path / "late-suppression.db")
    store = MemoryStore(db)
    now = utc_now()
    canonical = "Late normalized match needs suppression"
    variants = [canonical, "  LATE   normalized MATCH needs   suppression  "]
    with db.transaction() as conn:
        for index in range(250):
            conn.execute(
                "INSERT INTO memories(id, content, tags, source, trust, trust_reason, created_at, updated_at, last_used_at) "
                "VALUES (?, ?, '[]', 'user', 'auto', 'pending_user_review', ?, ?, ?)",
                (f"filler-{index}", f"Unrelated filler fact {index}", now, now, now),
            )
        for index, content in enumerate(variants):
            conn.execute(
                "INSERT INTO memories(id, content, tags, source, trust, trust_reason, reviewed_at, created_at, updated_at, last_used_at) "
                "VALUES (?, ?, '[]', 'user', 'trusted', 'explicit_user', ?, ?, ?, ?)",
                (f"late-match-{index}", content, now, now, now, now),
            )

    # Both matches are beyond the first 250-row page; the second also proves
    # scanning does not stop after finding the first match in the next page.
    result = store.suppress_text(canonical)
    assert result["matched_count"] == 2
    assert {item["id"] for item in result["items"]} == {"late-match-0", "late-match-1"}
    rows = db.query("SELECT * FROM memories WHERE id LIKE 'late-match-%' ORDER BY id")
    assert len(rows) == 2
    assert all(row["trust"] == "untrusted" and row["trust_reason"] == "user_do_not_remember" for row in rows)
    assert db.query_one("SELECT COUNT(*) AS count FROM memory_suppressions")["count"] == 1

    content_hash = memory_content_hash(canonical)
    allowed = store.allow_suppression(content_hash, canonical)
    assert allowed is not None
    assert db.query_one("SELECT COUNT(*) AS count FROM memory_suppressions")["count"] == 0
    rows = db.query("SELECT * FROM memories WHERE id LIKE 'late-match-%' ORDER BY id")
    assert all(row["trust"] == "untrusted" and row["trust_reason"] == "suppression_allowed_requires_review" for row in rows)


def test_demo_do_not_remember_never_saves_and_blocks_retry(client: TestClient, session_id: str) -> None:
    content = "Do not remember demo unique quill preference"
    created = client.post("/api/memories", json={"content": content, "tags": []})
    assert created.status_code == 201, created.text
    item = created.json()["memory"]
    content_hash = memory_content_hash(content)
    try:
        forgotten = client.post("/api/chat", json={
            "session_id": session_id,
            "content": f"Do not remember that {content}",
            "provider_id": "demo",
        })
        assert forgotten.status_code == 200, forgotten.text
        assert "Suppressed 1 exact local match" in forgotten.json()["content"]
        stored = next(
            row for row in client.get("/api/memories").json()["memories"]
            if row["id"] == item["id"]
        )
        assert stored["trust"] == "untrusted"
        assert stored["suppressed"] is True

        retry = client.post("/api/chat", json={
            "session_id": session_id,
            "content": f"Remember that {content}",
            "provider_id": "demo",
        })
        assert retry.status_code == 200, retry.text
        assert "do-not-remember" in retry.json()["content"]
        matches = [
            row for row in client.get("/api/memories").json()["memories"]
            if row["content"].strip().lower() == content.lower()
        ]
        assert len(matches) == 1
    finally:
        client.post(f"/api/memory/suppressions/{content_hash}/allow", json={"expected_content": content})
        client.delete(f"/api/memories/{item['id']}")


def test_version_five_import_restores_only_suppression_restrictions(client: TestClient) -> None:
    content = "Portable suppression unique zephyr text"
    created = client.post("/api/memories", json={"content": content, "tags": ["portable"]})
    assert created.status_code == 201, created.text
    item = created.json()["memory"]
    content_hash = memory_content_hash(content)
    suppressed = client.post(
        f"/api/memories/{item['id']}/do-not-remember",
        json={"expected_content": content},
    )
    assert suppressed.status_code == 200, suppressed.text
    try:
        exported = client.get("/api/export").json()
        assert exported["schema_version"] == 9
        suppression = next(
            row for row in exported["memory_suppressions"]
            if row["content_hash"] == content_hash
        )
        exported_memory = next(row for row in exported["memories"] if row["id"] == item["id"])
        payload = {
            "product": "ULTRON ONE",
            "schema_version": 5,
            "memories": [exported_memory],
            "memory_suppressions": [suppression],
        }
        client.post(f"/api/memory/suppressions/{content_hash}/allow", json={"expected_content": content})
        client.delete(f"/api/memories/{item['id']}")
        existing = client.post("/api/memories", json={"content": content, "tags": []})
        assert existing.status_code == 201, existing.text
        existing_item = existing.json()["memory"]
        reviewed = client.post(f"/api/memories/{existing_item['id']}/review", json={
            "trust": "trusted", "expected_content": content, "confirmation": "TRUST",
        })
        assert reviewed.status_code == 200, reviewed.text

        imported = client.post("/api/import", json=payload)
        assert imported.status_code == 200, imported.text
        result = imported.json()["imported"]
        assert result["memories"] == 0
        assert result["memories_suppressed"] == 1
        assert result["suppressions_restored"] == 1
        matching = [
            row for row in client.get("/api/memories").json()["memories"]
            if row["content"] == content
        ]
        assert len(matching) == 1
        assert matching[0]["id"] == existing_item["id"]
        assert matching[0]["trust"] == "untrusted"
        assert matching[0]["suppressed"] is True

        repeated = client.post("/api/import", json=payload)
        assert repeated.status_code == 200, repeated.text
        assert repeated.json()["imported"]["suppressions_restored"] == 0
        assert repeated.json()["imported"]["suppressions_already_present"] == 1
        assert repeated.json()["imported"]["memories_suppressed"] == 1

        invalid = client.post("/api/import", json={
            **payload,
            "memory_suppressions": [{**suppression, "content_hash": "0" * 64}],
        })
        assert invalid.status_code == 400
        assert len(client.get("/api/memory/suppressions").json()["suppressions"]) >= 1
    finally:
        client.post(f"/api/memory/suppressions/{content_hash}/allow", json={"expected_content": content})
        for row in client.get("/api/memories").json()["memories"]:
            if row["content"] == content:
                client.delete(f"/api/memories/{row['id']}")
