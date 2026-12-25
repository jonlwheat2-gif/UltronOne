from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

import backend.main as main
from backend.database import Database
from backend.desktop.catalog import FEATURES
from backend.desktop.reminders import ReminderService
from backend.desktop.weather import forecast


def test_catalog_counts_are_derived_and_honest(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert len(FEATURES) == 92
    assert len({item["id"] for item in FEATURES}) == 92
    assert sum(item["status"] == "ready" for item in FEATURES) == 10
    assert sum(item["status"] == "partial" for item in FEATURES) == 30
    assert sum(item["status"] == "planned" for item in FEATURES) == 52
    adapters = next(item for item in FEATURES if item["id"] == "provider-adapters")
    assert adapters["status"] == "partial"
    assert adapters["default_enabled"] is True  # Maturity does not unwire core adapters.
    mcp = next(item for item in FEATURES if item["id"] == "mcp-tools")
    assert mcp["status"] == "partial"
    assert mcp["approval_required"] is True
    assert mcp["default_enabled"] is False
    assert next(item for item in FEATURES if item["id"] == "provider-observability")["status"] == "partial"
    configuration = next(item for item in FEATURES if item["id"] == "runtime-configuration")
    assert configuration["status"] == "partial"
    assert configuration["approval_required"] is False
    approvals = next(item for item in FEATURES if item["id"] == "agent-approvals")
    assert approvals["status"] == "partial"
    assert approvals["approval_required"] is True
    lifecycle = next(item for item in FEATURES if item["id"] == "local-model-lifecycle")
    assert lifecycle["status"] == "partial"
    assert lifecycle["approval_required"] is True
    browser = client.get("/api/desktop/status").json()
    assert browser["native_shell"] is False
    floating = next(item for item in browser["features"] if item["id"] == "floating-orb")
    assert floating["available"] is False
    assert floating["controllable"] is False
    runtime_feature = next(item for item in browser["features"] if item["id"] == "runtime-configuration")
    assert runtime_feature["available"] is True
    assert runtime_feature["controllable"] is False

    monkeypatch.setattr(main, "NATIVE_SHELL", True)
    response = client.get("/api/desktop/status")
    assert response.status_code == 200, response.text
    status = response.json()
    assert status["native_shell"] is True
    assert len(status["features"]) == len(FEATURES)
    assert sum(status["counts"][key] for key in ("ready", "partial", "planned")) == len(FEATURES)
    assert status["counts"]["total"] == len(FEATURES)
    weather = next(item for item in status["features"] if item["id"] == "weather-report")
    assert weather["status"] == "ready"
    assert status["pilot"]["active"] is False
    assert status["pilot"]["state"] == "partial"
    assert status["pilot"]["input_execution"] == "unavailable"
    assert status["pilot"]["execution"] is None
    assert status["pilot"]["emergency_stop"]["global_input_hooks_installed"] is False
    assert status["voice"]["native_available"] is False
    browser_voice = next(item for item in status["features"] if item["id"] == "browser-voice")
    assert browser_voice["status"] == "partial"
    assert browser_voice["available"] is True
    assert browser_voice["controllable"] is False
    memory_trust = next(item for item in status["features"] if item["id"] == "memory-trust")
    assert memory_trust["status"] == "partial"
    assert memory_trust["available"] is True
    assert memory_trust["controllable"] is False
    memory_curation = next(item for item in status["features"] if item["id"] == "memory-curation")
    assert memory_curation["status"] == "partial"
    assert memory_curation["available"] is True
    assert memory_curation["controllable"] is False
    assert memory_curation["approval_required"] is True
    network = next(item for item in browser["features"] if item["id"] == "network-auditor")
    assert network["status"] == "partial"
    assert network["available"] is True
    assert network["approval_required"] is True
    assert network["enabled"] is False
    git_sentinel = next(item for item in browser["features"] if item["id"] == "git-sentinel")
    assert git_sentinel["status"] == "partial"
    assert git_sentinel["approval_required"] is True
    assert git_sentinel["controllable"] == git_sentinel["available"]


def test_feature_gates_and_system_telemetry(client: TestClient, native_shell: None) -> None:
    planned = client.patch(
        "/api/desktop/features",
        json={"feature_id": "pilot", "enabled": True},
    )
    assert planned.status_code == 403

    for feature_id in ("system-monitor", "weather-report", "quick-timer", "reminder"):
        response = client.patch(
            "/api/desktop/features",
            json={"feature_id": feature_id, "enabled": True},
        )
        assert response.status_code == 200, (feature_id, response.text)
        assert response.json()["feature"]["enabled"] is True

    system = client.get("/api/desktop/system")
    assert system.status_code == 200, system.text
    assert system.json()["cpu_count"] >= 1
    assert "memory" in system.json()
    assert "active_window" in system.json()


def test_reminder_api_persistence_and_cancellation(client: TestClient, native_shell: None) -> None:
    enabled = client.patch("/api/desktop/features", json={"feature_id": "quick-timer", "enabled": True})
    assert enabled.status_code == 200, enabled.text
    created = client.post("/api/desktop/timers", json={"seconds": 3600, "label": "Pytest persistent timer"})
    assert created.status_code == 201, created.text
    item = created.json()["reminder"]
    assert item["status"] == "scheduled"

    listed = client.get("/api/desktop/reminders")
    assert listed.status_code == 200
    assert any(entry["id"] == item["id"] for entry in listed.json()["reminders"])

    edited = client.patch(f"/api/desktop/reminders/{item['id']}", json={
        "title": "Edited persistent timer",
        "due_at": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
    })
    assert edited.status_code == 200, edited.text
    assert edited.json()["reminder"]["title"] == "Edited persistent timer"
    snoozed = client.post(f"/api/desktop/reminders/{item['id']}/snooze", json={"minutes": 5})
    assert snoozed.status_code == 200, snoozed.text
    assert snoozed.json()["reminder"]["status"] == "scheduled"
    early_ack = client.post(f"/api/desktop/reminders/{item['id']}/delivered")
    assert early_ack.status_code == 409

    cancelled = client.delete(f"/api/desktop/reminders/{item['id']}")
    assert cancelled.status_code == 200
    assert cancelled.json()["cancelled"] is True
    assert client.delete(f"/api/desktop/reminders/{item['id']}").status_code == 404


def test_due_reminder_routes_recover_and_require_explicit_acknowledgment(
    tmp_path, client: TestClient, native_shell: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = ReminderService(Database(tmp_path / "reminder-routes.db"))
    monkeypatch.setattr(main, "reminders", service)
    enabled = client.patch("/api/desktop/features", json={"feature_id": "quick-timer", "enabled": True})
    assert enabled.status_code == 200, enabled.text
    created = client.post("/api/desktop/timers", json={"seconds": 3600, "label": "Route outbox"})
    assert created.status_code == 201, created.text
    item = created.json()["reminder"]
    item_id = item["id"]
    assert set(item) == {
        "id", "title", "kind", "due_at", "created_at", "status",
        "recurrence_type", "recurrence_interval", "recurrence_unit", "recurrence_timezone",
        "revision", "last_acknowledged_at",
    }
    assert item["recurrence_type"] == "none"
    assert item["revision"] == 1

    service.db.execute("UPDATE reminders SET status = 'due', due_at = ? WHERE id = ?", ("2000-01-01T00:00:00+00:00", item_id))
    recovered = client.get("/api/desktop/reminders/due")
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["delivery"] == "persistent_until_acknowledged"
    assert [entry["id"] for entry in recovered.json()["reminders"]] == [item_id]
    assert recovered.json()["reminders"][0]["status"] == "due"
    assert "activity" not in recovered.json()["reminders"][0]

    past_edit = client.patch(f"/api/desktop/reminders/{item_id}", json={"title": "Too late", "due_at": "2000-01-01T00:00:00+00:00"})
    assert past_edit.status_code == 400
    edited = client.patch(f"/api/desktop/reminders/{item_id}", json={
        "title": "Edited due route",
        "due_at": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
    })
    assert edited.status_code == 200, edited.text
    assert edited.json()["reminder"]["status"] == "scheduled"
    assert client.get("/api/desktop/reminders/due").json()["reminders"] == []

    service.db.execute("UPDATE reminders SET status = 'due' WHERE id = ?", (item_id,))
    snoozed = client.post(f"/api/desktop/reminders/{item_id}/snooze", json={"minutes": 5})
    assert snoozed.status_code == 200, snoozed.text
    assert snoozed.json()["reminder"]["status"] == "scheduled"
    assert client.get("/api/desktop/reminders/due").json()["reminders"] == []

    service.db.execute("UPDATE reminders SET status = 'due' WHERE id = ?", (item_id,))
    acknowledged = client.post(f"/api/desktop/reminders/{item_id}/delivered")
    assert acknowledged.status_code == 200, acknowledged.text
    assert acknowledged.json()["reminder"]["status"] == "delivered"
    assert client.post(f"/api/desktop/reminders/{item_id}/delivered").status_code == 409
    assert client.post(f"/api/desktop/reminders/{item_id}/snooze", json={"minutes": 5}).status_code == 409
    assert client.post("/api/desktop/reminders/not-present/delivered").status_code == 404
    assert client.get("/api/desktop/reminders/due").json()["reminders"] == []

    second = client.post("/api/desktop/timers", json={"seconds": 3600, "label": "Cancel due route"}).json()["reminder"]
    service.db.execute("UPDATE reminders SET status = 'due' WHERE id = ?", (second["id"],))
    assert client.delete(f"/api/desktop/reminders/{second['id']}").status_code == 200
    assert client.get("/api/desktop/reminders/due").json()["reminders"] == []


def test_due_timer_retries_until_acknowledged_then_delivers_once(tmp_path) -> None:
    service = ReminderService(Database(tmp_path / "reminders.db"))
    item = service.timer(1, "One-shot test")
    time.sleep(1.1)
    due = service.pop_due()
    assert [entry["id"] for entry in due] == [item["id"]]
    assert due[0]["status"] == "due"
    assert due[0]["activity"]["type"] == "reminder_due"
    assert service.db.query_one("SELECT COUNT(*) AS count FROM events")["count"] == 1
    retry = service.pop_due()
    assert [entry["id"] for entry in retry] == [item["id"]]
    assert "activity" not in retry[0]
    assert service.db.query_one("SELECT COUNT(*) AS count FROM events")["count"] == 1
    delivered = service.acknowledge(item["id"])
    assert delivered is not None and delivered["status"] == "delivered"
    assert service.acknowledge(item["id"]) is None
    assert service.pop_due() == []


def test_due_outbox_survives_reopen_and_batches_without_duplicate_activity(tmp_path) -> None:
    path = tmp_path / "reminder-restart.db"
    db = Database(path)
    service = ReminderService(db)
    items = [
        service.create(f"Batch reminder {index}", datetime.now(timezone.utc) + timedelta(hours=1))
        for index in range(25)
    ]
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    for item in items:
        db.execute("UPDATE reminders SET due_at = ? WHERE id = ?", (past, item["id"]))

    first = service.pop_due()
    assert len(first) == 20
    assert all("activity" in item for item in first)
    assert db.query_one("SELECT COUNT(*) AS count FROM events")["count"] == 20
    # Simulate a runtime restart before any client acknowledges the first batch.
    reopened = ReminderService(Database(path))
    second = reopened.pop_due()
    assert len(second) == 20
    second_new = [item for item in second if "activity" in item]
    assert len(second_new) == 5
    assert {item["id"] for item in second_new}.isdisjoint({item["id"] for item in first})
    assert sum("activity" not in item for item in second) == 15
    assert reopened.db.query_one("SELECT COUNT(*) AS count FROM events")["count"] == 25

    third = reopened.pop_due()
    assert len(third) == 20
    assert all("activity" not in item for item in third)
    assert reopened.db.query_one("SELECT COUNT(*) AS count FROM events")["count"] == 25
    assert len(reopened.due()) == 25
    for item in items:
        assert reopened.acknowledge(item["id"])["status"] == "delivered"
    assert reopened.pop_due() == []
    assert reopened.db.query_one("SELECT COUNT(*) AS count FROM events")["count"] == 25


def test_reminder_timezone_edit_snooze_and_due_cancellation(tmp_path) -> None:
    db = Database(tmp_path / "reminder-controls.db")
    db.set_settings({"timezone": "America/Chicago"})
    service = ReminderService(db)
    naive_due = datetime.now() + timedelta(days=1)
    item = service.create("Timezone reminder", naive_due)
    expected = naive_due.replace(tzinfo=ZoneInfo("America/Chicago")).astimezone(timezone.utc).isoformat()
    assert item["due_at"] == expected

    edited = service.edit(item["id"], "Edited timezone reminder", datetime.now(timezone.utc) + timedelta(days=2))
    assert edited is not None and edited["title"] == "Edited timezone reminder"
    snoozed = service.snooze(item["id"], 10)
    assert snoozed is not None and snoozed["status"] == "scheduled"

    db.execute("UPDATE reminders SET due_at = ? WHERE id = ?", ("2000-01-01T00:00:00+00:00", item["id"]))
    due = service.pop_due()
    assert len(due) == 1 and due[0]["status"] == "due"
    assert service.cancel(item["id"]) is True
    assert service.snooze(item["id"], 5) is None

    delivered = service.create("Delivered snooze", datetime.now(timezone.utc) + timedelta(hours=1))
    db.execute("UPDATE reminders SET due_at = ? WHERE id = ?", ("2000-01-01T00:00:00+00:00", delivered["id"]))
    assert len(service.pop_due()) == 1
    assert service.acknowledge(delivered["id"])["status"] == "delivered"
    assert service.snooze(delivered["id"], 5) is None
    assert service.get(delivered["id"])["status"] == "delivered"


def test_interval_recurrence_coalesces_missed_occurrences_and_survives_reopen(tmp_path) -> None:
    path = tmp_path / "interval-recurrence.db"
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    service = ReminderService(Database(path), clock=lambda: now)
    item = service.create(
        "Every five minutes",
        datetime(2026, 1, 1, 12, 5, tzinfo=timezone.utc),
        recurrence={"type": "interval", "interval": 5, "unit": "minutes", "timezone": "UTC"},
    )
    assert item["recurrence_type"] == "interval"
    assert item["recurrence_interval"] == 5
    assert item["recurrence_unit"] == "minutes"
    assert item["revision"] == 1

    now = datetime(2026, 1, 1, 12, 5, tzinfo=timezone.utc)
    first = service.pop_due()
    assert len(first) == 1 and first[0]["status"] == "due"
    assert first[0]["revision"] == 2
    assert service.pop_due()[0]["revision"] == 2
    assert "activity" not in service.pop_due()[0]

    now = datetime(2026, 1, 1, 12, 17, tzinfo=timezone.utc)
    acknowledged = service.acknowledge(item["id"])
    assert acknowledged["status"] == "scheduled"
    assert acknowledged["due_at"] == "2026-01-01T12:20:00+00:00"
    assert acknowledged["revision"] == 3
    assert acknowledged["last_acknowledged_at"] == now.isoformat()
    assert service.pop_due() == []

    # The next occurrence matures once, then several missed occurrences collapse
    # into one acknowledgment and one future row rather than a catch-up burst.
    now = datetime(2026, 1, 1, 12, 20, tzinfo=timezone.utc)
    assert len(service.pop_due()) == 1
    now = datetime(2026, 1, 1, 12, 58, tzinfo=timezone.utc)
    acknowledged = service.acknowledge(item["id"])
    assert acknowledged["due_at"] == "2026-01-01T13:00:00+00:00"
    assert acknowledged["status"] == "scheduled"
    assert service.db.query_one("SELECT COUNT(*) AS count FROM events")["count"] == 2
    assert service.pop_due() == []

    reopened = ReminderService(Database(path), clock=lambda: now)
    assert reopened.get(item["id"])["due_at"] == acknowledged["due_at"]
    assert reopened.get(item["id"])["revision"] == acknowledged["revision"]
    assert reopened.pop_due() == []


def test_daily_recurrence_defines_dst_gap_and_fold_behavior(tmp_path) -> None:
    now = datetime(2026, 3, 6, 12, 0, tzinfo=timezone.utc)
    service = ReminderService(Database(tmp_path / "dst-gap.db"), clock=lambda: now)
    item = service.create(
        "DST gap",
        datetime(2026, 3, 7, 2, 30),
        recurrence={"type": "daily", "timezone": "America/Chicago"},
    )
    assert item["due_at"] == "2026-03-07T08:30:00+00:00"
    now = datetime.fromisoformat(item["due_at"])
    service.pop_due()
    item = service.acknowledge(item["id"])
    # 02:30 does not exist on March 8; shift by the one-hour gap to 03:30.
    assert item["due_at"] == "2026-03-08T08:30:00+00:00"
    assert service.db.query_one(
        "SELECT recurrence_wall_time FROM reminders WHERE id = ?", (item["id"],)
    )[0] == "02:30:00"

    now = datetime.fromisoformat(item["due_at"])
    service.pop_due()
    item = service.acknowledge(item["id"])
    # The following day returns to the stored 02:30 wall time, now in CDT.
    assert item["due_at"] == "2026-03-09T07:30:00+00:00"

    now = datetime(2026, 10, 30, 12, 0, tzinfo=timezone.utc)
    fold_service = ReminderService(Database(tmp_path / "dst-fold.db"), clock=lambda: now)
    fold = fold_service.create(
        "DST fold",
        datetime(2026, 10, 31, 1, 30),
        recurrence={"type": "daily", "timezone": "America/Chicago"},
    )
    now = datetime.fromisoformat(fold["due_at"])
    fold_service.pop_due()
    fold = fold_service.acknowledge(fold["id"])
    # November 1 at 01:30 is ambiguous; choose the earlier (CDT) instant.
    assert fold["due_at"] == "2026-11-01T06:30:00+00:00"
    now = datetime.fromisoformat(fold["due_at"])
    fold_service.pop_due()
    fold = fold_service.acknowledge(fold["id"])
    assert fold["due_at"] == "2026-11-02T07:30:00+00:00"


def test_calendar_recurrence_coalesces_missed_dst_occurrences_and_keeps_wall_anchor(tmp_path) -> None:
    now = datetime(2026, 3, 6, 12, 0, tzinfo=timezone.utc)
    service = ReminderService(Database(tmp_path / "missed-calendar.db"), clock=lambda: now)
    item = service.create(
        "Missed calendar occurrences",
        datetime(2026, 3, 7, 2, 30),
        recurrence={"type": "daily", "timezone": "America/Chicago"},
    )
    now = datetime.fromisoformat(item["due_at"])
    assert len(service.pop_due()) == 1

    # March 8's gap occurrence, March 9, and March 10 have all elapsed. One
    # acknowledgment advances directly to March 11 without a catch-up burst.
    now = datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)
    acknowledged = service.acknowledge(item["id"])
    assert acknowledged["due_at"] == "2026-03-11T07:30:00+00:00"
    assert acknowledged["status"] == "scheduled"
    assert service.db.query_one(
        "SELECT recurrence_wall_time FROM reminders WHERE id = ?", (item["id"],)
    )[0] == "02:30:00"
    assert service.db.query_one("SELECT COUNT(*) FROM events")[0] == 1
    assert service.pop_due() == []


def test_fixed_interval_recurrence_uses_elapsed_utc_time_across_dst(tmp_path) -> None:
    now = datetime(2026, 3, 6, 12, 0, tzinfo=timezone.utc)
    service = ReminderService(Database(tmp_path / "fixed-dst.db"), clock=lambda: now)
    item = service.create(
        "Elapsed daily interval",
        datetime(2026, 3, 7, 2, 30),
        recurrence={
            "type": "interval", "interval": 1, "unit": "days",
            "timezone": "America/Chicago",
        },
    )
    assert item["due_at"] == "2026-03-07T08:30:00+00:00"
    now = datetime.fromisoformat(item["due_at"])
    service.pop_due()
    item = service.acknowledge(item["id"])
    # Elapsed 24 hours, not the local 02:30 wall-time rule: this is 03:30 CDT.
    assert item["due_at"] == "2026-03-08T08:30:00+00:00"
    now = datetime.fromisoformat(item["due_at"])
    service.pop_due()
    item = service.acknowledge(item["id"])
    assert item["due_at"] == "2026-03-09T08:30:00+00:00"


def test_weekly_recurrence_snooze_edit_and_cancel_reanchor_or_stop(tmp_path) -> None:
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    service = ReminderService(Database(tmp_path / "weekly.db"), clock=lambda: now)
    item = service.create(
        "Every other week",
        datetime(2026, 1, 8, 9, 0),
        recurrence={"type": "weekly", "interval": 2, "timezone": "America/Chicago"},
    )
    snoozed = service.snooze(item["id"], 10)
    assert snoozed["status"] == "scheduled"
    assert snoozed["due_at"] == "2026-01-01T12:10:00+00:00"
    assert snoozed["recurrence_type"] == "weekly"
    assert snoozed["revision"] == item["revision"] + 1

    edited = service.edit(item["id"], "Edited weekly", datetime(2026, 1, 10, 9, 0))
    assert edited["recurrence_type"] == "weekly"
    assert edited["recurrence_interval"] == 2
    assert edited["due_at"] == "2026-01-10T15:00:00+00:00"
    assert service.db.query_one(
        "SELECT recurrence_wall_time FROM reminders WHERE id = ?", (item["id"],)
    )[0] == "09:00:00"

    now = datetime.fromisoformat(edited["due_at"])
    service.pop_due()
    acknowledged = service.acknowledge(item["id"])
    assert acknowledged["due_at"] == "2026-01-24T15:00:00+00:00"
    assert service.cancel(item["id"]) is True
    assert service.acknowledge(item["id"]) is None
    assert service.pop_due() == []


def test_recurrence_validation_rejects_ambiguous_or_unbounded_rules(tmp_path) -> None:
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    service = ReminderService(Database(tmp_path / "validation.db"), clock=lambda: now)
    due = now + timedelta(hours=1)
    invalid_rules = (
        {"type": "cron"},
        {"type": "interval", "interval": 0, "unit": "minutes"},
        {"type": "interval", "interval": True, "unit": "minutes"},
        {"type": "interval", "interval": 1, "unit": "weeks"},
        {"type": "daily", "interval": 366},
        {"type": "weekly", "interval": 53},
        {"type": "daily", "timezone": "Not/A_Zone"},
        {"type": "daily", "unexpected": True},
    )
    for rule in invalid_rules:
        with pytest.raises(ValueError):
            service.create("Invalid recurrence", due, recurrence=rule)
    assert service.list() == []


def test_recurring_acknowledgment_has_one_atomic_winner(tmp_path) -> None:
    path = tmp_path / "atomic-recurrence.db"
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    service = ReminderService(Database(path), clock=lambda: now)
    item = service.create(
        "Atomic recurrence",
        now + timedelta(minutes=1),
        recurrence={"type": "interval", "interval": 1, "unit": "minutes", "timezone": "UTC"},
    )
    now = datetime(2026, 1, 1, 12, 1, tzinfo=timezone.utc)
    service.pop_due()
    other = ReminderService(Database(path), clock=lambda: now)
    barrier = Barrier(2)

    def claim(candidate: ReminderService):
        barrier.wait()
        return candidate.acknowledge(item["id"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, (service, other)))
    assert sum(result is not None for result in results) == 1
    winner = next(result for result in results if result is not None)
    assert winner["status"] == "scheduled"
    assert winner["due_at"] == "2026-01-01T12:02:00+00:00"
    assert winner["revision"] == 3
    assert service.due() == []


def test_recurring_reminder_routes_preserve_rules_and_validate_input(
    tmp_path, client: TestClient, native_shell: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 3, 6, 12, 0, tzinfo=timezone.utc)
    service = ReminderService(Database(tmp_path / "recurrence-routes.db"), clock=lambda: now)
    monkeypatch.setattr(main, "reminders", service)
    enabled = client.patch("/api/desktop/features", json={"feature_id": "reminder", "enabled": True})
    assert enabled.status_code == 200, enabled.text
    created = client.post("/api/desktop/reminders", json={
        "title": "Route recurrence",
        # Browser recurring forms send rule-local wall time, not a pre-offset ISO instant.
        "due_at": "2026-03-07T02:30",
        "recurrence": {"type": "daily", "interval": 1, "timezone": "America/Chicago"},
    })
    assert created.status_code == 201, created.text
    item = created.json()["reminder"]
    assert item["due_at"] == "2026-03-07T08:30:00+00:00"
    assert item["recurrence_type"] == "daily"
    assert item["recurrence_interval"] == 1
    assert item["recurrence_unit"] == "days"

    # A title-only browser edit sends the same zoned wall time. It must not
    # reinterpret that value in the browser's zone or lose the DST anchor.
    edited = client.patch(f"/api/desktop/reminders/{item['id']}", json={
        "title": "Route recurrence edited",
        "due_at": "2026-03-07T02:30",
        "recurrence": {"type": "daily", "interval": 1, "unit": "days", "timezone": "America/Chicago"},
    })
    assert edited.status_code == 200, edited.text
    assert edited.json()["reminder"]["due_at"] == item["due_at"]
    assert edited.json()["reminder"]["recurrence_type"] == "daily"
    assert edited.json()["reminder"]["revision"] > item["revision"]

    now = datetime.fromisoformat(item["due_at"])
    service.pop_due()
    acknowledged = client.post(f"/api/desktop/reminders/{item['id']}/delivered")
    assert acknowledged.status_code == 200, acknowledged.text
    assert acknowledged.json()["reminder"]["status"] == "scheduled"
    assert acknowledged.json()["reminder"]["due_at"] == "2026-03-08T08:30:00+00:00"
    assert acknowledged.json()["reminder"]["recurrence_type"] == "daily"
    assert service.db.query_one(
        "SELECT recurrence_wall_time FROM reminders WHERE id = ?", (item["id"],)
    )[0] == "02:30:00"

    now = datetime.fromisoformat(acknowledged.json()["reminder"]["due_at"])
    service.pop_due()
    acknowledged = client.post(f"/api/desktop/reminders/{item['id']}/delivered")
    assert acknowledged.status_code == 200, acknowledged.text
    assert acknowledged.json()["reminder"]["due_at"] == "2026-03-09T07:30:00+00:00"

    removed = client.patch(f"/api/desktop/reminders/{item['id']}", json={
        "title": "One shot again",
        "due_at": "2026-03-10T02:30",
        "recurrence": {"type": "none", "timezone": "America/Chicago"},
    })
    assert removed.status_code == 200, removed.text
    assert removed.json()["reminder"]["recurrence_type"] == "none"
    assert removed.json()["reminder"]["due_at"] == "2026-03-10T07:30:00+00:00"

    invalid = client.post("/api/desktop/reminders", json={
        "title": "Invalid route recurrence",
        "due_at": "2026-03-10T02:30",
        "recurrence": {"type": "interval", "unit": "weeks", "timezone": "UTC"},
    })
    assert invalid.status_code == 400
    for recurrence in (
        {"type": "daily", "interval": True, "timezone": "UTC"},
        {"type": "daily", "interval": 1.0, "timezone": "UTC"},
        {"type": "daily", "interval": 1.5, "timezone": "UTC"},
        {"type": "daily", "interval": "2", "timezone": "UTC"},
        {"type": "daily", "unexpected": True, "timezone": "UTC"},
        {"type": "daily", "timezone": 42},
    ):
        response = client.post("/api/desktop/reminders", json={
            "title": "Malformed route recurrence",
            "due_at": "2026-03-10T02:30",
            "recurrence": recurrence,
        })
        assert response.status_code == 422, response.text
    for payload in (
        {"title": "Unknown top-level field", "due_at": "2026-03-10T02:30", "recurrance": {"type": "daily"}},
        {"title": "Numeric due instant", "due_at": 1_773_000_000},
        {"title": 42, "due_at": "2026-03-10T02:30"},
    ):
        response = client.post("/api/desktop/reminders", json=payload)
        assert response.status_code == 422, response.text
    malformed_edit = client.patch(f"/api/desktop/reminders/{item['id']}", json={
        "title": "Malformed edit",
        "due_at": "2026-03-10T02:30",
        "recurrence": {"type": "daily", "interval": False, "timezone": "UTC"},
    })
    assert malformed_edit.status_code == 422, malformed_edit.text


@pytest.mark.asyncio
async def test_weather_mapping_with_mock_transport() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "geocoding-api.open-meteo.com":
            assert request.url.params["name"] == "Denham Springs, Louisiana"
            return httpx.Response(200, json={"results": [{"name": "Denham Springs", "admin1": "Louisiana", "country": "United States", "latitude": 30.46, "longitude": -90.96}]}, request=request)
        assert request.url.host == "api.open-meteo.com"
        return httpx.Response(200, json={
            "timezone": "America/Chicago",
            "current": {"time": "2026-12-18T12:00", "temperature_2m": 15.9, "relative_humidity_2m": 50, "apparent_temperature": 15.2, "weather_code": 0, "wind_speed_10m": 7.3},
            "current_units": {"temperature_2m": "°C", "wind_speed_10m": "km/h"},
            "daily": {"time": ["2026-12-18"], "weather_code": [0], "temperature_2m_max": [18.0], "temperature_2m_min": [9.0], "precipitation_probability_max": [5]},
        }, request=request)

    result = await forecast("Denham Springs, Louisiana", httpx.MockTransport(handler))
    assert result["current"]["summary"] == "Clear sky"
    assert result["current"]["temperature"] == 15.9
    assert result["daily"][0]["high"] == 18.0
    assert result["source"] == "Open-Meteo · no API key"
