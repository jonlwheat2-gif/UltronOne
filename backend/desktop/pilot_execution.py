"""Guarded Strict/Autonomous Pilot execution and durable, redacted action logs.

The service coordinates with PilotService's authorization generation. Input is
performed only through the injected Windows driver; tests use a fake driver.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
import hashlib
import re
import secrets
import threading
import time
from typing import Any, Callable

from ..database import Database, utc_now
from .pilot_safety import (
    PilotError,
    StopController,
    compute_plan_digest,
    executable_actions,
    review_plan,
    safe_text,
)

AUTONOMOUS_APPROVAL = "ENABLE AUTONOMOUS PILOT"
MAX_ACTION_LOG_ROWS = 5_000
MAX_ACTION_LOG_PAGE = 100
_INPUT_COMMANDS = {"click", "type", "press"}
_ACTIVE_STATUSES = {"awaiting_approval", "running"}
_LOG_COLUMNS = (
    "id", "execution_id", "plan_digest", "mode", "action_index", "command",
    "target", "risk", "status", "window_handle", "window_title", "detail",
    "created_at", "completed_at",
)


def _action_digest(execution_id: str, action_index: int, plan_digest: str) -> str:
    return hashlib.sha256(f"{execution_id}:{action_index}:{plan_digest}".encode()).hexdigest()


def _log_target(action: dict[str, Any]) -> str:
    if action.get("command") == "done":
        return "[completion claim omitted]"
    return safe_text(action.get("target"), 160)


class PilotActionLog:
    """SQLite-backed action metadata; never stores typed text or coordinates."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def create(self, session: _ExecutionSession) -> None:
        created = utc_now()
        window = session.snapshot.get("window") or {}
        status = "pending" if session.mode == "strict" else "approved"
        detail = (
            "Awaiting explicit per-action approval."
            if session.mode == "strict"
            else "Approved with typed autonomous risk acceptance."
        )
        with self.db.transaction() as conn:
            conn.executemany(
                "INSERT INTO pilot_action_log("
                "execution_id, plan_digest, mode, action_index, command, target, risk, "
                "status, window_handle, window_title, detail, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        session.execution_id,
                        session.plan_digest,
                        session.mode,
                        item["public"]["index"],
                        item["command"],
                        _log_target(item["public"]),
                        item["public"]["risk"],
                        status,
                        safe_text(window.get("handle"), 20),
                        safe_text(window.get("title"), 160),
                        detail,
                        created,
                    )
                    for item in session.actions
                ],
            )
            conn.execute(
                "DELETE FROM pilot_action_log WHERE id NOT IN "
                "(SELECT id FROM pilot_action_log ORDER BY id DESC LIMIT ?)",
                (MAX_ACTION_LOG_ROWS,),
            )

    def update(self, execution_id: str, action_index: int, status: str, detail: str = "") -> None:
        final = status not in {"pending", "approved", "running"}
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE pilot_action_log SET status = ?, detail = ?, completed_at = ? "
                "WHERE execution_id = ? AND action_index = ?",
                (
                    status,
                    safe_text(detail, 240),
                    utc_now() if final else None,
                    execution_id,
                    action_index,
                ),
            )

    def cancel_pending(self, execution_id: str, detail: str) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE pilot_action_log SET status = 'cancelled', detail = ?, completed_at = ? "
                "WHERE execution_id = ? AND status IN ('pending', 'approved', 'running')",
                (safe_text(detail, 240), utc_now(), execution_id),
            )

    def list(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        execution_id: str | None = None,
    ) -> dict[str, Any]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_ACTION_LOG_PAGE:
            raise ValueError(f"limit must be between 1 and {MAX_ACTION_LOG_PAGE}.")
        if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= MAX_ACTION_LOG_ROWS:
            raise ValueError(f"offset must be between 0 and {MAX_ACTION_LOG_ROWS}.")
        if execution_id is not None and not re.fullmatch(r"[0-9a-f]{16}", execution_id):
            raise ValueError("execution_id must be one 16-character lowercase hexadecimal identifier.")
        where = "WHERE execution_id = ?" if execution_id else ""
        params: tuple[Any, ...] = (execution_id,) if execution_id else ()
        columns = ", ".join(_LOG_COLUMNS)
        rows = self.db.query(
            f"SELECT {columns} FROM pilot_action_log {where} "
            "ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )
        total = self.db.query_one(
            f"SELECT COUNT(*) AS count FROM pilot_action_log {where}", params
        )["count"]
        next_offset = offset + len(rows)
        return {
            "items": [dict(row) for row in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
            "next_offset": next_offset if next_offset < total else None,
            "truncated": next_offset < total,
            "note": "Redacted metadata only: no typed text, coordinates, screenshots, or completion summaries are stored or returned.",
        }


@dataclass
class _ExecutionSession:
    execution_id: str
    generation: int
    snapshot: dict[str, Any]
    plan_digest: str
    mode: str
    actions: list[dict[str, Any]]
    status: str
    next_index: int = 0
    input_executed: bool = False
    input_attempted: bool = False
    current_input_started: bool = False
    last_activity: float = 0.0
    timer: threading.Timer | None = None


class PilotExecutionService:
    """One active, generation-bound execution with Strict or Autonomous mode."""

    def __init__(
        self,
        db: Database,
        pilot: Any,
        *,
        driver: Any | None = None,
        clock: Callable[[], float] = time.monotonic,
        idle_seconds: float = 300.0,
    ) -> None:
        if not 0 < idle_seconds <= 300:
            raise ValueError("Pilot idle timeout must be greater than zero and at most 300 seconds.")
        self.db = db
        self.pilot = pilot
        self.driver = driver or pilot
        self.log = PilotActionLog(db)
        self._clock = clock
        self._idle_seconds = float(idle_seconds)
        self._active: _ExecutionSession | None = None
        self._worker_active = False
        self._worker_session: _ExecutionSession | None = None
        self._worker_idle = threading.Event()
        self._worker_idle.set()
        self._idle_handler: Callable[[], Any] | None = None

    @property
    def idle_handler(self) -> Callable[[], Any] | None:
        return self._idle_handler

    @idle_handler.setter
    def idle_handler(self, handler: Callable[[], Any] | None) -> None:
        self._idle_handler = handler

    @property
    def stop_controller(self) -> StopController:
        return self.pilot.stop_controller

    @property
    def has_active(self) -> bool:
        """Include retiring input so re-enable cannot reset an in-flight Stop."""
        with self.pilot.guard():
            return self._active is not None or self._worker_active

    @property
    def retiring(self) -> bool:
        with self.pilot.guard():
            return self._worker_active and (
                self._active is None or self._active.status not in _ACTIVE_STATUSES
            )

    def wait_for_retirement(self, timeout: float = 5.0) -> bool:
        return self._worker_idle.wait(timeout)

    def _begin_worker_locked(self, session: _ExecutionSession) -> None:
        if self._worker_active:
            raise PilotError("The previous Pilot input is still retiring; no new action was started.", 409)
        self._worker_active = True
        self._worker_session = session
        self._worker_idle.clear()

    def _end_worker_locked(self) -> None:
        self._worker_active = False
        self._worker_session = None
        self._worker_idle.set()

    def _status(self, session: _ExecutionSession) -> dict[str, Any]:
        with self.pilot.guard():
            current = None
            if session.status in _ACTIVE_STATUSES and session.next_index < len(session.actions):
                item = session.actions[session.next_index]
                current = {
                    "action": copy.deepcopy(item["public"]),
                    "action_digest": _action_digest(
                        session.execution_id, item["public"]["index"], session.plan_digest
                    ),
                }
            return {
                "execution_id": session.execution_id,
                "mode": session.mode,
                "status": session.status,
                "plan_digest": session.plan_digest,
                "action_count": len(session.actions),
                "completed_actions": session.next_index,
                "next_action_index": session.next_index + 1 if current else None,
                "current": current,
                "input_executed": session.input_executed,
                "input_attempted": session.input_attempted,
                "global_input_hooks_installed": self.stop_controller.snapshot()["global_input_hooks_installed"],
                "generation": self.pilot.generation,
                "note": "input_attempted means an input action started and its outcome may be uncertain. Typed text and coordinates are never returned; verify outcomes with a fresh inspection.",
            }

    def status(self) -> dict[str, Any] | None:
        with self.pilot.guard():
            # Keep final/attempt metadata visible while its worker and hooks retire.
            session = self._active or self._worker_session
            return self._status(session) if session else None

    def _arm_timer_locked(self, session: _ExecutionSession) -> None:
        if session.timer:
            session.timer.cancel()
        session.last_activity = self._clock()
        self.stop_controller.note_activity()
        timer = threading.Timer(
            self._idle_seconds,
            self._expire,
            args=(session.execution_id, session.last_activity),
        )
        timer.daemon = True
        session.timer = timer
        timer.start()

    def _expire(self, execution_id: str, expected_activity: float) -> None:
        with self.pilot.guard():
            session = self._active
            if (
                session is None
                or session.execution_id != execution_id
                or session.status not in _ACTIVE_STATUSES
                or session.last_activity != expected_activity
            ):
                return
            if self._idle_handler:
                self._idle_handler()
            else:
                self.pilot.stop()
                self.revoke()

    def revoke(self) -> None:
        """Cancel active work and latch Stop before clearing authorization state."""
        with self.pilot.guard():
            session = self._active
            if not session:
                return
            if not self.stop_controller.snapshot()["stopped"]:
                self.stop_controller.stop("Pilot execution was revoked; no further input will be started.")
            self._active = None
            if session.timer:
                session.timer.cancel()
            session.status = "cancelled"
            session.current_input_started = False
            self.log.cancel_pending(
                session.execution_id,
                "Pilot Stop, opt-out, data clear, or shutdown cancelled remaining actions; verify any in-flight input.",
            )

    def create(
        self,
        *,
        snapshot_id: str,
        plan_text: str,
        plan_digest: str,
        mode: str,
        confirmation: str | None,
        generation: int,
    ) -> dict[str, Any]:
        if mode not in {"strict", "autonomous"}:
            raise PilotError("Choose strict or autonomous mode.", 400)
        if not isinstance(plan_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", plan_digest):
            raise PilotError("Review the complete plan before execution.", 400)
        if mode == "autonomous" and confirmation != AUTONOMOUS_APPROVAL:
            raise PilotError(f"Type '{AUTONOMOUS_APPROVAL}' to accept the exact window, complete plan, and every listed risk.", 403)
        with self.pilot.guard():
            self.pilot.ensure_generation(generation)
            if self._active or self._worker_active:
                raise PilotError("Another Pilot execution is active or retiring. Stop or finish it first.", 409)
            snapshot = self.pilot.execution_snapshot(snapshot_id, generation)
            reviewed = review_plan(plan_text, snapshot)
            expected = compute_plan_digest(snapshot_id, plan_text)
            if not secrets.compare_digest(plan_digest, expected) or reviewed.get("plan_digest") != expected:
                raise PilotError("The plan changed after review. Review the complete plan again.", 409)
            if not reviewed.get("valid"):
                raise PilotError(f"The plan is {reviewed.get('review_state', 'invalid')}; no input was performed.", 400)
            try:
                actions = executable_actions(plan_text, reviewed)
            except ValueError as exc:
                raise PilotError(str(exc), 409) from exc
            if self.pilot.authorize() != generation:
                raise PilotError("Pilot authorization changed; no input was performed.", 403)
            session = _ExecutionSession(
                execution_id=secrets.token_hex(8),
                generation=generation,
                snapshot=snapshot,
                plan_digest=expected,
                mode=mode,
                actions=actions,
                status="awaiting_approval" if mode == "strict" else "running",
            )
            worker_started = False
            try:
                self.log.create(session)
                self._active = session
                self._arm_timer_locked(session)
                if mode == "autonomous":
                    self._begin_worker_locked(session)
                    worker_started = True
            except Exception as exc:
                self._active = None
                if worker_started:
                    self._end_worker_locked()
                try:
                    self.log.cancel_pending(session.execution_id, "Execution initialization failed; no input was performed.")
                except Exception:
                    # The original initialization failure is already fail-closed;
                    # never replace it with a second database error or run input.
                    pass
                self.pilot.stop()
                raise PilotError("The durable action log or watchdog could not be initialized; no input was performed.", 409) from exc
        if mode == "autonomous":
            return self._run(session, autonomous=True)
        return self._status(session)

    def cancel(self, *, execution_id: str, generation: int) -> dict[str, Any]:
        """Reject the remaining plan and latch Stop, including during typing."""
        with self.pilot.guard():
            self.pilot.ensure_generation(generation)
            session = self._active
            if not session or session.execution_id != execution_id:
                raise PilotError("The active Pilot execution is unknown or already finished.", 409)
            self.pilot.stop()
            self.revoke()
            return self._status(session)

    def approve(
        self,
        *,
        execution_id: str,
        action_index: int,
        action_digest: str,
        generation: int,
    ) -> dict[str, Any]:
        if not isinstance(action_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", action_digest):
            raise PilotError("The displayed action changed. Review the current action again.", 409)
        if isinstance(action_index, bool) or not isinstance(action_index, int):
            raise PilotError("Approve the currently displayed action, in order.", 409)
        with self.pilot.guard():
            self.pilot.ensure_generation(generation)
            session = self._active
            if not session or session.execution_id != execution_id or session.mode != "strict":
                raise PilotError("The strict Pilot execution is unknown or already finished.", 409)
            if session.status != "awaiting_approval" or action_index != session.next_index + 1:
                raise PilotError("Approve the currently displayed action, in order.", 409)
            expected = _action_digest(execution_id, action_index, session.plan_digest)
            if not secrets.compare_digest(action_digest, expected):
                raise PilotError("The displayed action changed. Review the current action again.", 409)
            self._begin_worker_locked(session)
            session.status = "running"
            session.current_input_started = False
            try:
                self._arm_timer_locked(session)
            except Exception as exc:
                session.status = "awaiting_approval"
                self._end_worker_locked()
                raise PilotError("The watchdog could not be restarted; the action was not approved.", 409) from exc
        return self._run(session, autonomous=False)

    def _check_running_locked(self, session: _ExecutionSession) -> dict[str, Any]:
        self.pilot.ensure_generation(session.generation)
        if self._active is not session or session.status != "running":
            raise PilotError("Pilot was stopped; no further input will be sent.", 403)
        stopped = self.stop_controller.snapshot()
        if stopped["stopped"]:
            raise PilotError(str(stopped["reason"]) or "Pilot was stopped.", 403)
        return session.actions[session.next_index]

    def _stopped_locked(self, session: _ExecutionSession) -> bool:
        return (
            self._active is not session
            or self.pilot.generation != session.generation
            or bool(self.stop_controller.snapshot()["stopped"])
        )

    def _request_stop_locked(self) -> None:
        if self._idle_handler:
            self._idle_handler()
        else:
            self.pilot.stop()
            self.revoke()

    def _wait(self, milliseconds: int, session: _ExecutionSession) -> None:
        deadline = self._clock() + milliseconds / 1000.0
        while True:
            with self.pilot.guard():
                self._check_running_locked(session)
            remaining = deadline - self._clock()
            if remaining <= 0:
                return
            time.sleep(min(0.025, remaining))

    def _execute_index(self, session: _ExecutionSession) -> str:
        with self.pilot.guard():
            item = self._check_running_locked(session)
            command = item["command"]
            public = item["public"]
            session.current_input_started = command in _INPUT_COMMANDS
            if command in _INPUT_COMMANDS:
                session.input_attempted = True
            detail = (
                "Input attempt started; the outcome must be verified."
                if command in _INPUT_COMMANDS
                else "Approved action started."
            )
            self.log.update(session.execution_id, public["index"], "running", detail)
        try:
            if command == "wait":
                self._wait(int(item["arguments"]["milliseconds"]), session)
            elif command != "done":
                self.driver.execute_action(item["arguments"], public, session.snapshot, self.stop_controller)
        except Exception as exc:
            with self.pilot.guard():
                if command in _INPUT_COMMANDS and (
                    not isinstance(exc, PilotError) or exc.input_attempted
                ):
                    session.input_executed = True
            raise
        with self.pilot.guard():
            session.current_input_started = False
            if self._stopped_locked(session):
                if self._active is session:
                    self._request_stop_locked()
                session.status = "cancelled"
                if command in _INPUT_COMMANDS:
                    session.input_executed = True
                self.log.update(
                    session.execution_id,
                    public["index"],
                    "completed_after_stop" if command in _INPUT_COMMANDS else "cancelled",
                    "Stop arrived during or after the action; verify the outcome before retrying.",
                )
                self.log.cancel_pending(session.execution_id, "Stopped; no further input will be started.")
                return "stopped"
            session.next_index += 1
            if command in _INPUT_COMMANDS:
                session.input_executed = True
            session.status = "completed" if session.next_index >= len(session.actions) else "running"
            detail = (
                "Completion claim reviewed; it is not proof of success and its text was not logged."
                if command == "done"
                else "Action returned; verify the outcome with a fresh inspection."
            )
            self.log.update(session.execution_id, public["index"], "executed", detail)
            return "executed"

    def _complete_locked(self, session: _ExecutionSession) -> dict[str, Any]:
        self._active = None
        if session.timer:
            session.timer.cancel()
        session.status = "completed"
        session.current_input_started = False
        self.pilot.revoke()
        return self._status(session)

    def _fail(self, session: _ExecutionSession, error: Exception) -> tuple[bool, bool, bool]:
        """Record a sanitized failure; return (stopped, input attempted, redact)."""
        with self.pilot.guard():
            stopped = self._stopped_locked(session)
            item = session.actions[session.next_index] if session.next_index < len(session.actions) else None
            command = item["command"] if item else ""
            public = item["public"] if item else None
            input_command = command in _INPUT_COMMANDS
            attempted = input_command and (
                session.current_input_started
                and (stopped or not isinstance(error, PilotError) or error.input_attempted)
            )
            if attempted:
                session.input_executed = True
            if self._active is session:
                if stopped:
                    self._request_stop_locked()
                else:
                    self._active = None
                    if session.timer:
                        session.timer.cancel()
                    self.pilot.revoke()
            session.status = "cancelled" if stopped else "failed"
            session.current_input_started = False
            if item and public:
                if stopped:
                    status = "uncertain" if attempted else "cancelled"
                    detail = (
                        "Stop arrived during input; its outcome is uncertain. Verify before retrying."
                        if attempted
                        else "Stopped before input; no input was attempted for this action."
                    )
                elif attempted:
                    status = "uncertain"
                    detail = "Input may have been sent before the failure; verify the outcome before retrying."
                else:
                    status = "failed"
                    detail = (
                        "Typing failed; typed text and raw error details were redacted."
                        if command == "type"
                        else safe_text(str(error), 240) if isinstance(error, PilotError)
                        else error.__class__.__name__
                    )
                if command == "type" and status == "failed":
                    detail = "Typing failed; typed text and raw error details were redacted."
                self.log.update(session.execution_id, public["index"], status, detail)
            self.log.cancel_pending(session.execution_id, "The run ended; no further input will be started.")
            return stopped, attempted, command == "type"

    def _run(self, session: _ExecutionSession, *, autonomous: bool) -> dict[str, Any]:
        try:
            return self._run_inner(session, autonomous=autonomous)
        finally:
            # Re-enable/new-run authorization stays blocked until the driver and
            # global hooks have completely exited, even after Stop cleared _active.
            with self.pilot.guard():
                self._end_worker_locked()

    def _run_inner(self, session: _ExecutionSession, *, autonomous: bool) -> dict[str, Any]:
        try:
            with self.driver.hook_session(self.stop_controller):
                while True:
                    outcome = self._execute_index(session)
                    if outcome == "stopped":
                        break
                    with self.pilot.guard():
                        if self._active is not session or session.status == "completed":
                            break
                        session.status = "running" if autonomous else "awaiting_approval"
                        self._arm_timer_locked(session)
                        if not autonomous:
                            break
        except Exception as exc:
            stopped, attempted, redact = self._fail(session, exc)
            if isinstance(exc, PilotError) and not stopped and not attempted and not redact:
                raise PilotError(safe_text(str(exc), 240) or "Pilot action failed; no further input will be started.", exc.status_code) from exc
            raise PilotError(
                "Pilot action failed, was stopped, or has an uncertain outcome; remaining actions were cancelled. Verify the window before retrying.",
                409,
            ) from exc

        # A run is not complete or reusable until its global hooks are removed.
        with self.pilot.guard():
            if self._active is session and self._stopped_locked(session):
                session.status = "cancelled"
                session.current_input_started = False
                self._request_stop_locked()
                self.log.cancel_pending(session.execution_id, "Stop arrived while input hooks were unloading; verify any in-flight outcome.")
            elif self._active is session and session.status == "completed":
                return self._complete_locked(session)
            return self._status(session)

    def actions(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        execution_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            return self.log.list(limit=limit, offset=offset, execution_id=execution_id)
        except ValueError as exc:
            raise PilotError(str(exc), 400) from exc
