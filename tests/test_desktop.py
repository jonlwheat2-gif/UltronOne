from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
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
    assert len(FEATURES) == 91
    assert len({item["id"] for item in FEATURES}) == 91
    assert sum(item["status"] == "ready" for item in FEATURES) == 11
    assert sum(item["status"] == "partial" for item in FEATURES) == 27
    assert sum(item["status"] == "planned" for item in FEATURES) == 53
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
    assert set(item) == {"id", "title", "kind", "due_at", "created_at", "status"}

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
