from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import backend.main as main
from backend.database import Database
from backend.evolution import ProposalConflictError, ProposalStore
from backend.memory import MemoryStore
from backend.tools import ToolContext, ToolError, ToolRegistry


def _store(tmp_path) -> tuple[ProposalStore, ToolRegistry]:
    db = Database(tmp_path / "skills.db")
    store = ProposalStore(db)
    registry = ToolRegistry(db, MemoryStore(db), store, tmp_path / "workspace")
    store.on_activate = registry.activate
    store.on_deactivate = registry.deactivate
    return store, registry


def _create(store: ProposalStore, name: str = "research_brief", description: str = "Research a topic carefully."):
    return store.create(
        name,
        description,
        "Clarify the topic, use only allowed context, and return a concise answer with uncertainty stated.",
        ["memory_search"],
    )


@pytest.fixture
def api_skill_names():
    names = ("api_revision_skill", "imported_revision_skill")
    def cleanup() -> None:
        for name in names:
            main.tools.deactivate(name)
            for row in main.db.query("SELECT id FROM proposals WHERE name = ?", (name,)):
                main.db.execute("DELETE FROM proposals WHERE id = ?", (row["id"],))
    cleanup()
    yield names
    cleanup()


def test_revision_approval_supersedes_and_rebinds_live_registry(tmp_path) -> None:
    store, registry = _store(tmp_path)
    original = _create(store)
    assert store.review(original["id"], True, expected_version=1)["status"] == "active"
    assert registry.get(original["name"]).proposal_id == original["id"]  # type: ignore[union-attr]

    revision = store.revise(
        original["id"],
        expected_version=1,
        expected_head_version=1,
        description="Research a topic with an updated concise brief.",
        instructions="Use the approved read-only context and produce a revised brief with clear uncertainty.",
        allowed_tools=["calculate"],
    )
    assert revision["status"] == "pending"
    assert revision["version"] == 2
    assert revision["lineage_id"] == original["id"]
    assert revision["supersedes_id"] == original["id"]
    assert store.get(original["id"])["status"] == "active"  # type: ignore[index]
    assert registry.get(original["name"]).proposal_id == original["id"]  # type: ignore[union-attr]

    approved = store.review(revision["id"], True, expected_version=2)
    assert approved["status"] == "active"
    old = store.get(original["id"])
    assert old["status"] == "superseded"  # type: ignore[index]
    assert old["superseded_by_id"] == revision["id"]  # type: ignore[index]
    assert registry.get(original["name"]).proposal_id == revision["id"]  # type: ignore[union-attr]
    assert store.counts()["superseded"] == 1


@pytest.mark.asyncio
async def test_stale_dynamic_call_cannot_deactivate_rebound_skill(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, registry = _store(tmp_path)
    original = _create(store)
    store.review(original["id"], True)
    stale = registry.get(original["name"])
    assert stale is not None
    revision = store.revise(
        original["id"], expected_version=1, expected_head_version=1,
        description="A newly approved revision with a distinct description.",
    )
    store.review(revision["id"], True)
    assert registry.get(original["name"]).proposal_id == revision["id"]  # type: ignore[union-attr]

    original_get = registry.get
    monkeypatch.setattr(registry, "get", lambda name: stale if name == original["name"] else original_get(name))
    with pytest.raises(ToolError, match="no longer active"):
        await registry.execute(
            original["name"], {"request": "stale in-flight request"},
            ToolContext(run_id="run", session_id="session", runtime=object()),
        )
    monkeypatch.setattr(registry, "get", original_get)
    assert registry.get(original["name"]).proposal_id == revision["id"]  # type: ignore[union-attr]


def test_reject_and_restore_never_change_the_active_version(tmp_path) -> None:
    store, registry = _store(tmp_path)
    original = _create(store)
    store.review(original["id"], True)
    rejected = store.revise(
        original["id"], expected_version=1, expected_head_version=1,
        description="A rejected revision must not become live.",
    )
    store.review(rejected["id"], False, expected_version=2)
    assert store.get(original["id"])["status"] == "active"  # type: ignore[index]
    assert registry.get(original["name"]).proposal_id == original["id"]  # type: ignore[union-attr]

    restored = store.revise(
        original["id"], expected_version=1, expected_head_version=2,
    )
    # Restore with no editable fields copies the inspected old row, but the
    # latest row has different content, so this is a real new pending version.
    assert restored["version"] == 3
    assert restored["status"] == "pending"
    assert restored["description"] == original["description"]
    assert store.get(original["id"])["status"] == "active"  # type: ignore[index]
    assert registry.get(original["name"]).proposal_id == original["id"]  # type: ignore[union-attr]


def test_pending_revision_replaces_only_pending_draft(tmp_path) -> None:
    store, registry = _store(tmp_path)
    original = _create(store)
    revision = store.revise(
        original["id"], expected_version=1, expected_head_version=1,
        description="A revised pending draft with enough detail.",
    )
    assert store.get(original["id"])["status"] == "superseded"  # type: ignore[index]
    assert revision["status"] == "pending"
    assert registry.get(original["name"]) is None
    store.review(revision["id"], True)
    assert registry.get(original["name"]).proposal_id == revision["id"]  # type: ignore[union-attr]


def test_stale_lineage_and_review_checks_fail_closed(tmp_path) -> None:
    store, _ = _store(tmp_path)
    original = _create(store)
    revision = store.revise(
        original["id"], expected_version=1, expected_head_version=1,
        description="A pending revision used for stale checks.",
    )
    with pytest.raises(ProposalConflictError):
        store.revise(original["id"], expected_version=1, expected_head_version=1, description="Another stale draft.")
    with pytest.raises(ProposalConflictError):
        store.review(revision["id"], True, expected_version=1)
    assert store.get(revision["id"])["status"] == "pending"  # type: ignore[index]
    assert store.get(original["id"])["status"] == "superseded"  # type: ignore[index]


def test_revision_api_and_export_keep_lineage_but_import_is_neutral(client: TestClient, api_skill_names) -> None:
    name, imported_name = api_skill_names
    created = client.post("/api/proposals", json={
        "name": name,
        "description": "A API revision skill for testing.",
        "instructions": "Use only the explicitly allowed local context and answer with appropriate uncertainty.",
        "allowed_tools": ["memory_search"],
    })
    assert created.status_code == 201, created.text
    original = created.json()["proposal"]
    assert client.post(f"/api/proposals/{original['id']}/review", json={"approve": True, "expected_version": 1}).status_code == 200
    revised = client.post(f"/api/proposals/{original['id']}/revisions", json={
        "expected_version": 1, "expected_head_version": 1,
        "description": "An updated API revision skill for testing.",
        "instructions": "Use only the explicitly allowed local context and answer with a revised concise result.",
        "allowed_tools": ["calculate"],
    })
    assert revised.status_code == 201, revised.text
    revision = revised.json()["proposal"]
    stale = client.post(f"/api/proposals/{revision['id']}/review", json={"approve": True, "expected_version": 1})
    assert stale.status_code == 409
    assert main.proposals.get(revision["id"])["status"] == "pending"  # type: ignore[index]
    assert main.proposals.get(original["id"])["status"] == "active"  # type: ignore[index]
    assert client.get("/api/proposals").json()["proposals"]
    exported = client.get("/api/export").json()
    exported_rows = [item for item in exported["proposals"] if item["name"] == name]
    assert {item["version"] for item in exported_rows} == {1, 2}
    assert all(item["lineage_id"] == original["id"] for item in exported_rows)

    # Import validation deliberately ignores status and lineage. Use a fresh
    # name so this test does not depend on the destination's existing rows.
    imported_payload = {
        "product": "ULTRON ONE", "schema_version": exported["schema_version"],
        "proposals": [{**item, "name": imported_name, "status": "active", "lineage_id": "attacker-controlled"} for item in exported_rows],
    }
    imported = client.post("/api/import", json=imported_payload)
    assert imported.status_code == 200, imported.text
    restored = [item for item in client.get("/api/proposals").json()["proposals"] if item["name"] == imported_name]
    assert len(restored) == 1
    assert restored[0]["status"] == "pending"
    assert restored[0]["version"] == 1
    assert restored[0]["lineage_id"] == restored[0]["id"]
    assert restored[0]["supersedes_id"] is None
    json.dumps(exported, allow_nan=False)
