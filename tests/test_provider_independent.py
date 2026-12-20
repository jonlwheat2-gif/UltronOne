from __future__ import annotations

import copy
import json

import pytest
from fastapi.testclient import TestClient

import backend.main as main
from backend.database import Database
from backend.network import NetworkPolicyError, OutboundTarget, validate_local_only_target
from backend.providers import ProviderConfig, ProviderError, ModelResponse, adapter_for
from backend.providers.capabilities import normalize_model_details
from backend.providers.policy import ORDER_SETTING, POLICIES_SETTING, local_only as saved_local_only
from backend.providers.telemetry import EVENT_LIMIT, EVENT_TYPE, ProviderTelemetry


def provider_payload(name: str, *, local_only: bool = False, make_active: bool = False) -> dict:
    return {
        "name": name,
        "kind": "openai_compatible",
        "base_url": "https://provider.invalid/v1",
        "model": "test-model",
        "local_only": local_only,
        "make_active": make_active,
    }


def create_provider(client: TestClient, name: str, *, local_only: bool = False, make_active: bool = False) -> str:
    response = client.post("/api/providers", json=provider_payload(
        name,
        local_only=local_only,
        make_active=make_active,
    ))
    assert response.status_code == 201, response.text
    return response.json()["provider"]["id"]


def test_model_capability_normalization_is_bounded_and_honest() -> None:
    details, truncated = normalize_model_details({
        "data": [
            {
                "id": "rich-model",
                "context_length": "8192",
                "capabilities": {"tools": True, "streaming": False},
                "supported_parameters": ["tools", "response_format"],
                "architecture": {"input_modalities": ["text", "image"]},
            },
            {"id": "explicit-no", "vision": False, "max_model_len": 4096},
            "plain-model",
            {"name": "named-model"},
            {"id": "rich-model", "vision": True},
        ]
    })
    assert truncated is False
    assert [item["id"] for item in details] == ["explicit-no", "named-model", "plain-model", "rich-model"]
    rich = details[-1]
    assert rich["context_length"] == 8192
    assert rich["capabilities"] == {
        "tools": True,
        "vision": True,
        "streaming": False,
        "structured_output": True,
    }
    assert rich["capability_source"] == "endpoint"
    assert details[0]["capabilities"]["vision"] is False
    assert details[0]["context_length"] == 4096
    assert details[1]["capability_source"] == "unknown"
    assert all(value is None for value in details[2]["capabilities"].values())

    many, truncated = normalize_model_details([{"id": f"model-{index}"} for index in range(205)])
    assert truncated is True
    assert len(many) == 200
    nonstandard, _ = normalize_model_details(["one", {"name": "two"}, 4, None])
    assert [item["id"] for item in nonstandard] == ["one", "two"]
    long_id, _ = normalize_model_details([{"id": "x" * 301}])
    assert len(long_id[0]["id"]) == 300
    huge_number, _ = normalize_model_details([{"id": "huge", "context_length": "9" * 5000}])
    assert huge_number[0]["context_length"] is None


def test_local_only_target_rejects_public_and_mixed_addresses() -> None:
    assert saved_local_only({POLICIES_SETTING: {}}, "missing") is False
    assert saved_local_only({POLICIES_SETTING: {"id": None}}, "id") is True
    assert saved_local_only({POLICIES_SETTING: {"id": "bad"}}, "id") is True
    assert saved_local_only({POLICIES_SETTING: {"id": {}}}, "id") is True
    assert saved_local_only({POLICIES_SETTING: {"id": {"local_only": False}}}, "id") is False
    assert saved_local_only({POLICIES_SETTING: "bad"}, "id") is True
    validate_local_only_target(OutboundTarget("localhost", 11434, ("127.0.0.1",)))
    validate_local_only_target(OutboundTarget("lan", 443, ("192.168.1.20",)))
    with pytest.raises(NetworkPolicyError, match="Local-only"):
        validate_local_only_target(OutboundTarget("public", 443, ("93.184.216.34",)))
    with pytest.raises(NetworkPolicyError, match="Local-only"):
        validate_local_only_target(OutboundTarget("mixed", 443, ("127.0.0.1", "93.184.216.34")))


@pytest.mark.asyncio
async def test_adapter_enforces_local_only_after_address_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    async def public_target(url: str, *, allow_private: bool = False) -> OutboundTarget:
        return OutboundTarget("provider.invalid", 443, ("93.184.216.34",))

    monkeypatch.setattr("backend.providers.base.validate_outbound_url", public_target)
    adapter = adapter_for(ProviderConfig(
        id="local-policy",
        name="Local policy",
        kind="openai_compatible",
        base_url="https://provider.invalid/v1",
        model="test-model",
        local_only=True,
    ))
    with pytest.raises(ProviderError, match="Local-only"):
        await adapter.complete([{"role": "user", "content": "must not be sent"}], [])


def test_discovery_enforces_local_only_before_http(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def public_target(url: str, *, allow_private: bool = False) -> OutboundTarget:
        return OutboundTarget("provider.invalid", 443, ("93.184.216.34",))

    monkeypatch.setattr(main, "validate_outbound_url", public_target)
    response = client.post("/api/providers/models", json={
        **provider_payload("Local discovery", local_only=True),
        "base_url": "https://provider.invalid/v1",
    })
    assert response.status_code == 403
    assert "Local-only" in response.json()["detail"]


def test_routing_validation_policy_updates_and_import_safety(client: TestClient) -> None:
    original = {
        key: copy.deepcopy(main.db.get_settings().get(key))
        for key in (POLICIES_SETTING, ORDER_SETTING, "provider_failover")
    }
    created: list[str] = []
    try:
        first = create_provider(client, "Routing first", local_only=False)
        second = create_provider(client, "Routing second", local_only=True)
        created.extend((first, second))
        listed = client.get("/api/providers").json()["providers"]
        assert next(item for item in listed if item["id"] == first)["local_only"] is False
        assert next(item for item in listed if item["id"] == second)["local_only"] is True

        duplicate = client.put("/api/providers/routing", json={"order": [first, first]})
        assert duplicate.status_code == 400
        unknown = client.put("/api/providers/routing", json={"local_only": {"missing": True}})
        assert unknown.status_code == 400
        non_boolean = client.put("/api/providers/routing", json={"local_only": {first: "yes"}})
        assert non_boolean.status_code == 400

        updated = client.put("/api/providers/routing", json={
            "order": [second, first],
            "local_only": {first: True},
        })
        assert updated.status_code == 200, updated.text
        body = updated.json()
        assert body["order"].index(second) < body["order"].index(first)
        assert body["local_only"][first] is True
        assert body["local_only"][second] is True

        exported = client.get("/api/export").json()
        assert POLICIES_SETTING not in exported["settings"]
        assert ORDER_SETTING not in exported["settings"]
        assert "provider_failover" not in exported["settings"]
        assert all("local_only" not in item for item in exported["providers"])
        imported = client.post("/api/import", json={
            "product": "ULTRON ONE",
            "schema_version": 5,
            "settings": {
                POLICIES_SETTING: {first: {"local_only": False}},
                ORDER_SETTING: [],
                "provider_failover": True,
            },
        })
        assert imported.status_code == 200, imported.text
        settings = main.db.get_settings()
        assert settings[POLICIES_SETTING][first] == {"local_only": True}
        assert settings[ORDER_SETTING] == [second, first]
        assert settings["provider_failover"] == original["provider_failover"]

        changed = client.put(f"/api/providers/{first}", json=provider_payload(
            "Routing first renamed",
            local_only=False,
        ))
        assert changed.status_code == 200, changed.text
        assert changed.json()["provider"]["local_only"] is False
    finally:
        for provider_id in created:
            client.delete(f"/api/providers/{provider_id}")
        main.db.set_settings(original)


@pytest.mark.asyncio
@pytest.mark.parametrize("backup_local_only", [False, True])
async def test_local_only_failover_and_call_telemetry(
    client: TestClient,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
    backup_local_only: bool,
) -> None:
    import backend.agent as agent_module

    original = {
        key: copy.deepcopy(main.db.get_settings().get(key))
        for key in (POLICIES_SETTING, ORDER_SETTING, "provider_failover", "active_provider")
    }
    created: list[str] = []
    run_id = ""
    try:
        primary = create_provider(client, "Telemetry primary", local_only=True, make_active=True)
        backup = create_provider(client, "Telemetry backup", local_only=backup_local_only)
        created.extend((primary, backup))
        response = client.put("/api/providers/routing", json={"order": [primary, backup]})
        assert response.status_code == 200, response.text
        main.db.set_settings({"provider_failover": True})
        calls: list[str] = []

        class FakeAdapter:
            def __init__(self, provider_id: str):
                self.provider_id = provider_id

            async def complete(self, messages, tools):
                calls.append(self.provider_id)
                if self.provider_id == primary:
                    raise ProviderError("primary unavailable")
                return ModelResponse(
                    content="unique backup response that telemetry must not store",
                    usage={"input": 2, "output": 3, "total": 5},
                )

        monkeypatch.setattr(agent_module, "adapter_for", lambda config: FakeAdapter(config.id))
        events: list[dict] = []

        async def emit(event: dict) -> None:
            events.append(event)

        result = await main.runtime.run(session_id, "unique prompt that telemetry must not store", emit)
        run_id = result["run_id"]
        if backup_local_only:
            assert result["status"] == "completed", result
            assert calls == [primary, backup]
            fallback = next(event for event in events if event["type"] == "provider_fallback")
            assert fallback["provider"]["local_only"] is True
        else:
            assert result["status"] == "failed", result
            assert calls == [primary]
            assert "Local-only policy blocked" in result["error"]

        usage_response = client.get("/api/providers/usage")
        assert usage_response.status_code == 200, usage_response.text
        assert "unique backup response" not in usage_response.text
        assert "unique prompt" not in usage_response.text
        usage = usage_response.json()
        primary_usage = next(item for item in usage["providers"] if item["provider_id"] == primary)
        assert primary_usage["errors"] >= 1
        assert primary_usage["local_only"] is True
        backup_rows = [item for item in usage["providers"] if item["provider_id"] == backup]
        if backup_local_only:
            backup_usage = backup_rows[0]
            assert backup_usage["successful"] >= 1
            assert backup_usage["fallback_attempts"] >= 1
            assert backup_usage["fallback_successes"] >= 1
            assert backup_usage["total_tokens"] >= 5
        else:
            assert backup_rows == []
        assert usage["cost"] == "not_inferred"
    finally:
        if run_id:
            main.db.execute("DELETE FROM events WHERE run_id = ?", (run_id,))
        for provider_id in created:
            client.delete(f"/api/providers/{provider_id}")
        main.db.set_settings(original)


def test_telemetry_aggregation_and_clear_are_bounded(tmp_path) -> None:
    db = Database(tmp_path / "telemetry.db")
    telemetry = ProviderTelemetry(db)
    common = {
        "provider_id": "provider-one",
        "provider_name": "Provider One",
        "model": "model-one",
        "local_only": True,
        "run_id": "run-one",
        "session_id": "session-one",
    }
    telemetry.record(**common, fallback=False, status="success", latency_ms=10, usage={"input": 2, "output": 3, "total": 5})
    telemetry.record(**common, fallback=False, status="error", latency_ms=20, error_kind="timeout")
    telemetry.record(**common, fallback=True, status="success", latency_ms=30, usage={"input": 1, "output": 1, "total": 2})
    db.add_event("unrelated", "Keep this event", "not telemetry")

    summary = telemetry.summary()
    item = summary["providers"][0]
    assert item["calls"] == 3
    assert item["successful"] == 2
    assert item["errors"] == 1
    assert item["input_tokens"] == 3
    assert item["output_tokens"] == 4
    assert item["total_tokens"] == 7
    assert item["average_latency_ms"] == 20
    assert item["fallback_attempts"] == 1
    assert item["fallback_successes"] == 1
    assert item["error_kinds"] == ["timeout"]
    assert item["configured"] is False
    assert summary["cost"] == "not_inferred"
    assert "Provider One" in json.dumps(summary)
    telemetry.record(
        **common,
        fallback=False,
        status="error",
        latency_ms=float("nan"),
        usage={"input": float("nan"), "output": float("inf"), "total": float("-inf")},
        error_kind="unexpected",
    )
    bounded = telemetry.summary()["providers"][0]
    assert bounded["calls"] == 4
    assert bounded["errors"] == 2
    assert bounded["average_latency_ms"] == 15
    assert bounded["total_tokens"] == 7
    json.dumps(telemetry.summary(), allow_nan=False)
    assert telemetry.clear() == 4
    assert telemetry.summary()["providers"] == []
    assert db.query_one("SELECT id FROM events WHERE type = 'unrelated'") is not None
    assert db.query("SELECT id FROM events WHERE type = ?", (EVENT_TYPE,)) == []


def test_usage_clear_route_requires_confirmation_and_no_active_runs(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeTelemetry:
        calls = 0

        def clear(self) -> int:
            self.calls += 1
            return 7

    class ActiveTask:
        def done(self) -> bool:
            return False

    fake = FakeTelemetry()
    monkeypatch.setattr(main.runtime, "telemetry", fake)
    wrong = client.post("/api/providers/usage/clear", json={"confirmation": "wrong"})
    assert wrong.status_code == 400
    assert fake.calls == 0

    monkeypatch.setattr(main.runtime, "active_tasks", {"run": ActiveTask()})
    active = client.post("/api/providers/usage/clear", json={"confirmation": "CLEAR USAGE"})
    assert active.status_code == 409
    assert fake.calls == 0

    monkeypatch.setattr(main.runtime, "active_tasks", {})
    cleared = client.post("/api/providers/usage/clear", json={"confirmation": "CLEAR USAGE"})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json() == {"removed": 7, "scope": "provider_telemetry"}
    assert fake.calls == 1


@pytest.mark.asyncio
async def test_provider_diagnostic_includes_latency_and_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeAdapter:
        async def complete(self, messages, tools, *, timeout=90):
            return ModelResponse(content="OK", usage={"input": 1, "output": 1, "total": 2})

    monkeypatch.setattr(main, "adapter_for", lambda config: FakeAdapter())
    result = await main.test_provider_config(ProviderConfig(
        id="diagnostic",
        name="Diagnostic",
        kind="openai_compatible",
        base_url="https://provider.invalid/v1",
        model="test-model",
        local_only=True,
    ))
    assert result["ok"] is True
    assert result["latency_ms"] >= 0
    assert result["local_only"] is True
    assert result["tested_at"]
    assert result["usage"]["total"] == 2


def test_malformed_routing_fails_closed_and_requires_confirmed_reset(client: TestClient) -> None:
    original = {
        key: copy.deepcopy(main.db.get_settings().get(key))
        for key in (POLICIES_SETTING, ORDER_SETTING, "provider_failover")
    }
    provider_id = create_provider(client, "Malformed routing provider", local_only=False)
    try:
        main.db.set_settings({
            POLICIES_SETTING: "not-an-object",
            ORDER_SETTING: "not-a-list",
            "provider_failover": True,
        })
        listed = client.get("/api/providers").json()["providers"]
        assert next(item for item in listed if item["id"] == provider_id)["local_only"] is True
        assert client.put("/api/providers/routing", json={"order": []}).status_code == 400
        assert client.post("/api/providers", json=provider_payload("Must not be created")).status_code == 400
        assert client.put(
            f"/api/providers/{provider_id}", json=provider_payload("Must not be updated")
        ).status_code == 400
        assert client.delete(f"/api/providers/{provider_id}").status_code == 400
        assert main.db.query_one("SELECT id FROM providers WHERE id = ?", (provider_id,)) is not None
        assert client.post(
            "/api/providers/routing/reset", json={"confirmation": "wrong"}
        ).status_code == 400

        reset = client.post(
            "/api/providers/routing/reset", json={"confirmation": "RESET ROUTING"}
        )
        assert reset.status_code == 200, reset.text
        assert reset.json()["local_only"][provider_id] is True
        assert reset.json()["failover_enabled"] is False
        settings = main.db.get_settings()
        assert settings[ORDER_SETTING] == []
        assert settings[POLICIES_SETTING][provider_id] == {"local_only": True}
    finally:
        main.db.set_settings(original)
        client.delete(f"/api/providers/{provider_id}")
        main.db.set_settings(original)


def test_unsaved_diagnostics_cannot_loosen_saved_local_only(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = {
        key: copy.deepcopy(main.db.get_settings().get(key))
        for key in (POLICIES_SETTING, ORDER_SETTING)
    }
    provider_id = create_provider(client, "Saved local diagnostic", local_only=True)
    try:
        omitted = provider_payload("Saved local diagnostic", local_only=True)
        omitted.pop("local_only")
        preserved = client.put(f"/api/providers/{provider_id}", json=omitted)
        assert preserved.status_code == 200, preserved.text
        assert preserved.json()["provider"]["local_only"] is True
        captured: list[ProviderConfig] = []

        class FakeAdapter:
            async def complete(self, messages, tools, *, timeout=25):
                return ModelResponse(content="OK", usage={"total": 1})

        def fake_adapter(config: ProviderConfig) -> FakeAdapter:
            captured.append(config)
            return FakeAdapter()

        monkeypatch.setattr(main, "adapter_for", fake_adapter)
        payload = {
            **provider_payload("Saved local diagnostic", local_only=False),
            "provider_id": provider_id,
        }
        tested = client.post("/api/providers/test", json=payload)
        assert tested.status_code == 200, tested.text
        assert tested.json()["local_only"] is True
        assert captured[-1].local_only is True

        async def public_target(url: str, *, allow_private: bool = False) -> OutboundTarget:
            return OutboundTarget("provider.invalid", 443, ("93.184.216.34",))

        monkeypatch.setattr(main, "validate_outbound_url", public_target)
        discovered = client.post("/api/providers/models", json=payload)
        assert discovered.status_code == 403
        assert "Local-only" in discovered.json()["detail"]
    finally:
        client.delete(f"/api/providers/{provider_id}")
        main.db.set_settings(original)


def test_provider_delete_cleans_only_its_policy_and_telemetry(client: TestClient) -> None:
    original = {
        key: copy.deepcopy(main.db.get_settings().get(key))
        for key in (POLICIES_SETTING, ORDER_SETTING)
    }
    first = create_provider(client, "Telemetry delete first", local_only=True)
    second = create_provider(client, "Telemetry delete second", local_only=True)
    run_ids = [f"delete-telemetry-{first}", f"delete-telemetry-{second}"]
    try:
        client.put("/api/providers/routing", json={"order": [first, second]})
        for provider_id, name, run_id in (
            (first, "Telemetry delete first", run_ids[0]),
            (second, "Telemetry delete second", run_ids[1]),
        ):
            main.runtime.telemetry.record(
                provider_id=provider_id,
                provider_name=name,
                model="private-model-name",
                local_only=True,
                fallback=False,
                status="success",
                latency_ms=5,
                run_id=run_id,
            )
        changed = client.put("/api/providers/routing", json={"local_only": {first: False}})
        assert changed.status_code == 200
        summary = client.get("/api/providers/usage").json()
        first_usage = next(item for item in summary["providers"] if item["provider_id"] == first)
        assert first_usage["local_only"] is False
        assert first_usage["last_call_local_only"] is True

        deleted = client.delete(f"/api/providers/{first}")
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["provider_telemetry_removed"] == 1
        assert main.db.query_one("SELECT id FROM events WHERE run_id = ?", (run_ids[0],)) is None
        assert main.db.query_one("SELECT id FROM events WHERE run_id = ?", (run_ids[1],)) is not None
        settings = main.db.get_settings()
        assert first not in settings[POLICIES_SETTING]
        assert first not in settings[ORDER_SETTING]
        assert second in settings[POLICIES_SETTING]
    finally:
        client.delete(f"/api/providers/{first}")
        client.delete(f"/api/providers/{second}")
        for run_id in run_ids:
            main.db.execute("DELETE FROM events WHERE run_id = ?", (run_id,))
        main.db.set_settings(original)


def test_telemetry_storage_is_bounded(tmp_path) -> None:
    db = Database(tmp_path / "bounded-telemetry.db")
    telemetry = ProviderTelemetry(db)
    with db.transaction() as conn:
        conn.executemany(
            "INSERT INTO events(type, title, detail, created_at) VALUES (?, ?, ?, ?)",
            (
                (
                    EVENT_TYPE,
                    "Seed",
                    json.dumps({"version": 1, "provider_id": f"old-{index}", "status": "success"}),
                    "2026-01-01T00:00:00+00:00",
                )
                for index in range(EVENT_LIMIT)
            ),
        )
    telemetry.record(
        provider_id="newest",
        provider_name="Newest",
        model="model",
        local_only=True,
        fallback=False,
        status="success",
        latency_ms=1,
    )
    rows = db.query("SELECT id, detail FROM events WHERE type = ? ORDER BY id", (EVENT_TYPE,))
    assert len(rows) == EVENT_LIMIT
    assert json.loads(rows[0]["detail"])["provider_id"] == "old-1"
    assert json.loads(rows[-1]["detail"])["provider_id"] == "newest"


def test_provider_transaction_rollback_preserves_row_and_policy(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = {
        key: copy.deepcopy(main.db.get_settings().get(key))
        for key in (POLICIES_SETTING, ORDER_SETTING)
    }
    provider_id = create_provider(client, "Rollback provider", local_only=True)
    try:
        before = dict(main.db.query_one("SELECT * FROM providers WHERE id = ?", (provider_id,)))
        with monkeypatch.context() as patched:
            def fail_write(conn, values) -> None:
                raise RuntimeError("simulated settings write failure")

            patched.setattr(main, "set_settings_in_transaction", fail_write)
            with pytest.raises(RuntimeError, match="simulated"):
                client.put(f"/api/providers/{provider_id}", json=provider_payload(
                    "Rolled back name", local_only=False
                ))
        after = dict(main.db.query_one("SELECT * FROM providers WHERE id = ?", (provider_id,)))
        assert after == before
        assert main.db.get_settings()[POLICIES_SETTING][provider_id] == {"local_only": True}
    finally:
        client.delete(f"/api/providers/{provider_id}")
        main.db.set_settings(original)
