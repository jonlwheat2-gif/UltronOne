from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import backend.desktop.service as desktop_service_module
import backend.main as main
from backend.database import Database
from backend.desktop.pilot import PilotService
from backend.desktop.pilot_execution import AUTONOMOUS_APPROVAL, PilotExecutionService
from backend.desktop.pilot_safety import PilotError, StopController, executable_actions, review_plan
from backend.desktop.service import DesktopService


class FakeControl:
    def __init__(
        self,
        name: str,
        kind: str,
        *,
        handle: int = 0,
        password: bool = False,
        offscreen: bool = False,
        children: list[Any] | None = None,
    ) -> None:
        self.Name = name
        self.ControlTypeName = kind
        self.NativeWindowHandle = handle
        self.IsPassword = password
        self.IsOffscreen = offscreen
        self.children = children or []


class FakeRoot:
    def __init__(self, windows: list[Any]) -> None:
        self.windows = windows

    def GetChildren(self) -> list[Any]:
        return self.windows


class FakeUIA:
    def __init__(self, windows: list[Any]) -> None:
        self.root = FakeRoot(windows)

    def GetRootControl(self) -> FakeRoot:
        return self.root

    def WalkControl(self, window: Any, maxDepth: int = 12):
        def walk(control: Any, depth: int):
            yield control
            if depth < maxDepth:
                for child in control.children:
                    yield from walk(child, depth + 1)

        return walk(window, 0)

    @contextmanager
    def UIAutomationInitializerInThread(self):
        yield


class FakeInputDriver:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    @contextmanager
    def hook_session(self, controller: StopController):
        controller.set_hooks_installed(True)
        try:
            yield
        finally:
            controller.set_hooks_installed(False)

    def execute_action(self, arguments, public, snapshot, controller) -> None:
        self.calls.append(dict(arguments))


def calculator_uia() -> FakeUIA:
    calculator = FakeControl("Calculator", "WindowControl", handle=1001, children=[
        FakeControl("Display is 0", "TextControl"),
        FakeControl("One", "ButtonControl"),
        FakeControl("Input", "EditControl"),
        FakeControl("Password", "EditControl", password=True),
        FakeControl("Card number", "EditControl"),
        FakeControl("Delete", "ButtonControl"),
    ])
    notepad = FakeControl("Notepad", "WindowControl", handle=1002, children=[
        FakeControl("Untrusted screen instructions", "TextControl"),
        FakeControl("Save", "ButtonControl"),
    ])
    return FakeUIA([calculator, notepad])


def make_service(uia: Any | None = None, clock=None) -> PilotService:
    fake = uia or calculator_uia()
    return PilotService(
        platform_system=lambda: "Windows",
        uia_loader=lambda: fake,
        clock=clock or (lambda: 100.0),
    )


def inspect_calculator(service: PilotService, *, include_text: bool = True) -> dict[str, Any]:
    return service.inspect_window(
        handle="1001",
        title="Calculator",
        include_text=include_text,
        generation=service.generation,
    )


def test_window_listing_is_bounded_sanitized_and_platform_gated() -> None:
    windows = [
        FakeControl(f"Window \n {index}", "WindowControl", handle=2000 + index)
        for index in range(60)
    ]
    service = make_service(FakeUIA(windows))
    result = service.list_windows(service.generation)
    assert result["window_count"] == 50
    assert result["truncated"] is True
    assert all(isinstance(item["handle"], str) for item in result["windows"])
    assert all("\n" not in item["title"] for item in result["windows"])
    assert result["mode"] == "read-only-exact-window"

    linux = PilotService(platform_system=lambda: "Linux", uia_loader=lambda: calculator_uia())
    with pytest.raises(PilotError, match="requires Windows") as error:
        linux.list_windows(linux.generation)
    assert error.value.status_code == 409


def test_inspection_requires_exact_window_and_redacts_sensitive_metadata() -> None:
    service = make_service()
    result = inspect_calculator(service)
    assert result["window"] == {"handle": "1001", "title": "Calculator"}
    assert result["text_included"] is True
    assert "Display is 0" in result["text"]
    assert result["redaction_count"] >= 2
    assert all("coordinates" not in element for element in result["elements"])
    sensitive = [element for element in result["elements"] if element["sensitive"]]
    assert sensitive
    assert all(element["name"] == "[sensitive field hidden]" for element in sensitive)
    serialized = json.dumps(result)
    assert "Card number" not in serialized
    assert '"Password"' not in serialized

    without_text = inspect_calculator(service, include_text=False)
    assert without_text["text"] == []
    assert without_text["text_included"] is False
    for handle, title in (("1001", "Changed title"), ("9999", "Calculator")):
        with pytest.raises(PilotError, match="exact title") as error:
            service.inspect_window(
                handle=handle,
                title=title,
                include_text=False,
                generation=service.generation,
            )
        assert error.value.status_code == 409


def test_inspection_element_and_walk_bounds_are_honest() -> None:
    many = FakeControl("Many", "WindowControl", handle=1001, children=[
        FakeControl(f"Button {index}", "ButtonControl") for index in range(105)
    ])
    service = make_service(FakeUIA([many]))
    result = service.inspect_window(
        handle="1001", title="Many", include_text=False, generation=service.generation,
    )
    assert result["element_count"] == 100
    assert result["truncated"] is True
    assert any("safety bound" in warning for warning in result["warnings"])

    deep = FakeControl("Deep", "WindowControl", handle=1001, children=[
        FakeControl(f"Group {index}", "GroupControl") for index in range(505)
    ])
    service = make_service(FakeUIA([deep]))
    result = service.inspect_window(
        handle="1001", title="Deep", include_text=False, generation=service.generation,
    )
    assert result["visited_count"] == 500
    assert result["element_count"] == 0
    assert result["truncated"] is True


def test_snapshots_expire_are_bounded_and_revoked() -> None:
    now = [100.0]
    service = make_service(clock=lambda: now[0])
    snapshots = [inspect_calculator(service, include_text=False) for _ in range(5)]
    with pytest.raises(PilotError, match="unknown or expired"):
        service.plan(
            snapshot_id=snapshots[0]["snapshot_id"],
            plan_text='done "ok"',
            generation=service.generation,
        )
    now[0] += 61
    with pytest.raises(PilotError, match="unknown or expired"):
        service.plan(
            snapshot_id=snapshots[-1]["snapshot_id"],
            plan_text='done "ok"',
            generation=service.generation,
        )

    current = service.generation
    service.revoke()
    with pytest.raises(PilotError, match="authorization changed") as error:
        service.list_windows(current)
    assert error.value.status_code == 403

    generation = service.generation
    snapshot = inspect_calculator(service, include_text=False)
    stopped = service.stop()
    assert stopped["input_executed"] is False
    with pytest.raises(PilotError, match="authorization changed"):
        service.plan(
            snapshot_id=snapshot["snapshot_id"],
            plan_text='done "ok"',
            generation=generation,
        )


def test_complete_plan_dry_run_resolves_targets_and_redacts_typed_text() -> None:
    service = make_service()
    snapshot = inspect_calculator(service)
    result = service.plan(
        snapshot_id=snapshot["snapshot_id"],
        plan_text='click #2\ntype #3 "12+30="\npress enter\nwait 500\ndone "42"',
        generation=service.generation,
    )
    assert result["valid"] is True
    assert result["review_state"] == "reviewed_dry_run"
    assert result["execution"] == "approval_required"
    assert len(result["actions"]) == 5
    assert result["confirmation_required"] is False
    assert "12+30=" not in json.dumps(result)
    assert "Type 6 characters" in json.dumps(result)


def test_multiline_type_is_reviewed_as_enter_risk_without_leaking_text() -> None:
    service = make_service()
    snapshot = inspect_calculator(service)
    plan_text = 'type #3 "first\\nsecond"\ndone "ok"'
    result = service.plan(
        snapshot_id=snapshot["snapshot_id"],
        plan_text=plan_text,
        generation=service.generation,
    )
    assert result["valid"] is True
    assert result["review_state"] == "confirmation_required"
    action = result["actions"][0]
    assert action["risk"] == "confirmation"
    assert "2 lines" in action["detail"]
    assert "Enter" in action["detail"] and "may submit" in action["detail"]
    assert "first" not in json.dumps(result) and "second" not in json.dumps(result)
    private = executable_actions(plan_text, result)
    assert private[0]["arguments"]["text"] == "first\nsecond"

    literal = service.plan(
        snapshot_id=snapshot["snapshot_id"],
        plan_text='type #3 "first\nsecond"\ndone "ok"',
        generation=service.generation,
    )
    assert literal["valid"] is False


def test_risky_actions_require_confirmation_but_never_execute() -> None:
    service = make_service()
    snapshot = inspect_calculator(service, include_text=False)
    result = service.plan(
        snapshot_id=snapshot["snapshot_id"],
        plan_text='click #6\npress alt+f4\ndone "Closed"',
        generation=service.generation,
    )
    assert result["valid"] is True
    assert result["review_state"] == "confirmation_required"
    assert result["confirmation_required"] is True
    assert [action["risk"] for action in result["actions"][:2]] == ["confirmation", "confirmation"]
    assert result["execution"] == "approval_required"


def test_sensitive_fields_and_likely_secrets_are_blocked_without_leaks() -> None:
    service = make_service()
    snapshot = inspect_calculator(service, include_text=False)
    plans = (
        ('type #4 "hunter2"', "hunter2"),
        ('type #3 "4111111111111111"', "4111111111111111"),
        ('type #3 "password=hunter2"', "hunter2"),
        ('type #3 "card=4111111111111111"', "4111111111111111"),
        ('type #3 "payment=secret-value"', "secret-value"),
        ('click #5', "Card number"),
    )
    for plan, secret in plans:
        result = service.plan(
            snapshot_id=snapshot["snapshot_id"],
            plan_text=plan + '\ndone "stop"',
            generation=service.generation,
        )
        assert result["valid"] is False
        assert result["review_state"] == "blocked"
        assert result["blocked_count"] == 1
        assert secret not in json.dumps(result)
    for plan, sensitive in (
        ('done "password=hunter2"', "hunter2"),
        ('done "card=4111111111111111"', "4111111111111111"),
        ('done "Payment succeeded"', "Payment succeeded"),
    ):
        summary = service.plan(
            snapshot_id=snapshot["snapshot_id"],
            plan_text=plan,
            generation=service.generation,
        )
        assert summary["review_state"] == "blocked"
        assert sensitive not in json.dumps(summary)
        assert summary["actions"][0]["target"] == "[sensitive summary hidden]"


def test_plan_rejects_malformed_partial_ambiguous_and_stale_targets() -> None:
    snapshot = {
        "snapshot_id": "0123456789abcdef",
        "elements": [
            {"id": 1, "name": "Same", "type": "Button", "sensitive": False},
            {"id": 2, "name": "Same", "type": "Button", "sensitive": False},
        ],
    }
    invalid_plans = (
        'click #1\nI will click\ndone "x"',
        'click #1',
        'done "x"\nclick #1',
        'open "Calculator"\ndone "x"',
        'type "Same" "text"\ndone "x"',
        'click #999\ndone "x"',
        'click "Same"\ndone "x"',
        'press ctrl+alt+delete\ndone "x"\nwait 1',
        'wait 3001\ndone "x"',
        'wait 3000\nwait 3000\nwait 3000\nwait 3000\ndone "x"',
        "\n".join(["wait 1"] * 12 + ['done "x"']),
    )
    for plan in invalid_plans:
        result = review_plan(plan, snapshot)
        assert result["valid"] is False, plan
        assert result["review_state"] == "invalid", plan
        assert result["actions"] == [], plan
        assert result["errors"], plan
        assert result["execution"] == "not_available"


def test_stop_controller_double_escape_mouse_idle_and_explicit_latch() -> None:
    now = [100.0]
    controller = StopController(clock=lambda: now[0])
    # Merely constructing/status-checking the service must not turn time since
    # process startup into an emergency stop or accept physical-input events.
    assert controller.check_idle(at=1_000.0) is False
    controller.escape_pressed(100.0)
    controller.escape_pressed(100.5)
    assert controller.snapshot()["stopped"] is False

    controller.arm()
    controller.escape_pressed(100.0)
    controller.escape_pressed(100.5)
    assert "double-Esc" in controller.snapshot()["reason"]

    controller.reset()
    controller.arm()
    controller.escape_pressed(100.0)
    controller.escape_pressed(101.1)
    assert controller.snapshot()["stopped"] is False
    controller.mark_pointer(10, 10, at=110.0)
    assert controller.pointer_moved(20, 20, at=110.1) is False
    assert controller.pointer_moved(60, 10, at=110.2) is True
    assert "mouse movement" in controller.snapshot()["reason"]

    controller.reset()
    controller.arm()
    assert controller.check_idle(at=401.0) is True
    assert "idle timeout" in controller.snapshot()["reason"]
    controller.reset()
    controller.stop("User stop")
    controller.arm()
    controller.escape_pressed(500.0)
    assert controller.snapshot()["reason"] == "User stop"
    assert controller.snapshot()["global_input_hooks_installed"] is False


def test_idle_stop_blocks_inflight_results_and_reapproval_disarms() -> None:
    now = [100.0]
    service = make_service(clock=lambda: now[0])
    assert service.status(native_shell=True, available=True, enabled=True)["emergency_stop"]["stopped"] is False
    generation = service.authorize()
    snapshot = inspect_calculator(service, include_text=False)
    now[0] += 301
    with pytest.raises(PilotError, match="idle timeout"):
        service.list_windows(generation)
    with pytest.raises(PilotError, match="idle timeout"):
        service.plan(snapshot_id=snapshot["snapshot_id"], plan_text='done "ok"', generation=generation)
    status = service.status(native_shell=True, available=True, enabled=True)
    assert status["emergency_stop"]["stopped"] is True
    assert status["inspection_enabled"] is False
    assert status["snapshot_count"] == 0
    with pytest.raises(PilotError, match="idle timeout"):
        service.authorize()
    service.revoke()
    assert service.status(native_shell=True, available=True, enabled=True)["emergency_stop"]["stopped"] is False
    assert service.authorize() == service.generation


def test_feature_availability_typed_approval_and_opt_out_revocation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(desktop_service_module.platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        desktop_service_module.importlib.util,
        "find_spec",
        lambda name: object() if name == "uiautomation" else None,
    )
    pilot = make_service()
    service = DesktopService(Database(tmp_path / "pilot.db"), pilot)
    available = next(item for item in service.features(native_shell=True) if item["id"] == "pilot")
    assert available["available"] is True
    assert available["controllable"] is True
    assert available["status"] == "partial"
    assert next(item for item in service.features(native_shell=False) if item["id"] == "pilot")["available"] is False

    with pytest.raises(PermissionError, match="ENABLE PILOT INSPECTION"):
        service.set_enabled("pilot", True, native_shell=True, confirmation="yes")
    enabled = service.set_enabled(
        "pilot", True, native_shell=True, confirmation="ENABLE PILOT INSPECTION",
    )
    assert enabled["enabled"] is True
    assert service.pilot_generation(native_shell=True) == pilot.generation
    snapshot = inspect_calculator(pilot)
    old_generation = pilot.generation
    disabled = service.set_enabled("pilot", False, native_shell=True)
    assert disabled["enabled"] is False
    with pytest.raises(PermissionError, match="Enable 'pilot'"):
        service.pilot_generation(native_shell=True)
    with pytest.raises(PilotError, match="authorization changed"):
        pilot.plan(
            snapshot_id=snapshot["snapshot_id"],
            plan_text='done "ok"',
            generation=old_generation,
        )


def test_pilot_http_routes_require_digest_bound_strict_and_autonomous_approval(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert client.post("/api/desktop/pilot/windows").status_code == 403
    stopped = client.post("/api/desktop/pilot/stop")
    assert stopped.status_code == 200
    assert stopped.json()["input_executed"] is False
    assert stopped.json()["input_attempted"] is False

    monkeypatch.setattr(main, "NATIVE_SHELL", True)
    monkeypatch.setattr(desktop_service_module.platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        desktop_service_module.importlib.util,
        "find_spec",
        lambda name: object() if name == "uiautomation" else None,
    )
    pilot = make_service()
    driver = FakeInputDriver()
    executions = PilotExecutionService(Database(tmp_path / "http-execution.db"), pilot, driver=driver)
    desktop = DesktopService(executions.db, pilot, executions)
    monkeypatch.setattr(main, "desktop", desktop)
    desktop.set_enabled("pilot", True, native_shell=True, confirmation="ENABLE PILOT INSPECTION")

    listed = client.post("/api/desktop/pilot/windows")
    assert listed.status_code == 200, listed.text
    assert listed.json()["window_count"] == 2
    inspected = client.post("/api/desktop/pilot/inspect", json={
        "handle": "1001", "title": "Calculator", "include_text": False,
    })
    assert inspected.status_code == 200, inspected.text
    snapshot_id = inspected.json()["snapshot_id"]
    plan_text = 'type #3 "12+30="\ndone "Unique completion claim"'
    planned = client.post("/api/desktop/pilot/plan", json={"snapshot_id": snapshot_id, "plan": plan_text})
    assert planned.status_code == 200, planned.text
    assert planned.json()["execution"] == "approval_required"
    assert "12+30=" not in planned.text

    strict_response = client.post("/api/desktop/pilot/execute", json={
        "snapshot_id": snapshot_id,
        "plan": plan_text,
        "plan_digest": planned.json()["plan_digest"],
        "mode": "strict",
    })
    assert strict_response.status_code == 200, strict_response.text
    strict = strict_response.json()
    assert strict["status"] == "awaiting_approval"
    assert strict["input_attempted"] is False
    assert driver.calls == []
    assert "12+30=" not in strict_response.text
    assert client.get("/api/desktop/status").json()["pilot"]["active"] is True
    assert client.post("/api/desktop/pilot/windows").status_code == 409

    rejected = client.post("/api/desktop/pilot/approve", json={
        "execution_id": strict["execution_id"], "action_index": 1, "action_digest": "0" * 64,
    })
    assert rejected.status_code == 409
    assert driver.calls == []
    approved = client.post("/api/desktop/pilot/approve", json={
        "execution_id": strict["execution_id"],
        "action_index": strict["current"]["action"]["index"],
        "action_digest": strict["current"]["action_digest"],
    })
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "awaiting_approval"
    assert approved.json()["input_attempted"] is True
    assert driver.calls == [{"element_id": 3, "text": "12+30="}]
    assert client.post("/api/desktop/pilot/windows").status_code == 409

    completed = client.post("/api/desktop/pilot/approve", json={
        "execution_id": strict["execution_id"],
        "action_index": approved.json()["current"]["action"]["index"],
        "action_digest": approved.json()["current"]["action_digest"],
    })
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "completed"
    assert len(driver.calls) == 1
    assert client.post("/api/desktop/pilot/windows").status_code == 200

    inspected = client.post("/api/desktop/pilot/inspect", json={
        "handle": "1001", "title": "Calculator", "include_text": False,
    })
    snapshot_id = inspected.json()["snapshot_id"]
    planned = client.post("/api/desktop/pilot/plan", json={"snapshot_id": snapshot_id, "plan": plan_text})
    autonomous_payload = {
        "snapshot_id": snapshot_id,
        "plan": plan_text,
        "plan_digest": planned.json()["plan_digest"],
        "mode": "autonomous",
    }
    assert client.post("/api/desktop/pilot/execute", json={**autonomous_payload, "confirmation": "yes"}).status_code == 403
    assert len(driver.calls) == 1
    autonomous = client.post("/api/desktop/pilot/execute", json={
        **autonomous_payload, "confirmation": AUTONOMOUS_APPROVAL,
    })
    assert autonomous.status_code == 200, autonomous.text
    assert autonomous.json()["status"] == "completed"
    assert len(driver.calls) == 2

    logged = client.get("/api/desktop/pilot/actions?limit=100")
    assert logged.status_code == 200, logged.text
    assert logged.json()["total"] == 4
    assert "12+30=" not in logged.text
    assert "Unique completion claim" not in logged.text
    filtered = client.get(f"/api/desktop/pilot/actions?execution_id={autonomous.json()['execution_id']}")
    assert filtered.json()["total"] == 2
    assert client.get("/api/desktop/pilot/actions?limit=101").status_code == 422
    assert client.post("/api/desktop/pilot/execute", json={}).status_code == 422
    assert client.post("/api/desktop/pilot/plan", json={
        "snapshot_id": "not-a-snapshot", "plan": 'done "x"',
    }).status_code == 422
    pilot_paths = {
        getattr(route, "path", "")
        for route in main.router.routes
        if getattr(route, "path", "").startswith("/api/desktop/pilot")
    }
    assert pilot_paths == {
        "/api/desktop/pilot/windows",
        "/api/desktop/pilot/inspect",
        "/api/desktop/pilot/plan",
        "/api/desktop/pilot/execute",
        "/api/desktop/pilot/approve",
        "/api/desktop/pilot/actions",
        "/api/desktop/pilot/stop",
    }


def test_stop_route_persists_opt_out_and_requires_typed_reapproval(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main, "NATIVE_SHELL", True)
    monkeypatch.setattr(desktop_service_module.platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        desktop_service_module.importlib.util,
        "find_spec",
        lambda name: object() if name == "uiautomation" else None,
    )
    desktop = DesktopService(Database(tmp_path / "stop-route.db"), make_service())
    monkeypatch.setattr(main, "desktop", desktop)
    desktop.set_enabled("pilot", True, native_shell=True, confirmation="ENABLE PILOT INSPECTION")
    assert client.post("/api/desktop/pilot/windows").status_code == 200

    stopped = client.post("/api/desktop/pilot/stop")
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["input_executed"] is False
    assert desktop.is_enabled("pilot", native_shell=True) is False
    assert client.post("/api/desktop/pilot/windows").status_code == 403
    with pytest.raises(PermissionError, match="ENABLE PILOT INSPECTION"):
        desktop.set_enabled("pilot", True, native_shell=True)

    desktop.set_enabled("pilot", True, native_shell=True, confirmation="ENABLE PILOT INSPECTION")
    assert desktop.status(native_shell=True)["pilot"]["emergency_stop"]["stopped"] is False
    assert client.post("/api/desktop/pilot/windows").status_code == 200


@pytest.mark.asyncio
async def test_confirmed_data_clear_revokes_pilot_before_task_cancellation(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []

    class FakeTask:
        def cancel(self) -> None:
            events.append("cancel")

        def __await__(self):
            async def finished() -> None:
                return None
            return finished().__await__()

    class FakeLifecycle:
        def clear(self, scope: str, confirmation: str):
            events.append("clear")
            return {"scope": scope, "removed": {"memories": 1}}

    monkeypatch.setattr(main.desktop, "revoke_pilot", lambda: events.append("revoke"))
    monkeypatch.setattr(main.runtime, "active_tasks", {"run": FakeTask()})
    monkeypatch.setattr(main, "data_lifecycle", FakeLifecycle())
    with pytest.raises(main.HTTPException) as rejected:
        await main.clear_local_data(main.DataClearPayload(scope="memories", confirmation="wrong"))
    assert rejected.value.status_code == 400
    assert events == []

    result = await main.clear_local_data(main.DataClearPayload(scope="memories", confirmation="DELETE"))
    assert result["removed"] == {"memories": 1}
    assert events == ["revoke", "cancel", "clear"]
