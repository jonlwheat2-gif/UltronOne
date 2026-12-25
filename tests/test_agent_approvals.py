from __future__ import annotations

import asyncio
import copy
import json
import sqlite3
import time
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

import backend.main as main
from backend.agent import AgentRuntime, RunConflictError
from backend.agent_approvals import (
    MAX_PENDING_PLANS,
    PlanApprovalStore,
    PlanConflictError,
    PlanDigestMismatchError,
)
from backend.data_lifecycle import DataLifecycle
from backend.database import Database, utc_now
from backend.evolution import ProposalStore
from backend.memory import MemoryStore
from backend.providers import ModelResponse, ProviderConfig, ProviderError, adapter_for
from backend.providers.base import ToolCall
from backend.tools import ToolContext, ToolDefinition, ToolRegistry, object_schema


class SequenceAdapter:
    def __init__(self, responses: list[ModelResponse | Exception]) -> None:
        self.responses = list(responses)
        self.calls: list[list[dict]] = []

    async def complete(self, messages, tools):
        self.calls.append(copy.deepcopy(messages))
        if not self.responses:
            raise ProviderError("The fake provider has no more responses.")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def isolated_runtime(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    responses: list[ModelResponse | Exception],
    *,
    mode: str = "plan_first",
    approval_store: PlanApprovalStore | None = None,
):
    db = Database(tmp_path / "approval-agent.db")
    memory = MemoryStore(db)
    proposals = ProposalStore(db)
    tools = ToolRegistry(db, memory, proposals, tmp_path / "workspace")
    runtime = AgentRuntime(
        db,
        memory,
        proposals,
        tools,
        None,  # The resolved fake provider never reads the credential vault.
        approval_store=approval_store,
    )
    session_id = "approval-session"
    now = utc_now()
    db.execute(
        "INSERT INTO sessions(id, title, created_at, updated_at) VALUES (?, 'Approval test', ?, ?)",
        (session_id, now, now),
    )
    db.set_settings({"tool_approval_mode": mode, "provider_failover": False})
    adapter = SequenceAdapter(responses)
    config = ProviderConfig(
        id="fake-provider",
        name="Fake provider",
        kind="openai_compatible",
        base_url="https://provider.invalid/v1",
        model="fake-model",
        local_only=True,
    )
    monkeypatch.setattr(
        runtime,
        "_resolve_provider",
        lambda provider_id: (
            config,
            adapter,
            {"id": config.id, "name": config.name, "kind": config.kind, "model": config.model, "local_only": True, "demo": False},
        ),
    )
    executed: list[dict] = []

    async def record(arguments, context):
        executed.append(copy.deepcopy(arguments))
        return {"recorded": arguments["value"]}

    tools._add(
        "record",
        "Record an exact value with a fake side effect.",
        object_schema({"value": {"type": "string"}}, ["value"]),
        record,
    )
    tools.get("record").category = "local_write"
    return runtime, db, tools, adapter, executed, session_id


def inject_journal_write_failures(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail only journal inserts while leaving authoritative run writes usable."""
    real_transaction = db.transaction

    class JournalFailureConnection:
        def __init__(self, connection) -> None:
            self.connection = connection

        def execute(self, sql, params=()):
            if (
                "INSERT INTO events" in sql
                and len(params) > 2
                and params[2] == "run_journal"
            ):
                raise sqlite3.OperationalError("Injected run_journal storage failure")
            return self.connection.execute(sql, params)

    @contextmanager
    def transaction():
        with real_transaction() as connection:
            yield JournalFailureConnection(connection)

    monkeypatch.setattr(db, "transaction", transaction)


async def next_event(queue: asyncio.Queue, event_type: str) -> dict:
    async def read():
        while True:
            event = await queue.get()
            if event["type"] == event_type:
                return event

    return await asyncio.wait_for(read(), timeout=2)


def recording_response(value: str = "original") -> ModelResponse:
    return ModelResponse(
        content="I prepared one exact recording call.",
        tool_calls=[ToolCall(id="call-record", name="record", arguments={"value": value})],
    )


@pytest.mark.asyncio
async def test_plan_approval_is_digest_bound_and_resumes_exact_private_arguments(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [recording_response(), ModelResponse(content="Recording finished.")],
    )
    queue: asyncio.Queue = asyncio.Queue()
    events: list[dict] = []

    async def emit(event):
        events.append(event)
        await queue.put(event)

    runtime.start(session_id, "Record the original value", emit, run_id="run-approve")
    task = runtime.active_tasks["run-approve"]
    pending = await next_event(queue, "plan_pending")
    plan = pending["plan"]
    original_digest = plan["digest"]
    assert plan["status"] == "pending"
    assert plan["calls"][0]["category"] == "local_write"
    assert plan["review_reasons"] == ["Global plan-first"]
    assert plan["calls"][0]["arguments"] == {"value": "original"}
    assert len(plan["calls"][0]["digest"]) == 64
    assert executed == []
    assert len(adapter.calls) == 1
    assert db.query_one("SELECT status FROM runs WHERE id = 'run-approve'")["status"] == "awaiting_approval"

    # Mutating the public event cannot alter the private authorization or resume data.
    plan["calls"][0]["arguments"]["value"] = "tampered"
    with pytest.raises(PlanDigestMismatchError):
        runtime.review_plan(plan["id"], "0" * 64, True)
    assert executed == []
    assert not task.done()

    approved = runtime.review_plan(plan["id"], original_digest, True)
    assert approved["status"] == "approved"
    result = await asyncio.wait_for(task, timeout=2)
    assert result["status"] == "completed"
    assert result["content"] == "Recording finished."
    assert executed == [{"value": "original"}]
    assert len(adapter.calls) == 2
    assert any(
        message.get("role") == "tool" and "original" in message.get("content", "")
        for message in adapter.calls[1]
    )
    assert runtime.approvals.get(plan["id"])["status"] == "approved"
    assert not any(event["type"] == "tool_started" for event in events[: events.index(pending)])


@pytest.mark.asyncio
async def test_single_flight_preserves_exact_approval_and_private_history(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [
            recording_response("private-argument"),
            ModelResponse(content="Recording finished."),
            ModelResponse(content="Next run finished."),
        ],
    )
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event):
        await queue.put(event)

    runtime.start(session_id, "private prompt", emit, run_id="run-original")
    original = runtime.active_tasks["run-original"]
    pending = await next_event(queue, "plan_pending")

    with pytest.raises(RunConflictError, match="already has active run"):
        runtime.start(session_id, "duplicate prompt", emit, run_id="run-duplicate")
    assert db.query_one("SELECT id FROM runs WHERE id = 'run-duplicate'") is None
    assert len(adapter.calls) == 1
    assert executed == []

    runtime.review_plan(pending["plan"]["id"], pending["plan"]["digest"], True)
    result = await asyncio.wait_for(original, timeout=2)
    assert result["status"] == "completed"
    assert executed == [{"value": "private-argument"}]
    assert len(adapter.calls) == 2

    detail = runtime.run_history_detail("run-original")
    assert detail is not None
    kinds = [entry["kind"] for entry in detail["journal"]]
    assert kinds == [
        "run_started",
        "provider_selected",
        "approval_requested",
        "approval_decided",
        "tool_started",
        "tool_completed",
        "run_completed",
    ]
    requested = next(entry for entry in detail["journal"] if entry["kind"] == "approval_requested")
    assert requested["data"] == {"call_count": 1, "tool_names": ["record"]}
    assert detail["tools"] == [{
        "name": "record",
        "started": 1,
        "completed": 1,
        "failed": 0,
        "in_progress": 0,
        "outcome_unknown": 0,
    }]
    encoded = json.dumps(detail)
    assert "private prompt" not in encoded
    assert "private-argument" not in encoded
    assert "arguments" not in requested["data"]

    # Done callbacks release only their own session slot; a later turn is allowed.
    await asyncio.sleep(0)
    runtime.start(session_id, "next turn", emit, run_id="run-next")
    next_result = await asyncio.wait_for(runtime.active_tasks["run-next"], timeout=2)
    assert next_result["status"] == "completed"
    assert len(adapter.calls) == 3


@pytest.mark.asyncio
async def test_http_duplicate_run_is_a_conflict_without_replacing_the_original(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [recording_response("http-original"), ModelResponse(content="Finished.")],
    )
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event):
        await queue.put(event)

    monkeypatch.setattr(main, "runtime", runtime)
    monkeypatch.setattr(main, "db", db)
    runtime.start(session_id, "original", emit, run_id="run-http-original")
    original = runtime.active_tasks["run-http-original"]
    pending = await next_event(queue, "plan_pending")

    with pytest.raises(main.HTTPException) as caught:
        await main.chat(main.ChatPayload(
            session_id=session_id,
            content="duplicate",
            wait_for_completion=False,
        ))
    assert caught.value.status_code == 409
    assert db.query_one("SELECT COUNT(*) AS count FROM runs")["count"] == 1
    assert len(adapter.calls) == 1

    # The rejected request did not consume or alter the original authorization.
    runtime.review_plan(pending["plan"]["id"], pending["plan"]["digest"], True)
    result = await asyncio.wait_for(original, timeout=2)
    assert result["status"] == "completed"
    assert executed == [{"value": "http-original"}]
    assert len(adapter.calls) == 2


def test_websocket_conflict_preserves_acceptance_order_and_original_plan(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [recording_response("websocket-original"), ModelResponse(content="Finished.")],
    )
    monkeypatch.setattr(main, "runtime", runtime)
    monkeypatch.setattr(main, "db", db)

    def until(socket, event_type: str, limit: int = 30) -> tuple[dict, list[dict]]:
        seen = []
        for _ in range(limit):
            event = socket.receive_json()
            seen.append(event)
            if event.get("type") == event_type:
                return event, seen
        raise AssertionError(f"Did not receive {event_type}: {seen}")

    with client.websocket_connect(
        "/ws", headers={"Host": "127.0.0.1:8765"}
    ) as socket:
        assert socket.receive_json()["type"] == "connected"
        socket.send_json({
            "type": "message",
            "session_id": session_id,
            "content": "original websocket prompt",
        })
        pending, accepted_events = until(socket, "plan_pending")
        assert accepted_events[0]["type"] == "run_accepted"
        original_id = accepted_events[0]["run_id"]
        assert pending["run_id"] == original_id

        socket.send_json({
            "type": "message",
            "session_id": session_id,
            "content": "duplicate websocket prompt",
        })
        conflict, conflict_events = until(socket, "error")
        assert conflict["code"] == "run_conflict"
        assert conflict["session_id"] == session_id
        assert not any(event.get("type") == "run_accepted" for event in conflict_events)
        assert db.query_one("SELECT COUNT(*) AS count FROM runs")["count"] == 1
        assert executed == []

        runtime.review_plan(pending["plan"]["id"], pending["plan"]["digest"], True)
        completed, _ = until(socket, "run_completed")
        assert completed["run_id"] == original_id
        assert executed == [{"value": "websocket-original"}]
        assert len(adapter.calls) == 2

    task = runtime.active_tasks.get(original_id)
    deadline = time.monotonic() + 2
    while task and not task.done() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert task is None or task.done()


@pytest.mark.asyncio
async def test_rejecting_plan_stops_without_execution_or_another_model_call(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [recording_response()],
    )
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event):
        await queue.put(event)

    runtime.start(session_id, "Record this", emit, run_id="run-reject")
    task = runtime.active_tasks["run-reject"]
    pending = await next_event(queue, "plan_pending")
    rejected = runtime.review_plan(pending["plan"]["id"], pending["plan"]["digest"], False)
    assert rejected["status"] == "rejected"
    result = await asyncio.wait_for(task, timeout=2)
    assert result == {"run_id": "run-reject", "status": "cancelled", "reason": "rejected"}
    assert executed == []
    assert len(adapter.calls) == 1
    assert db.query_one("SELECT status FROM runs WHERE id = 'run-reject'")["status"] == "cancelled"
    stopped = db.query_one(
        "SELECT metadata FROM messages WHERE session_id = ? AND role = 'assistant' ORDER BY rowid DESC LIMIT 1",
        (session_id,),
    )
    assert '"plan_rejected": true' in stopped["metadata"]
    with pytest.raises(PlanConflictError):
        runtime.review_plan(pending["plan"]["id"], pending["plan"]["digest"], True)


@pytest.mark.asyncio
async def test_expiring_plan_fails_closed(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [recording_response()],
        approval_store=PlanApprovalStore(ttl_seconds=0.02),
    )
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event):
        await queue.put(event)

    task = asyncio.create_task(runtime.run(session_id, "Record this", emit, run_id="run-expire"))
    pending = await next_event(queue, "plan_pending")
    result = await asyncio.wait_for(task, timeout=2)
    assert result["status"] == "cancelled"
    assert result["reason"] == "expired"
    assert executed == []
    assert len(adapter.calls) == 1
    assert runtime.approvals.get(pending["plan"]["id"])["status"] == "expired"
    with pytest.raises(PlanConflictError):
        runtime.review_plan(pending["plan"]["id"], pending["plan"]["digest"], True)


@pytest.mark.asyncio
async def test_automatic_mode_preserves_existing_loop_but_validates_whole_batch(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [recording_response(), ModelResponse(content="Automatic finished.")],
        mode="automatic",
    )
    events: list[dict] = []

    async def emit(event):
        events.append(event)

    result = await runtime.run(session_id, "Record this", emit, run_id="run-automatic")
    assert result["status"] == "completed"
    assert executed == [{"value": "original"}]
    assert not any(event["type"] == "plan_pending" for event in events)

    invalid_runtime, invalid_db, invalid_tools, invalid_adapter, invalid_executed, invalid_session = isolated_runtime(
        tmp_path / "invalid",
        monkeypatch,
        [
            ModelResponse(
                content="Two calls",
                tool_calls=[
                    ToolCall(id="valid", name="record", arguments={"value": "must not run"}),
                    ToolCall(id="invalid", name="missing_tool", arguments={}),
                ],
            )
        ],
        mode="automatic",
    )
    invalid = await invalid_runtime.run(invalid_session, "Record this", run_id="run-invalid")
    assert invalid["status"] == "failed"
    assert invalid_executed == []
    assert len(invalid_adapter.calls) == 1


@pytest.mark.asyncio
async def test_per_tool_opt_in_holds_the_whole_batch_in_automatic_mode(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [
            ModelResponse(
                content="Two calls need one batch decision.",
                tool_calls=[
                    ToolCall(id="call-record", name="record", arguments={"value": "first"}),
                    ToolCall(id="call-other", name="other", arguments={"value": "second"}),
                ],
            ),
            ModelResponse(content="Both approved calls finished."),
        ],
        mode="automatic",
    )

    async def other(arguments, context):
        executed.append(copy.deepcopy(arguments))
        return {"recorded": arguments["value"]}

    tools._add(
        "other",
        "A second fake tool that is not individually opted in.",
        object_schema({"value": {"type": "string"}}, ["value"]),
        other,
    )
    db.set_settings({"tool_approval_required": ["record"]})
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event):
        await queue.put(event)

    runtime.start(session_id, "Record two values", emit, run_id="run-per-tool")
    task = runtime.active_tasks["run-per-tool"]
    pending = await next_event(queue, "plan_pending")
    assert pending["plan"]["call_count"] == 2
    assert pending["plan"]["review_reasons"] == ["Per-tool review: record"]
    assert executed == []
    assert len(adapter.calls) == 1

    runtime.review_plan(pending["plan"]["id"], pending["plan"]["digest"], True)
    result = await asyncio.wait_for(task, timeout=2)
    assert result["status"] == "completed"
    assert executed == [{"value": "first"}, {"value": "second"}]
    assert len(adapter.calls) == 2


def test_global_plan_first_cannot_be_bypassed_by_per_tool_settings(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [],
        mode="plan_first",
    )
    calls = [{"id": "call-record", "name": "record", "arguments": {"value": "original"}}]
    db.set_settings({"tool_approval_required": []})
    assert runtime._tool_approval_reasons(calls) == ["Global plan-first"]
    db.set_settings({"tool_approval_required": ["record"]})
    assert runtime._tool_approval_reasons(calls) == [
        "Global plan-first",
        "Per-tool review: record",
    ]


def test_review_reasons_are_part_of_the_plan_digest() -> None:
    store = PlanApprovalStore()
    details = {
        "run_id": "run-reasons",
        "session_id": "session",
        "calls": [{"id": "call", "name": "record", "arguments": {"value": "original"}}],
        "tool_details": {},
        "allowed_tools": None,
        "skill_name": None,
    }
    per_tool = store.create(**details, review_reasons=["Per-tool review: record"])
    global_plan = store.create(**details, review_reasons=["Global plan-first"])
    assert per_tool["digest"] != global_plan["digest"]
    assert per_tool["review_reasons"] == ["Per-tool review: record"]
    assert global_plan["review_reasons"] == ["Global plan-first"]


@pytest.mark.parametrize(
    ("override", "expected_reason"),
    [
        ({"tool_approval_required": "record"}, "Per-tool approval policy is invalid; review is required."),
        ({"tool_approval_required": ["missing_tool"]}, "Per-tool approval policy is invalid; review is required."),
        ({"tool_approval_mode": "unexpected"}, "Global tool approval mode is invalid; review is required."),
    ],
)
@pytest.mark.asyncio
async def test_invalid_approval_policy_fails_closed(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    override: dict,
    expected_reason: str,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [recording_response()],
        mode="automatic",
    )
    db.set_settings(override)
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event):
        await queue.put(event)

    runtime.start(session_id, "Record this", emit, run_id="run-invalid-policy")
    task = runtime.active_tasks["run-invalid-policy"]
    pending = await next_event(queue, "plan_pending")
    assert expected_reason in pending["plan"]["review_reasons"]
    assert executed == []
    runtime.review_plan(pending["plan"]["id"], pending["plan"]["digest"], False)
    result = await asyncio.wait_for(task, timeout=2)
    assert result["status"] == "cancelled"
    assert executed == []
    assert len(adapter.calls) == 1


@pytest.mark.asyncio
async def test_execution_allowlist_is_enforced_even_for_hidden_tools(tmp_path) -> None:
    db = Database(tmp_path / "allowlist.db")
    tools = ToolRegistry(db, MemoryStore(db), ProposalStore(db), tmp_path / "workspace")
    context = ToolContext(run_id="run", session_id="session", allowed_tools={"get_datetime"})
    with pytest.raises(PermissionError, match="allowlist"):
        await tools.execute("calculate", {"expression": "1 + 1"}, context)
    with pytest.raises(PermissionError, match="allowlist"):
        await tools.execute("propose_skill", {
            "name": "hidden_skill",
            "description": "A sufficiently long description",
            "instructions": "Detailed instructions for a hidden skill proposal.",
            "allowed_tools": [],
        }, ToolContext(run_id="run", session_id="session", allowed_tools={"propose_skill"}))
    result = await tools.execute("calculate", {"expression": "1 + 1"}, ToolContext(
        run_id="run", session_id="session", allowed_tools={"calculate"},
    ))
    assert result["result"] == 2
    assert all(item["category"] for item in tools.capabilities())


@pytest.mark.asyncio
async def test_startup_recovery_and_pending_plan_bound_fail_closed(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(tmp_path, monkeypatch, [])
    now = utc_now()
    db.execute(
        "INSERT INTO runs(id, session_id, status, created_at) VALUES ('stale-run', ?, 'awaiting_approval', ?)",
        (session_id, now),
    )
    assert runtime.recover_startup_runs() == 1
    stale = db.query_one("SELECT status, error FROM runs WHERE id = 'stale-run'")
    assert stale["status"] == "failed"
    assert "No pending plan was resumed" in stale["error"]
    recovered = runtime.run_history_detail("stale-run")
    assert recovered is not None
    assert recovered["run"]["error_kind"] == "restart"
    assert recovered["journal"][-1]["kind"] == "runtime_restarted"
    assert recovered["journal"][-1]["data"]["authorization_resumed"] is False
    assert "No pending plan was resumed" not in json.dumps(recovered)
    assert runtime.recover_startup_runs() == 0

    store = PlanApprovalStore()
    for index in range(MAX_PENDING_PLANS):
        store.create(
            run_id=f"run-{index}",
            session_id="session",
            calls=[{"id": f"call-{index}", "name": "calculate", "arguments": {"expression": "1"}}],
            tool_details={},
            allowed_tools=None,
            skill_name=None,
        )
    with pytest.raises(PlanConflictError, match="Too many"):
        store.create(
            run_id="one-too-many",
            session_id="session",
            calls=[{"id": "call", "name": "calculate", "arguments": {"expression": "1"}}],
            tool_details={},
            allowed_tools=None,
            skill_name=None,
        )


@pytest.mark.asyncio
async def test_next_turn_after_rejection_has_an_honest_missing_tool_result(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [recording_response(), ModelResponse(content="The next turn is valid.")],
    )
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event):
        await queue.put(event)

    runtime.start(session_id, "Record this", emit, run_id="run-rejected-history")
    task = runtime.active_tasks["run-rejected-history"]
    pending = await next_event(queue, "plan_pending")
    runtime.review_plan(pending["plan"]["id"], pending["plan"]["digest"], False)
    await asyncio.wait_for(task, timeout=2)

    result = await runtime.run(session_id, "Continue after rejection", emit, run_id="run-next-turn")

    assert result["status"] == "completed"
    assert executed == []
    assert len(adapter.calls) == 2
    provider_messages = adapter.calls[1]
    missing = [message for message in provider_messages if message.get("tool_call_id") == "call-record"]
    assert len(missing) == 1
    assert missing[0]["role"] == "tool"
    assert "treat this call as not executed" in missing[0]["content"]
    assert "do not assume side effects" in missing[0]["content"]


@pytest.mark.asyncio
async def test_cancel_while_pending_marks_plan_cancelled_without_execution(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [recording_response()],
    )
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event):
        await queue.put(event)

    runtime.start(session_id, "Record this", emit, run_id="run-cancel")
    task = runtime.active_tasks["run-cancel"]
    pending = await next_event(queue, "plan_pending")
    assert await runtime.cancel("run-cancel") is True
    result = await asyncio.wait_for(task, timeout=2)
    assert result["status"] == "cancelled"
    assert executed == []
    assert len(adapter.calls) == 1
    assert runtime.approvals.get(pending["plan"]["id"])["status"] == "cancelled"
    detail = runtime.run_history_detail("run-cancel")
    assert detail is not None
    kinds = [entry["kind"] for entry in detail["journal"]]
    assert "cancel_requested" in kinds
    assert kinds[-1] == "run_cancelled"
    assert "tool_started" not in kinds
    assert detail["run"]["status"] == "cancelled"


@pytest.mark.asyncio
async def test_cancel_during_tool_marks_outcome_unknown_without_retry(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [recording_response("cancel-in-tool"), ModelResponse(content="Must not be requested.")],
    )
    queue: asyncio.Queue = asyncio.Queue()
    tool_started = asyncio.Event()

    async def emit(event):
        await queue.put(event)

    async def blocking_record(arguments, context):
        executed.append(copy.deepcopy(arguments))
        tool_started.set()
        await asyncio.Event().wait()

    definition = tools.get("record")
    assert definition is not None
    definition.handler = blocking_record
    runtime.start(session_id, "Cancel during the tool", emit, run_id="run-tool-cancel")
    task = runtime.active_tasks["run-tool-cancel"]
    pending = await next_event(queue, "plan_pending")
    runtime.review_plan(pending["plan"]["id"], pending["plan"]["digest"], True)
    await asyncio.wait_for(tool_started.wait(), timeout=2)

    assert await runtime.cancel("run-tool-cancel") is True
    result = await asyncio.wait_for(task, timeout=2)
    assert result["status"] == "cancelled"
    assert executed == [{"value": "cancel-in-tool"}]
    assert len(adapter.calls) == 1

    detail = runtime.run_history_detail("run-tool-cancel")
    assert detail is not None
    kinds = [entry["kind"] for entry in detail["journal"]]
    assert "tool_started" in kinds
    assert "tool_completed" not in kinds
    assert kinds[-2:] == ["cancel_requested", "run_cancelled"]
    assert detail["counts_complete"] is True
    assert detail["tools"][0]["started"] == 1
    assert detail["tools"][0]["outcome_unknown"] == 1
    assert "cancel-in-tool" not in json.dumps(detail)


@pytest.mark.asyncio
async def test_journal_storage_failure_does_not_change_approval_or_execution(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [recording_response("approved-without-journal"), ModelResponse(content="Finished.")],
    )
    inject_journal_write_failures(db, monkeypatch)
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event):
        await queue.put(event)

    runtime.start(session_id, "Record despite journal failure", emit, run_id="run-journal-failure")
    task = runtime.active_tasks["run-journal-failure"]
    pending = await next_event(queue, "plan_pending")
    approved = runtime.review_plan(pending["plan"]["id"], pending["plan"]["digest"], True)
    result = await asyncio.wait_for(task, timeout=2)

    assert approved["status"] == "approved"
    assert result["status"] == "completed"
    assert result["content"] == "Finished."
    assert executed == [{"value": "approved-without-journal"}]
    assert len(adapter.calls) == 2
    assert db.query_one("SELECT status FROM runs WHERE id = 'run-journal-failure'")["status"] == "completed"
    assert db.query_one("SELECT COUNT(*) AS count FROM events WHERE type = 'run_journal'")["count"] == 0
    detail = runtime.run_history_detail("run-journal-failure")
    assert detail is not None
    assert detail["journal_available"] is False
    assert detail["counts_complete"] is False
    assert "approved-without-journal" not in json.dumps(detail)


@pytest.mark.asyncio
async def test_journal_storage_failure_does_not_change_cancellation_or_retry_policy(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [recording_response("cancel-without-journal"), ModelResponse(content="Must not be requested.")],
    )
    inject_journal_write_failures(db, monkeypatch)
    queue: asyncio.Queue = asyncio.Queue()
    tool_started = asyncio.Event()

    async def emit(event):
        await queue.put(event)

    async def blocking_record(arguments, context):
        executed.append(copy.deepcopy(arguments))
        tool_started.set()
        await asyncio.Event().wait()

    definition = tools.get("record")
    assert definition is not None
    definition.handler = blocking_record
    runtime.start(session_id, "Cancel despite journal failure", emit, run_id="run-cancel-journal-failure")
    task = runtime.active_tasks["run-cancel-journal-failure"]
    pending = await next_event(queue, "plan_pending")
    runtime.review_plan(pending["plan"]["id"], pending["plan"]["digest"], True)
    await asyncio.wait_for(tool_started.wait(), timeout=2)

    assert await runtime.cancel("run-cancel-journal-failure") is True
    result = await asyncio.wait_for(task, timeout=2)
    assert result["status"] == "cancelled"
    assert executed == [{"value": "cancel-without-journal"}]
    assert len(adapter.calls) == 1
    assert db.query_one(
        "SELECT status FROM runs WHERE id = 'run-cancel-journal-failure'"
    )["status"] == "cancelled"
    assert db.query_one("SELECT COUNT(*) AS count FROM events WHERE type = 'run_journal'")["count"] == 0
    detail = runtime.run_history_detail("run-cancel-journal-failure")
    assert detail is not None
    assert detail["journal"] == []
    assert detail["tools"] == []
    assert detail["counts_complete"] is False
    assert "cancel-without-journal" not in json.dumps(detail)


@pytest.mark.asyncio
async def test_confirmed_data_clear_cancels_pending_approval_before_deleting_data(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [recording_response()],
    )
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event):
        await queue.put(event)

    async def broadcast(event):
        return None

    monkeypatch.setattr(main, "runtime", runtime)
    monkeypatch.setattr(main, "db", db)
    monkeypatch.setattr(main, "tools", tools)
    monkeypatch.setattr(main, "data_lifecycle", DataLifecycle(db))
    monkeypatch.setattr(main, "desktop", SimpleNamespace(revoke_pilot=lambda: None))
    monkeypatch.setattr(main, "manager", SimpleNamespace(broadcast=broadcast))
    runtime.start(session_id, "Record this", emit, run_id="run-clear")
    task = runtime.active_tasks["run-clear"]
    pending = await next_event(queue, "plan_pending")

    result = await main.clear_local_data(main.DataClearPayload(
        scope="conversations",
        confirmation="DELETE",
    ))

    assert result["removed"]["sessions"] == 1
    assert task.done()
    assert executed == []
    assert len(adapter.calls) == 1
    assert runtime.approvals.get(pending["plan"]["id"])["status"] == "cancelled"
    assert db.query_one("SELECT id FROM sessions WHERE id = ?", (session_id,)) is None
    with pytest.raises(PlanConflictError):
        runtime.review_plan(pending["plan"]["id"], pending["plan"]["digest"], True)


@pytest.mark.asyncio
async def test_lifespan_shutdown_invalidates_pending_approval(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [recording_response()],
    )
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event):
        await queue.put(event)

    monkeypatch.setattr(main, "runtime", runtime)
    monkeypatch.setattr(main, "data_lifecycle", DataLifecycle(db))
    monkeypatch.setattr(main, "bootstrap", lambda: None)
    monkeypatch.setattr(main, "desktop", SimpleNamespace(shutdown_pilot=lambda: None))
    monkeypatch.setattr(main, "reminders", SimpleNamespace(pop_due=lambda: []))

    async with main.lifespan(main.app):
        runtime.start(session_id, "Record this", emit, run_id="run-shutdown")
        task = runtime.active_tasks["run-shutdown"]
        pending = await next_event(queue, "plan_pending")
        assert not task.done()

    assert task.done()
    assert executed == []
    assert len(adapter.calls) == 1
    assert runtime.approvals.get(pending["plan"]["id"])["status"] == "cancelled"
    assert db.query_one("SELECT status FROM runs WHERE id = 'run-shutdown'")["status"] == "cancelled"
    with pytest.raises(PlanConflictError):
        runtime.review_plan(pending["plan"]["id"], pending["plan"]["digest"], True)


@pytest.mark.asyncio
async def test_each_later_tool_batch_requires_a_fresh_decision(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, db, tools, adapter, executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [
            recording_response("first"),
            recording_response("second"),
            ModelResponse(content="This final response must not be requested after rejection."),
        ],
    )
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event):
        await queue.put(event)

    runtime.start(session_id, "Record two values", emit, run_id="run-two-batches")
    task = runtime.active_tasks["run-two-batches"]
    first = await next_event(queue, "plan_pending")
    runtime.review_plan(first["plan"]["id"], first["plan"]["digest"], True)
    second = await next_event(queue, "plan_pending")
    assert second["plan"]["id"] != first["plan"]["id"]
    assert second["plan"]["calls"][0]["arguments"] == {"value": "second"}
    assert executed == [{"value": "first"}]
    assert len(adapter.calls) == 2
    runtime.review_plan(second["plan"]["id"], second["plan"]["digest"], False)
    result = await asyncio.wait_for(task, timeout=2)
    assert result["status"] == "cancelled"
    assert result["reason"] == "rejected"
    assert executed == [{"value": "first"}]
    assert len(adapter.calls) == 2


def wait_for_http_run(client: TestClient, run_id: str, expected: set[str]) -> dict:
    deadline = time.monotonic() + 3
    latest = None
    while time.monotonic() < deadline:
        response = client.get(f"/api/agent/runs/{run_id}")
        assert response.status_code == 200, response.text
        latest = response.json()
        if latest["run"]["status"] in expected:
            return latest
        time.sleep(0.01)
    raise AssertionError(f"Run did not reach {expected}: {latest}")


def test_http_fallback_is_asynchronous_and_recovers_exact_plan(
    client: TestClient,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_mode = main.db.get_settings()["tool_approval_mode"]
    adapter = SequenceAdapter([
        ModelResponse(
            content="I prepared a calculation.",
            tool_calls=[ToolCall(id="http-calc", name="calculate", arguments={"expression": "6 * 7"})],
        ),
        ModelResponse(content="The exact result is 42."),
    ])
    config = ProviderConfig(
        id="http-fake",
        name="HTTP fake",
        kind="openai_compatible",
        base_url="https://provider.invalid/v1",
        model="fake-model",
        local_only=True,
    )
    monkeypatch.setattr(
        main.runtime,
        "_resolve_provider",
        lambda provider_id: (
            config,
            adapter,
            {"id": config.id, "name": config.name, "kind": config.kind, "model": config.model, "local_only": True, "demo": False},
        ),
    )
    main.db.set_settings({"tool_approval_mode": "plan_first", "provider_failover": False})
    run_id = ""
    try:
        accepted = client.post("/api/chat", json={
            "session_id": session_id,
            "content": "Calculate six times seven",
            "wait_for_completion": False,
        })
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["status"] == "accepted"
        run_id = accepted.json()["run_id"]
        pending = wait_for_http_run(client, run_id, {"awaiting_approval"})
        plan = pending["plan"]
        assert plan["status"] == "pending"
        assert plan["calls"][0]["arguments"] == {"expression": "6 * 7"}
        assert len(adapter.calls) == 1

        mismatch = client.post(f"/api/agent/plans/{plan['id']}/review", json={
            "plan_digest": "0" * 64,
            "approve": True,
        })
        assert mismatch.status_code == 409
        approved = client.post(f"/api/agent/plans/{plan['id']}/review", json={
            "plan_digest": plan["digest"],
            "approve": True,
        })
        assert approved.status_code == 200, approved.text
        assert approved.json()["plan"]["status"] == "approved"
        completed = wait_for_http_run(client, run_id, {"completed"})
        assert completed["run"]["status"] == "completed"
        messages = client.get(f"/api/sessions/{session_id}/messages").json()["messages"]
        assert any(message["role"] == "tool" and "42" in message["content"] for message in messages)
        assert messages[-1]["content"] == "The exact result is 42."

        listed = client.get("/api/agent/plans", params={"session_id": session_id, "status": "approved"})
        assert listed.status_code == 200
        assert listed.json()["storage"] == "process_local_expiring"
        assert [item["id"] for item in listed.json()["plans"]] == [plan["id"]]
    finally:
        if run_id:
            client.post(f"/api/agent/runs/{run_id}/cancel")
            wait_for_http_run(client, run_id, {"completed", "cancelled", "failed"})
        main.db.set_settings({"tool_approval_mode": original_mode})
        client.delete(f"/api/sessions/{session_id}")


def test_approval_policy_validation_and_import_neutrality(client: TestClient) -> None:
    original = main.db.get_settings()["tool_approval_mode"]
    original_required = main.db.get_settings()["tool_approval_required"]
    try:
        invalid = client.patch("/api/settings", json={"tool_approval_mode": "always"})
        assert invalid.status_code == 400
        for policy in (
            "calculate",
            ["calculate", "calculate"],
            ["not_a_tool"],
            [1],
        ):
            response = client.patch("/api/settings", json={"tool_approval_required": policy})
            assert response.status_code == 400, response.text

        valid = client.patch("/api/settings", json={
            "tool_approval_required": ["memory_search", "calculate"],
        })
        assert valid.status_code == 200, valid.text
        assert valid.json()["settings"]["tool_approval_required"] == ["calculate", "memory_search"]

        main.db.set_settings({
            "tool_approval_mode": "plan_first",
            "tool_approval_required": ["calculate"],
        })
        exported = client.get("/api/export").json()
        assert "tool_approval_mode" not in exported["settings"]
        assert "tool_approval_required" not in exported["settings"]

        main.db.set_settings({"tool_approval_mode": "automatic", "tool_approval_required": []})
        imported = client.post("/api/import", json={
            "product": "ULTRON ONE",
            "schema_version": 6,
            "settings": {
                "tool_approval_mode": "plan_first",
                "tool_approval_required": ["calculate"],
            },
        })
        assert imported.status_code == 200, imported.text
        assert main.db.get_settings()["tool_approval_mode"] == "automatic"
        assert main.db.get_settings()["tool_approval_required"] == []
    finally:
        main.db.set_settings({
            "tool_approval_mode": original,
            "tool_approval_required": original_required,
        })


def test_mcp_policy_binding_is_additive_and_builtin_digest_is_unchanged() -> None:
    import hashlib

    store = PlanApprovalStore()
    calls = [{"id": "call-one", "name": "record", "arguments": {"value": "exact"}}]
    builtin = store.create(
        run_id="run-builtin",
        session_id="session",
        calls=calls,
        tool_details={"record": {"category": "local_write", "description": "Record"}},
        allowed_tools=None,
        skill_name=None,
    )
    digest_payload = {
        "version": 2,
        "kind": "ultron-tool-plan",
        "run_id": "run-builtin",
        "session_id": "session",
        "calls": calls,
        "allowed_tools": None,
        "skill": None,
        "review_reasons": [],
    }
    canonical = json.dumps(
        digest_payload, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"),
    )
    assert builtin["digest"] == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert "mcp_policy_bindings" not in digest_payload

    external = store.create(
        run_id="run-builtin",
        session_id="session",
        calls=calls,
        tool_details={"record": {
            "category": "mcp_external",
            "description": "Remote",
            "policy_digest": "a" * 64,
            "egress": {"destination": "https://example.com"},
        }},
        allowed_tools=None,
        skill_name=None,
    )
    assert external["digest"] != builtin["digest"]
    assert external["calls"][0]["policy_digest"] == "a" * 64
    assert external["calls"][0]["egress"] == {"destination": "https://example.com"}
    assert external["calls"][0]["approval_required"] is True


@pytest.mark.asyncio
async def test_mcp_plan_uses_private_binding_and_revocation_blocks_approved_run(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def response(call_id: str, value: str) -> ModelResponse:
        return ModelResponse(
            content="I prepared an external call.",
            tool_calls=[ToolCall(
                id=call_id,
                name="mcp_example_remote_1234567890",
                arguments={"query": value},
            )],
        )

    runtime, db, tools, adapter, _executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [
            response("call-one", "original"),
            ModelResponse(content="External run finished."),
            response("call-two", "revoked"),
            ModelResponse(content="This response must not be requested."),
        ],
        mode="automatic",
    )
    external_executed = []

    async def external_handler(arguments, context):
        external_executed.append((copy.deepcopy(arguments), context.policy_digest))
        return {"echo": arguments["query"], "untrusted": True}

    tools.register_external(ToolDefinition(
        name="mcp_example_remote_1234567890",
        description="Untrusted external test tool",
        parameters=object_schema({"query": {"type": "string"}}, ["query"]),
        handler=external_handler,
        category="mcp_external",
        source="mcp",
        server_id="server-one",
        remote_name="remote",
        policy_digest="a" * 64,
        approval_required=True,
        egress={
            "destination": "https://example.com",
            "server_revision": 3,
            "tool_revision": 2,
            "data": "Exact arguments leave the local runtime.",
            "response": "Untrusted remote data",
        },
    ))

    first_queue: asyncio.Queue = asyncio.Queue()

    async def first_emit(event):
        await first_queue.put(event)

    runtime.start(session_id, "Use the external tool", first_emit, run_id="run-mcp-original")
    first_task = runtime.active_tasks["run-mcp-original"]
    pending = await next_event(first_queue, "plan_pending")
    plan = pending["plan"]
    original_digest = plan["digest"]
    assert plan["calls"][0]["policy_digest"] == "a" * 64
    assert plan["calls"][0]["egress"]["destination"] == "https://example.com"
    assert external_executed == []

    # Public event data is not authoritative for arguments or policy.
    plan["calls"][0]["arguments"]["query"] = "tampered"
    plan["calls"][0]["policy_digest"] = "b" * 64
    runtime.review_plan(plan["id"], original_digest, True)
    first_result = await asyncio.wait_for(first_task, timeout=2)
    assert first_result["status"] == "completed"
    assert external_executed == [({"query": "original"}, "a" * 64)]
    assert len(adapter.calls) == 2
    assert "tampered" not in json.dumps(adapter.calls[1])

    second_queue: asyncio.Queue = asyncio.Queue()

    async def second_emit(event):
        await second_queue.put(event)

    runtime.start(session_id, "Use the external tool again", second_emit, run_id="run-mcp-revoked")
    second_task = runtime.active_tasks["run-mcp-revoked"]
    second_pending = await next_event(second_queue, "plan_pending")
    second_plan = second_pending["plan"]
    assert tools.remove_external("server-one") == ["mcp_example_remote_1234567890"]
    runtime.review_plan(second_plan["id"], second_plan["digest"], True)
    second_result = await asyncio.wait_for(second_task, timeout=2)
    assert second_result["status"] == "failed"
    assert external_executed == [({"query": "original"}, "a" * 64)]
    assert len(adapter.calls) == 3  # No final provider call after stale authorization fails.
    assert db.query_one("SELECT status FROM runs WHERE id = 'run-mcp-revoked'")["status"] == "failed"


@pytest.mark.asyncio
async def test_reasoning_is_removed_before_agent_storage_and_events(tmp_path, monkeypatch) -> None:
    runtime, db, _tools, _sequence, _executed, session_id = isolated_runtime(
        tmp_path, monkeypatch, []
    )
    config = ProviderConfig(
        id="reasoning-provider",
        name="Reasoning provider",
        kind="openai_compatible",
        base_url="https://provider.invalid/v1",
        model="reasoning-model",
        local_only=True,
    )

    def reply(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "choices": [{"message": {
                "role": "assistant",
                "content": "<think>private plan</think>\nParis is the capital.",
            }}],
        }, request=request)

    adapter = adapter_for(config, httpx.MockTransport(reply))
    monkeypatch.setattr(runtime, "_resolve_provider", lambda provider_id: (
        config,
        adapter,
        {"id": config.id, "name": config.name, "kind": config.kind, "model": config.model, "local_only": True, "demo": False},
    ))
    events: list[dict] = []

    async def emit(event):
        events.append(event)

    result = await runtime.run(session_id, "What is the capital of France?", emit, run_id="run-reasoning")
    assert result["content"] == "Paris is the capital."
    stored = db.query_one(
        "SELECT content FROM messages WHERE session_id = ? AND role = 'assistant'",
        (session_id,),
    )
    assert stored["content"] == "Paris is the capital."
    assert "private plan" not in json.dumps(events)
    assert "<think>" not in json.dumps(events)


@pytest.mark.asyncio
async def test_provider_error_sanitization_is_the_error_that_propagates(tmp_path, monkeypatch) -> None:
    secret = "vault-secret-that-must-not-propagate"
    cookie = "abc123def456"
    runtime, db, _tools, _adapter, _executed, session_id = isolated_runtime(
        tmp_path,
        monkeypatch,
        [ProviderError(f"Authorization: Bearer {secret}; sessionid={cookie}")],
    )
    config, _adapter, _info = runtime._resolve_provider(None)
    assert config is not None
    config.api_key = secret
    events: list[dict] = []

    async def emit(event):
        events.append(event)

    result = await runtime.run(session_id, "Test the provider", emit, run_id="run-safe-error")
    assert result["status"] == "failed"
    assert secret not in result["error"] and cookie not in result["error"]
    assert secret not in json.dumps(events) and cookie not in json.dumps(events)
    stored = db.query_one(
        "SELECT content FROM messages WHERE session_id = ? AND role = 'assistant'",
        (session_id,),
    )
    assert secret not in stored["content"] and cookie not in stored["content"]
    run = db.query_one("SELECT error FROM runs WHERE id = 'run-safe-error'")
    assert secret not in run["error"] and cookie not in run["error"]
