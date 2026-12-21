from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from backend.database import Database, utc_now
from backend.run_history import JOURNAL_TYPE, RunHistoryStore


def make_db(tmp_path) -> tuple[Database, str]:
    db = Database(tmp_path / "history.db")
    session_id = "history-session"
    now = utc_now()
    db.execute(
        "INSERT INTO sessions(id, title, created_at, updated_at) VALUES (?, 'Private title', ?, ?)",
        (session_id, now, now),
    )
    return db, session_id


def add_run(
    db: Database,
    run_id: str,
    session_id: str,
    *,
    status: str = "completed",
    created_at: str = "2026-01-01T00:00:00+00:00",
    error: str | None = None,
) -> None:
    db.execute(
        "INSERT INTO runs(id, session_id, status, provider, model, error, created_at, completed_at) "
        "VALUES (?, ?, ?, 'Local provider', 'local-model', ?, ?, ?)",
        (
            run_id,
            session_id,
            status,
            error,
            created_at,
            created_at if status in {"completed", "cancelled", "failed"} else None,
        ),
    )


def test_history_is_bounded_and_never_returns_private_payloads(tmp_path) -> None:
    db, session_id = make_db(tmp_path)
    store = RunHistoryStore(db, journal_limit=20, run_journal_limit=10)
    add_run(
        db,
        "run-private",
        session_id,
        status="failed",
        error="raw provider secret and private prompt",
    )
    assert store.record(
        "run-private", session_id, "run_failed", error_kind="provider"
    )
    # Simulate a damaged/older writer. Extra fields and titles are untrusted and
    # must not become a passthrough for prompts, arguments, or raw exceptions.
    db.add_event(
        JOURNAL_TYPE,
        "private title must not be returned",
        json.dumps({
            "version": 1,
            "kind": "tool_started",
            "data": {
                "tool": "record",
                "arguments": {"value": "private tool argument"},
                "result": "private tool result",
            },
            "prompt": "private prompt",
        }),
        run_id="run-private",
        session_id=session_id,
    )
    db.add_event(
        JOURNAL_TYPE,
        "malformed private payload",
        "{not-json-private",
        run_id="run-private",
        session_id=session_id,
    )
    db.add_event(
        JOURNAL_TYPE,
        "wrongly typed private payload",
        json.dumps({
            "version": 1,
            "kind": "tool_started",
            "data": {"tool": 123, "arguments": "private wrong-type argument"},
        }),
        run_id="run-private",
        session_id=session_id,
    )
    db.add_event(
        JOURNAL_TYPE,
        "boolean version private payload",
        json.dumps({
            "version": True,
            "kind": "run_completed",
            "data": {"status": "completed", "private": "boolean-version-secret"},
        }),
        run_id="run-private",
        session_id=session_id,
    )

    detail = store.detail("run-private")
    assert detail is not None
    encoded = json.dumps(detail)
    for private in (
        "raw provider secret",
        "private prompt",
        "private tool argument",
        "private tool result",
        "private wrong-type argument",
        "boolean-version-secret",
        "private title",
        "malformed private payload",
        "wrongly typed private payload",
        "boolean version private payload",
    ):
        assert private not in encoded
    assert all(
        not {"arguments", "result", "prompt"} & set(entry["data"])
        for entry in detail["journal"]
    )
    assert detail["run"]["error_kind"] == "provider"
    assert detail["invalid_journal_entries"] == 3
    assert detail["journal"][-1]["data"] == {"tool": "record"}
    assert detail["journal"][-1]["title"] == "Tool execution started"
    assert "error" not in detail["run"]

    listing = store.list(active_run_ids={"run-private"})
    assert listing["total"] == 1
    assert listing["runs"][0]["error_kind"] == "provider"
    assert listing["runs"][0]["active"] is True
    assert "raw provider secret" not in json.dumps(listing)
    assert "private tool argument" not in json.dumps(listing)


def test_legacy_runs_have_an_explicit_empty_journal_state(tmp_path) -> None:
    db, session_id = make_db(tmp_path)
    store = RunHistoryStore(db)
    add_run(db, "legacy", session_id, status="failed", error="legacy raw error")

    detail = store.detail("legacy")
    assert detail is not None
    assert detail["journal"] == []
    assert detail["journal_available"] is False
    assert detail["run"]["error_kind"] is None
    assert detail["counts_complete"] is False
    assert "legacy raw error" not in json.dumps(detail)


def test_retention_caps_are_atomic_and_completeness_is_conservative(tmp_path) -> None:
    db, session_id = make_db(tmp_path)
    store = RunHistoryStore(db, journal_limit=5, run_journal_limit=3)
    add_run(db, "run", session_id)
    add_run(db, "other", session_id)

    for index in range(4):
        assert store.record("run", session_id, "tool_started", tool=f"tool-{index}")
    for index in range(4):
        assert store.record("other", session_id, "tool_started", tool=f"other-{index}")

    assert db.query_one(
        "SELECT COUNT(*) AS count FROM events WHERE type = ?", (JOURNAL_TYPE,)
    )["count"] == 5
    assert db.query_one(
        "SELECT COUNT(*) AS count FROM events WHERE type = ? AND run_id = 'run'",
        (JOURNAL_TYPE,),
    )["count"] <= 3
    detail = store.detail("run")
    assert detail is not None
    assert len(detail["journal"]) <= 3
    assert detail["journal_truncated"] is True
    assert detail["counts_complete"] is False
    assert all(item["outcome_unknown"] == 0 for item in detail["tools"])


def test_history_pagination_validation_and_tool_outcome_accounting(tmp_path) -> None:
    db, session_id = make_db(tmp_path)
    store = RunHistoryStore(db)
    for index in range(3):
        add_run(
            db,
            f"run-{index}",
            session_id,
            created_at=f"2026-01-0{index + 1}T00:00:00+00:00",
        )

    first = store.list(limit=2, offset=0, active_run_ids={"run-2"})
    assert [item["id"] for item in first["runs"]] == ["run-2", "run-1"]
    assert first["has_more"] is True
    assert first["runs"][0]["active"] is True
    second = store.list(limit=2, offset=2)
    assert [item["id"] for item in second["runs"]] == ["run-0"]
    assert second["has_more"] is False
    with pytest.raises(ValueError):
        store.list(limit=101)
    with pytest.raises(ValueError):
        store.list(offset=-1)

    add_run(db, "active", session_id, status="running")
    store.record("active", session_id, "tool_started", tool="record")
    active = store.detail("active", active=True)
    assert active is not None
    assert active["tools"][0]["in_progress"] == 1
    assert active["tools"][0]["outcome_unknown"] == 0

    db.execute("UPDATE runs SET status = 'cancelled', completed_at = ? WHERE id = 'active'", (utc_now(),))
    store.record("active", session_id, "run_cancelled", reason="cancelled")
    stopped = store.detail("active")
    assert stopped is not None
    assert stopped["tools"][0]["in_progress"] == 0
    assert stopped["tools"][0]["outcome_unknown"] == 1


def test_journal_writer_and_reader_reject_invalid_facts_and_limits(tmp_path) -> None:
    db, session_id = make_db(tmp_path)
    store = RunHistoryStore(db)
    add_run(db, "run", session_id)
    with pytest.raises(ValueError, match="Unknown run journal kind"):
        store.record("run", session_id, "raw_error", error_kind="private")
    with pytest.raises(ValueError, match="Missing required"):
        store.record("run", session_id, "tool_started")
    with pytest.raises(ValueError, match="Invalid run_completed"):
        store.record("run", session_id, "run_completed", status="failed")
    with pytest.raises(ValueError, match="Invalid run_started"):
        store.record("run", session_id, "run_started", status="completed")
    with pytest.raises(ValueError, match="Invalid approval_decided"):
        store.record(
            "run", session_id, "approval_decided", decision="maybe", call_count=1
        )
    with pytest.raises(ValueError, match="Invalid provider_fallback"):
        store.record(
            "run", session_id, "provider_fallback",
            provider="fake", model="fake", before_tools=False,
        )
    with pytest.raises(ValueError, match="Invalid tool_completed"):
        store.record("run", session_id, "tool_completed", tool="record", status="unknown")
    with pytest.raises(ValueError, match="Invalid runtime_restarted"):
        store.record(
            "run", session_id, "runtime_restarted",
            error_kind="restart", authorization_resumed=True,
        )

    invalid_payloads = [
        {"version": 1, "kind": "run_completed", "data": {"status": "failed"}},
        {"version": 1, "kind": "run_started", "data": {"status": "completed"}},
        {
            "version": 1,
            "kind": "approval_decided",
            "data": {"decision": "maybe", "call_count": 1},
        },
        {
            "version": 1,
            "kind": "provider_fallback",
            "data": {"provider": "fake", "model": "fake", "before_tools": False},
        },
        {
            "version": 1,
            "kind": "tool_completed",
            "data": {"tool": "record", "status": "unknown"},
        },
        {
            "version": 1,
            "kind": "runtime_restarted",
            "data": {"error_kind": "restart", "authorization_resumed": True},
        },
    ]
    for payload in invalid_payloads:
        db.add_event(
            JOURNAL_TYPE, "untrusted contradictory fact", json.dumps(payload),
            run_id="run", session_id=session_id,
        )
    detail = store.detail("run")
    assert detail is not None
    assert detail["journal"] == []
    assert detail["invalid_journal_entries"] == len(invalid_payloads)
    assert detail["journal_available"] is True
    assert detail["counts_complete"] is False

    with pytest.raises(ValueError):
        RunHistoryStore(db, journal_limit=0)
    with pytest.raises(ValueError):
        RunHistoryStore(db, journal_limit=2, run_journal_limit=3)


def test_history_routes_activity_feed_and_export_boundaries(
    client: TestClient,
    session_id: str,
) -> None:
    private_prompt = "History route private prompt 7f3ab881"
    response = client.post("/api/chat", json={
        "session_id": session_id,
        "content": private_prompt,
        "provider_id": "demo",
        "wait_for_completion": True,
    })
    assert response.status_code == 200, response.text
    run_id = response.json()["run_id"]
    assert response.json()["status"] == "completed"

    detail_response = client.get(f"/api/agent/runs/{run_id}/history")
    assert detail_response.status_code == 200, detail_response.text
    detail = detail_response.json()
    assert detail["run"]["id"] == run_id
    assert detail["run"]["status"] == "completed"
    assert [entry["kind"] for entry in detail["journal"]] == [
        "run_started", "provider_selected", "run_completed",
    ]
    assert private_prompt not in json.dumps(detail)
    assert "error" not in detail["run"]

    list_response = client.get("/api/agent/runs?limit=1&offset=0")
    assert list_response.status_code == 200, list_response.text
    listing = list_response.json()
    assert len(listing["runs"]) == 1
    assert listing["runs"][0]["id"] == run_id
    assert listing["limit"] == 1
    assert private_prompt not in json.dumps(listing)
    assert client.get("/api/agent/runs?limit=101").status_code == 422
    assert client.get("/api/agent/runs/not-present/history").status_code == 404

    activity = client.get("/api/events?limit=200")
    assert activity.status_code == 200
    assert all(event["type"] != JOURNAL_TYPE for event in activity.json()["events"])

    exported = client.get("/api/export")
    assert exported.status_code == 200
    assert "runs" not in exported.json()
    assert "events" not in exported.json()
    assert JOURNAL_TYPE not in json.dumps(exported.json())
