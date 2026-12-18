from __future__ import annotations

import time

import httpx
import pytest
from fastapi.testclient import TestClient

import backend.main as main
from backend.database import Database
from backend.desktop.catalog import FEATURES
from backend.desktop.reminders import ReminderService
from backend.desktop.weather import forecast


def test_catalog_counts_are_derived_and_honest(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert len(FEATURES) == 87
    assert len({item["id"] for item in FEATURES}) == 87
    assert sum(item["status"] == "ready" for item in FEATURES) == 11
    assert sum(item["status"] == "partial" for item in FEATURES) == 19
    assert sum(item["status"] == "planned" for item in FEATURES) == 57
    browser = client.get("/api/desktop/status").json()
    assert browser["native_shell"] is False
    floating = next(item for item in browser["features"] if item["id"] == "floating-orb")
    assert floating["available"] is False
    assert floating["controllable"] is False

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
    created = client.post("/api/desktop/timers", json={"seconds": 3600, "label": "Pytest persistent timer"})
    assert created.status_code == 201, created.text
    item = created.json()["reminder"]
    assert item["status"] == "scheduled"

    listed = client.get("/api/desktop/reminders")
    assert listed.status_code == 200
    assert any(entry["id"] == item["id"] for entry in listed.json()["reminders"])

    cancelled = client.delete(f"/api/desktop/reminders/{item['id']}")
    assert cancelled.status_code == 200
    assert cancelled.json()["cancelled"] is True
    assert client.delete(f"/api/desktop/reminders/{item['id']}").status_code == 404


def test_due_timer_is_delivered_once(tmp_path) -> None:
    service = ReminderService(Database(tmp_path / "reminders.db"))
    item = service.timer(1, "One-shot test")
    time.sleep(1.1)
    due = service.pop_due()
    assert [entry["id"] for entry in due] == [item["id"]]
    assert due[0]["status"] == "delivered"
    assert service.pop_due() == []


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
