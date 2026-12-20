from __future__ import annotations

import copy
from contextlib import contextmanager
import json
from pathlib import Path
import threading
from typing import Any

import pytest

from backend.database import Database, utc_now
from backend.desktop.pilot import PilotService
from backend.desktop.pilot_execution import AUTONOMOUS_APPROVAL, PilotExecutionService
from backend.desktop.pilot_safety import PilotError
from backend.desktop.service import DesktopService


class FakeControl:
    def __init__(self, name: str, kind: str, *, handle: int = 0, password: bool = False, children=None) -> None:
        self.Name = name
        self.ControlTypeName = kind
        self.NativeWindowHandle = handle
        self.IsPassword = password
        self.IsOffscreen = False
        self.AutomationId = name.replace(" ", "")
        self.children = children or []


class FakeRoot:
    def __init__(self, windows) -> None:
        self.windows = windows

    def GetChildren(self):
        return self.windows


class FakeUIA:
    def __init__(self) -> None:
        self.window = FakeControl("Calculator", "WindowControl", handle=1001, children=[
            FakeControl("One", "ButtonControl"),
            FakeControl("Input", "EditControl"),
            FakeControl("Delete", "ButtonControl"),
            FakeControl("Password", "EditControl", password=True),
        ])
        self.root = FakeRoot([self.window])

    def GetRootControl(self):
        return self.root

    def WalkControl(self, window, maxDepth=12):
        def walk(control, depth=0):
            yield control
            if depth < maxDepth:
                for child in control.children:
                    yield from walk(child, depth + 1)
        return walk(window)

    @contextmanager
    def UIAutomationInitializerInThread(self):
        yield


class FakeDriver:
    def __init__(self, on_action=None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.hook_count = 0
        self.on_action = on_action

    @contextmanager
    def hook_session(self, controller):
        self.hook_count += 1
        yield

    def execute_action(self, arguments, public, snapshot, controller) -> None:
        self.calls.append(copy.deepcopy(arguments))
        if self.on_action:
            self.on_action(arguments, public, snapshot, controller)


def make_stack(tmp_path: Path, *, driver: FakeDriver | None = None, idle_seconds: float = 300.0):
    uia = FakeUIA()
    pilot = PilotService(platform_system=lambda: "Windows", uia_loader=lambda: uia)
    db = Database(tmp_path / "pilot-execution.db")
    driver = driver or FakeDriver()
    executions = PilotExecutionService(db, pilot, driver=driver, idle_seconds=idle_seconds)
    desktop = DesktopService(db, pilot, executions)
    generation = pilot.generation
    snapshot = pilot.inspect_window(handle="1001", title="Calculator", include_text=False, generation=generation)
    return desktop, pilot, executions, driver, snapshot


PLAN = 'click #1\ntype #2 "12+30="\npress enter\nwait 1\ndone "42"'


def reviewed_plan(pilot: PilotService, snapshot: dict[str, Any], plan: str = PLAN):
    generation = pilot.generation
    return pilot.plan(snapshot_id=snapshot["snapshot_id"], plan_text=plan, generation=generation)


def create(executions: PilotExecutionService, pilot: PilotService, snapshot, reviewed, *, mode="strict", confirmation=None, plan=PLAN):
    return executions.create(
        snapshot_id=snapshot["snapshot_id"],
        plan_text=plan,
        plan_digest=reviewed["plan_digest"],
        mode=mode,
        confirmation=confirmation,
        generation=pilot.generation,
    )


def approve_current(executions: PilotExecutionService, pilot: PilotService, status):
    current = status["current"]
    return executions.approve(
        execution_id=status["execution_id"],
        action_index=current["action"]["index"],
        action_digest=current["action_digest"],
        generation=pilot.generation,
    )


def test_strict_requires_digest_bound_approval_for_every_action(tmp_path: Path) -> None:
    desktop, pilot, executions, driver, snapshot = make_stack(tmp_path)
    reviewed = reviewed_plan(pilot, snapshot)
    status = create(executions, pilot, snapshot, reviewed)
    assert status["status"] == "awaiting_approval"
    assert status["input_executed"] is False
    assert driver.calls == []
    assert executions.actions()["total"] == 5

    with pytest.raises(PilotError, match="displayed action changed"):
        executions.approve(
            execution_id=status["execution_id"],
            action_index=1,
            action_digest="0" * 64,
            generation=pilot.generation,
        )
    assert driver.calls == []

    seen = []
    while status["status"] == "awaiting_approval":
        seen.append(status["current"]["action"]["index"])
        status = approve_current(executions, pilot, status)
    assert seen == [1, 2, 3, 4, 5]
    assert status["status"] == "completed"
    assert status["completed_actions"] == 5
    assert status["input_executed"] is True
    assert [call.get("element_id", call.get("keys")) for call in driver.calls] == [1, 2, "enter"]
    assert driver.hook_count == 5
    assert desktop.pilot_executions.status() is None

    reopened = DesktopService(Database(tmp_path / "pilot-execution.db"), pilot, executions)
    logged = reopened.pilot_executions.actions(limit=100)
    assert logged["total"] == 5
    assert all(item["status"] == "executed" for item in logged["items"])
    serialized = json.dumps([status, logged])
    assert "12+30=" not in serialized
    assert all(item["target"] != "42" for item in logged["items"])


def test_autonomous_requires_typed_risk_acceptance_and_runs_only_reviewed_plan(tmp_path: Path) -> None:
    desktop, pilot, executions, driver, snapshot = make_stack(tmp_path)
    risky_plan = 'click #3\npress alt+f4\ndone "Closed"'
    reviewed = reviewed_plan(pilot, snapshot, risky_plan)
    assert reviewed["review_state"] == "confirmation_required"
    with pytest.raises(PilotError, match=AUTONOMOUS_APPROVAL):
        create(executions, pilot, snapshot, reviewed, mode="autonomous", confirmation="yes", plan=risky_plan)
    assert driver.calls == []
    assert executions.actions()["total"] == 0

    status = create(
        executions, pilot, snapshot, reviewed,
        mode="autonomous", confirmation=AUTONOMOUS_APPROVAL, plan=risky_plan,
    )
    assert status["status"] == "completed"
    assert status["input_executed"] is True
    assert [call.get("element_id", call.get("keys")) for call in driver.calls] == [3, "alt+f4"]
    assert driver.hook_count == 1
    logged = executions.actions(limit=100)
    assert [item["status"] for item in logged["items"]] == ["executed", "executed", "executed"]
    assert all(item["mode"] == "autonomous" for item in logged["items"])
    assert "Closed" not in json.dumps(logged)


def test_blocked_tampered_and_stale_plans_never_reach_driver(tmp_path: Path) -> None:
    desktop, pilot, executions, driver, snapshot = make_stack(tmp_path)
    blocked = 'type #2 "4111111111111111"\ndone "done"'
    reviewed = reviewed_plan(pilot, snapshot, blocked)
    assert reviewed["review_state"] == "blocked"
    with pytest.raises(PilotError, match="no input was performed"):
        create(executions, pilot, snapshot, reviewed, mode="autonomous", confirmation=AUTONOMOUS_APPROVAL, plan=blocked)

    reviewed = reviewed_plan(pilot, snapshot)
    with pytest.raises(PilotError, match="changed after review"):
        create(executions, pilot, snapshot, reviewed, plan=PLAN.replace("12+30=", "99+1="))
    with pytest.raises(PilotError, match="changed after review"):
        executions.create(
            snapshot_id=snapshot["snapshot_id"], plan_text=PLAN, plan_digest="0" * 64,
            mode="strict", confirmation=None, generation=pilot.generation,
        )
    assert driver.calls == []
    assert executions.actions()["total"] == 0

    strict = create(executions, pilot, snapshot, reviewed)
    pilot.revoke()
    executions.revoke()
    with pytest.raises(PilotError, match="authorization changed"):
        executions.approve(
            execution_id=strict["execution_id"],
            action_index=1,
            action_digest=strict["current"]["action_digest"],
            generation=strict["generation"],
        )
    assert driver.calls == []


def test_stop_during_input_cancels_remaining_actions_and_persists_opt_out(tmp_path: Path) -> None:
    holder = {}

    def stop_on_click(arguments, public, snapshot, controller) -> None:
        holder["desktop"].stop_pilot()

    driver = FakeDriver(on_action=stop_on_click)
    desktop, pilot, executions, driver, snapshot = make_stack(tmp_path, driver=driver)
    holder["desktop"] = desktop
    reviewed = reviewed_plan(pilot, snapshot)
    status = create(
        executions, pilot, snapshot, reviewed,
        mode="autonomous", confirmation=AUTONOMOUS_APPROVAL,
    )
    assert status["status"] == "cancelled"
    assert len(driver.calls) == 1
    assert desktop.db.query_one("SELECT enabled FROM desktop_features WHERE feature_id = 'pilot'")["enabled"] == 0
    logged = executions.actions(limit=100)
    assert logged["items"][-1]["status"] == "completed_after_stop"
    assert all(item["status"] == "cancelled" for item in logged["items"][:4])
    assert executions.status() is None


def test_idle_watchdog_cancels_strict_waiting_session(tmp_path: Path) -> None:
    desktop, pilot, executions, driver, snapshot = make_stack(tmp_path, idle_seconds=0.02)
    expired = threading.Event()

    def expire() -> None:
        pilot.stop()
        executions.revoke()
        expired.set()

    executions.idle_handler = expire
    reviewed = reviewed_plan(pilot, snapshot)
    status = create(executions, pilot, snapshot, reviewed)
    assert status["status"] == "awaiting_approval"
    assert expired.wait(1.0) is True
    assert executions.status() is None
    assert driver.calls == []
    assert all(item["status"] == "cancelled" for item in executions.actions(limit=100)["items"])


def test_reenable_is_blocked_until_old_input_and_hooks_finish_retiring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started = threading.Event()
    release = threading.Event()
    observed_stops = []

    def block_input(arguments, public, snapshot, controller) -> None:
        started.set()
        assert release.wait(2.0)
        observed_stops.append(controller.snapshot()["stopped"])

    driver = FakeDriver(on_action=block_input)
    desktop, pilot, executions, driver, snapshot = make_stack(tmp_path, driver=driver)
    reviewed = reviewed_plan(pilot, snapshot)
    outcome = {}

    def run() -> None:
        try:
            outcome["status"] = create(
                executions, pilot, snapshot, reviewed,
                mode="autonomous", confirmation=AUTONOMOUS_APPROVAL,
            )
        except Exception as exc:
            outcome["error"] = exc

    worker = threading.Thread(target=run)
    worker.start()
    assert started.wait(1.0)
    stopped = desktop.stop_pilot()
    assert stopped["input_attempted"] is True
    assert stopped["input_executed"] is False
    assert executions.retiring is True
    retiring_status = desktop.status()["pilot"]
    assert retiring_status["active"] is False
    assert retiring_status["execution_retiring"] is True
    assert retiring_status["execution"]["status"] == "cancelled"
    assert retiring_status["execution"]["input_attempted"] is True
    assert desktop.stop_pilot()["input_attempted"] is True

    from backend.desktop import service as service_module

    monkeypatch.setattr(service_module.platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        service_module.importlib.util,
        "find_spec",
        lambda name: object() if name == "uiautomation" else None,
    )
    with pytest.raises(PilotError, match="active or retiring"):
        desktop.set_enabled("pilot", True, native_shell=True, confirmation="ENABLE PILOT INSPECTION")
    assert pilot.stop_controller.snapshot()["stopped"] is True

    release.set()
    worker.join(2.0)
    assert not worker.is_alive()
    assert "error" not in outcome
    assert outcome["status"]["status"] == "cancelled"
    assert observed_stops == [True]
    assert executions.wait_for_retirement(0) is True
    assert executions.retiring is False

    enabled = desktop.set_enabled("pilot", True, native_shell=True, confirmation="ENABLE PILOT INSPECTION")
    assert enabled["enabled"] is True


def test_hook_fault_cannot_be_cleared_by_typed_reenable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.desktop import service as service_module

    monkeypatch.setattr(service_module.platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        service_module.importlib.util,
        "find_spec",
        lambda name: object() if name == "uiautomation" else None,
    )
    desktop, pilot, _, driver, _ = make_stack(tmp_path)
    desktop.set_enabled("pilot", True, native_shell=True, confirmation="ENABLE PILOT INSPECTION")
    pilot.stop_controller.fail_hooks("Test hook unload failed; restart required.")
    desktop.stop_pilot()
    pilot.revoke()
    assert pilot.stop_controller.snapshot()["global_input_hooks_failed"] is True
    with pytest.raises(PilotError, match="Restart the Windows runtime"):
        desktop.set_enabled("pilot", True, native_shell=True, confirmation="ENABLE PILOT INSPECTION")
    assert desktop.is_enabled("pilot", native_shell=True) is False
    assert driver.calls == []


def test_watchdog_expires_during_approved_wait(tmp_path: Path) -> None:
    desktop, pilot, executions, driver, snapshot = make_stack(tmp_path, idle_seconds=0.05)
    plan = 'wait 500\ndone "finished"'
    reviewed = reviewed_plan(pilot, snapshot, plan)
    with pytest.raises(PilotError, match="remaining actions were cancelled"):
        create(
            executions, pilot, snapshot, reviewed, plan=plan,
            mode="autonomous", confirmation=AUTONOMOUS_APPROVAL,
        )
    assert driver.calls == []
    assert desktop.is_enabled("pilot", native_shell=False) is False
    assert executions.wait_for_retirement(1.0) is True
    assert all(item["status"] == "cancelled" for item in executions.actions(limit=100)["items"])


def test_completion_is_not_visible_until_hook_session_has_exited(tmp_path: Path) -> None:
    desktop, pilot, executions, driver, snapshot = make_stack(tmp_path)
    during_cleanup = []
    during_cleanup_desktop = []
    original_hook_session = driver.hook_session

    @contextmanager
    def tracking_hook_session(controller):
        try:
            with original_hook_session(controller):
                yield
        finally:
            during_cleanup.append(executions.status())
            during_cleanup_desktop.append(desktop.status()["pilot"])

    driver.hook_session = tracking_hook_session  # type: ignore[method-assign]
    reviewed = reviewed_plan(pilot, snapshot)
    status = create(
        executions, pilot, snapshot, reviewed,
        mode="autonomous", confirmation=AUTONOMOUS_APPROVAL,
    )
    assert status["status"] == "completed"
    assert len(during_cleanup) == 1
    assert during_cleanup[0]["status"] == "completed"
    assert during_cleanup_desktop[0]["active"] is False
    assert during_cleanup_desktop[0]["execution_retiring"] is True
    assert during_cleanup_desktop[0]["execution"]["status"] == "completed"
    assert executions.status() is None
    assert executions.has_active is False
    assert desktop.status()["pilot"]["execution_retiring"] is False


def test_action_log_offsets_are_bounded_and_explicitly_redacted(tmp_path: Path) -> None:
    desktop, pilot, executions, driver, snapshot = make_stack(tmp_path)
    reviewed = reviewed_plan(pilot, snapshot)
    status = create(executions, pilot, snapshot, reviewed)
    first = executions.actions(limit=2, offset=0)
    second = executions.actions(limit=2, offset=2)
    last = executions.actions(limit=2, offset=4)
    assert [item["action_index"] for item in first["items"]] == [5, 4]
    assert [item["action_index"] for item in second["items"]] == [3, 2]
    assert [item["action_index"] for item in last["items"]] == [1]
    assert first["next_offset"] == 2
    assert second["next_offset"] == 4
    assert last["next_offset"] is None
    assert first["total"] == 5
    assert "12+30=" not in json.dumps([first, second, last])
    assert all("arguments" not in item and "text" not in item and "rect" not in item for item in first["items"])
    for kwargs in ({"offset": -1}, {"offset": 5001}, {"execution_id": "not-valid"}):
        with pytest.raises(PilotError):
            executions.actions(**kwargs)
    executions.cancel(execution_id=status["execution_id"], generation=pilot.generation)


def test_action_log_prunes_to_five_thousand_rows(tmp_path: Path) -> None:
    desktop, pilot, executions, driver, snapshot = make_stack(tmp_path)
    now = utc_now()
    with desktop.db.transaction() as conn:
        conn.executemany(
            "INSERT INTO pilot_action_log("
            "execution_id, plan_digest, mode, action_index, command, target, risk, "
            "status, window_handle, window_title, detail, created_at"
            ") VALUES (?, ?, 'strict', 1, 'wait', '', 'standard', 'executed', '', '', '', ?)",
            [(f"{index:016x}", "0" * 64, now) for index in range(1, 5000)],
        )
    assert desktop.db.query_one("SELECT COUNT(*) AS count FROM pilot_action_log")["count"] == 4999
    reviewed = reviewed_plan(pilot, snapshot)
    status = create(executions, pilot, snapshot, reviewed)
    assert desktop.db.query_one("SELECT COUNT(*) AS count FROM pilot_action_log")["count"] == 5000
    assert executions.actions(limit=100, offset=4900)["total"] == 5000
    assert executions.actions(limit=100, offset=5000)["items"] == []
    executions.cancel(execution_id=status["execution_id"], generation=pilot.generation)


def test_action_log_page_bounds_and_activity_clear(tmp_path: Path) -> None:
    desktop, pilot, executions, driver, snapshot = make_stack(tmp_path)
    reviewed = reviewed_plan(pilot, snapshot)
    status = create(executions, pilot, snapshot, reviewed)
    with pytest.raises(PilotError, match="limit"):
        executions.actions(limit=101)
    assert executions.actions(limit=2)["truncated"] is True
    executions.cancel(execution_id=status["execution_id"], generation=pilot.generation)

    from backend.data_lifecycle import DataLifecycle

    removed = DataLifecycle(desktop.db).clear("activity", "DELETE")["removed"]
    assert removed["pilot_action_log"] == 5
    assert executions.actions()["total"] == 0
