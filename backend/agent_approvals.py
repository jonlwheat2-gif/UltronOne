"""Process-local, expiring approval gates for model-proposed tool batches.

A pending plan is never durable authorization. Restarting the runtime discards it;
only the live run that created the plan can consume an approval.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import math
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

MAX_PENDING_PLANS = 16
MAX_RETAINED_PLANS = 64
MAX_PLAN_CALLS = 8
DEFAULT_PLAN_TTL_SECONDS = 300.0


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


class PlanApprovalError(RuntimeError):
    """Base class for safe, user-facing plan approval failures."""


class PlanNotFoundError(PlanApprovalError):
    pass


class PlanConflictError(PlanApprovalError):
    pass


class PlanDigestMismatchError(PlanApprovalError):
    pass


class PlanNotApprovedError(PlanApprovalError):
    def __init__(self, decision: str) -> None:
        self.decision = decision
        messages = {
            "rejected": "Tool plan rejected by you. The rejected batch was not executed.",
            "expired": "Tool plan approval expired. The expired batch was not executed; review a fresh plan.",
            "cancelled": "Tool plan cancelled before execution.",
        }
        super().__init__(messages.get(decision, "Tool plan was not approved; no call in this batch was executed."))


@dataclass(slots=True)
class PlanDecision:
    status: str
    plan: dict[str, Any]
    calls: list[dict[str, Any]]


@dataclass(slots=True)
class _PlanRecord:
    public: dict[str, Any]
    raw_calls: list[dict[str, Any]]
    event: asyncio.Event
    expires_monotonic: float


class PlanApprovalStore:
    """Bounded in-memory plans with digest-bound, one-shot decisions."""

    def __init__(self, ttl_seconds: float = DEFAULT_PLAN_TTL_SECONDS) -> None:
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, (int, float)):
            raise ValueError("Plan TTL must be a finite positive number.")
        if not math.isfinite(float(ttl_seconds)) or float(ttl_seconds) <= 0:
            raise ValueError("Plan TTL must be a finite positive number.")
        self.ttl_seconds = float(ttl_seconds)
        self._plans: dict[str, _PlanRecord] = {}

    @staticmethod
    def call_digest(call: dict[str, Any]) -> str:
        return _digest({
            "id": call.get("id"),
            "name": call.get("name"),
            "arguments": call.get("arguments"),
        })

    def _refresh_locked(self, record: _PlanRecord) -> None:
        if record.public["status"] == "pending" and time.monotonic() >= record.expires_monotonic:
            record.public["status"] = "expired"
            record.public["decided_at"] = _now()
            record.event.set()

    def _public_locked(self, record: _PlanRecord) -> dict[str, Any]:
        self._refresh_locked(record)
        result = copy.deepcopy(record.public)
        remaining = max(0.0, record.expires_monotonic - time.monotonic())
        result["expires_in_seconds"] = int(math.ceil(remaining)) if result["status"] == "pending" else 0
        return result

    def _prune_locked(self) -> None:
        for record in self._plans.values():
            self._refresh_locked(record)
        while len(self._plans) >= MAX_RETAINED_PLANS:
            oldest_decided = next(
                (
                    plan_id
                    for plan_id, record in self._plans.items()
                    if record.public["status"] != "pending"
                ),
                None,
            )
            if oldest_decided is None:
                break
            self._plans.pop(oldest_decided, None)

    def create(
        self,
        *,
        run_id: str,
        session_id: str,
        calls: list[dict[str, Any]],
        tool_details: dict[str, dict[str, Any]],
        allowed_tools: set[str] | None,
        skill_name: str | None,
        summary: str = "",
        review_reasons: list[str] | None = None,
    ) -> dict[str, Any]:
        if not 1 <= len(calls) <= MAX_PLAN_CALLS:
            raise PlanConflictError(f"A tool plan must contain 1–{MAX_PLAN_CALLS} calls.")
        self._prune_locked()
        pending = sum(record.public["status"] == "pending" for record in self._plans.values())
        if pending >= MAX_PENDING_PLANS:
            raise PlanConflictError("Too many tool plans are awaiting review. Decide or cancel an older plan first.")
        try:
            raw_calls = copy.deepcopy(calls)
            # Validate JSON finiteness/types before storing or displaying a plan.
            _canonical(raw_calls)
        except (TypeError, ValueError, OverflowError) as exc:
            raise PlanConflictError("Tool calls must contain finite JSON values.") from exc
        reasons = [str(item)[:200] for item in (review_reasons or [])][:16]
        digest_payload = {
            "version": 2,
            "kind": "ultron-tool-plan",
            "run_id": run_id,
            "session_id": session_id,
            "calls": raw_calls,
            "allowed_tools": sorted(allowed_tools) if allowed_tools is not None else None,
            "skill": skill_name,
            "review_reasons": reasons,
        }
        # Built-in plan digests remain byte-for-byte compatible. External tools
        # additively bind the exact server/tool policy revision that was shown.
        policy_bindings = [
            {
                "call_id": call.get("id"),
                "tool": call.get("name"),
                "policy_digest": (tool_details.get(str(call.get("name"))) or {}).get("policy_digest"),
            }
            for call in raw_calls
            if (tool_details.get(str(call.get("name"))) or {}).get("policy_digest")
        ]
        if policy_bindings:
            digest_payload["mcp_policy_bindings"] = policy_bindings
        plan_digest = _digest(digest_payload)
        plan_id = uuid.uuid4().hex
        now = _now()
        public_calls = []
        for call in raw_calls:
            name = str(call["name"])
            details = tool_details.get(name) or {}
            public_call = {
                **copy.deepcopy(call),
                "digest": self.call_digest(call),
                "category": details.get("category") or "unknown",
                "description": details.get("description") or "Tool metadata is unavailable; inspect the exact arguments.",
            }
            if details.get("policy_digest"):
                public_call.update({
                    "policy_digest": details["policy_digest"],
                    "egress": copy.deepcopy(details.get("egress") or {}),
                    "approval_required": True,
                })
            public_calls.append(public_call)
        public = {
            "id": plan_id,
            "run_id": run_id,
            "session_id": session_id,
            "status": "pending",
            "digest": plan_digest,
            "calls": public_calls,
            "call_count": len(public_calls),
            "summary": str(summary or "")[:4000],
            "review_reasons": reasons,
            "skill": skill_name,
            "allowed_tools": sorted(allowed_tools) if allowed_tools is not None else None,
            "created_at": now,
            "expires_at": datetime.fromtimestamp(
                time.time() + self.ttl_seconds,
                timezone.utc,
            ).isoformat(),
            "decided_at": None,
        }
        self._plans[plan_id] = _PlanRecord(
            public=public,
            raw_calls=raw_calls,
            event=asyncio.Event(),
            expires_monotonic=time.monotonic() + self.ttl_seconds,
        )
        return self._public_locked(self._plans[plan_id])

    def get(self, plan_id: str) -> dict[str, Any]:
        record = self._plans.get(plan_id)
        if not record:
            raise PlanNotFoundError("Tool plan not found. It may have expired or the runtime restarted.")
        return self._public_locked(record)

    def latest_for_run(self, run_id: str) -> dict[str, Any] | None:
        for record in reversed(list(self._plans.values())):
            if record.public["run_id"] == run_id:
                return self._public_locked(record)
        return None

    def list(self, session_id: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        records = reversed(list(self._plans.values()))
        items = []
        for record in records:
            public = self._public_locked(record)
            if session_id is not None and public["session_id"] != session_id:
                continue
            if status is not None and public["status"] != status:
                continue
            items.append(public)
            if len(items) >= 50:
                break
        return items

    def review(self, plan_id: str, plan_digest: str, approve: bool) -> dict[str, Any]:
        record = self._plans.get(plan_id)
        if not record:
            raise PlanNotFoundError("Tool plan not found. It may have expired or the runtime restarted.")
        self._refresh_locked(record)
        if record.public["status"] != "pending":
            raise PlanConflictError(f"Tool plan is already {record.public['status']}; no decision was changed.")
        if not secrets.compare_digest(str(record.public["digest"]), str(plan_digest)):
            raise PlanDigestMismatchError("Tool plan digest does not match. Review the latest exact plan before deciding.")
        record.public["status"] = "approved" if approve else "rejected"
        record.public["decided_at"] = _now()
        record.event.set()
        return self._public_locked(record)

    async def wait(self, plan_id: str, run_id: str) -> PlanDecision:
        record = self._plans.get(plan_id)
        if not record or record.public["run_id"] != run_id:
            raise PlanNotFoundError("Tool plan is not associated with this run.")
        self._refresh_locked(record)
        if record.public["status"] == "pending":
            remaining = max(0.0, record.expires_monotonic - time.monotonic())
            try:
                await asyncio.wait_for(record.event.wait(), timeout=remaining)
            except TimeoutError:
                self._refresh_locked(record)
                if record.public["status"] == "pending":
                    record.public["status"] = "expired"
                    record.public["decided_at"] = _now()
                    record.event.set()
        return PlanDecision(
            status=str(record.public["status"]),
            plan=self._public_locked(record),
            calls=copy.deepcopy(record.raw_calls),
        )

    def cancel_run(self, run_id: str) -> int:
        cancelled = 0
        for record in self._plans.values():
            if record.public["run_id"] != run_id:
                continue
            self._refresh_locked(record)
            if record.public["status"] == "pending":
                record.public["status"] = "cancelled"
                record.public["decided_at"] = _now()
                record.event.set()
                cancelled += 1
        return cancelled
