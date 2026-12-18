from __future__ import annotations

import json
import re
import sqlite3
import uuid
from typing import Any, Callable

from .config import SAFE_SKILL_TOOLS
from .database import Database, utc_now

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,48}$")


def normalize_skill_name(value: str) -> str:
    name = re.sub(r"[^a-z0-9_]+", "_", (value or "").strip().lower())
    name = re.sub(r"_+", "_", name).strip("_")
    if name and name[0].isdigit():
        name = f"skill_{name}"
    return name[:49].rstrip("_")


def validate_proposal(
    name: str,
    description: str,
    instructions: str,
    allowed_tools: list[str],
) -> dict[str, Any]:
    name = normalize_skill_name(name)
    description = (description or "").strip()
    instructions = (instructions or "").strip()
    if not NAME_RE.match(name):
        raise ValueError("Skill name must be 3–49 characters: lowercase letters, numbers, and underscores.")
    if not 10 <= len(description) <= 600:
        raise ValueError("Description must be between 10 and 600 characters.")
    if not 20 <= len(instructions) <= 12_000:
        raise ValueError("Instructions must be between 20 and 12,000 characters.")
    if not isinstance(allowed_tools, list) or len(allowed_tools) > 8:
        raise ValueError("Allowed tools must be a list of at most eight tools.")
    allowed_tools = list(dict.fromkeys(str(tool) for tool in allowed_tools))
    unsafe = set(allowed_tools) - SAFE_SKILL_TOOLS
    if unsafe:
        raise ValueError(f"Tools not allowed in generated skills: {', '.join(sorted(unsafe))}")
    return {
        "name": name,
        "description": description,
        "instructions": instructions,
        "allowed_tools": allowed_tools,
    }


class ProposalStore:
    def __init__(
        self,
        db: Database,
        on_activate: Callable[[dict[str, Any]], None] | None = None,
        on_deactivate: Callable[[str], None] | None = None,
    ) -> None:
        self.db = db
        self.on_activate = on_activate
        self.on_deactivate = on_deactivate

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        try:
            tools = json.loads(row["allowed_tools"])
        except json.JSONDecodeError:
            tools = []
        return {
            "id": row["id"],
            "name": row["name"],
            "description": row["description"],
            "instructions": row["instructions"],
            "allowed_tools": tools,
            "status": row["status"],
            "source": row["source"],
            "version": row["version"],
            "created_at": row["created_at"],
            "reviewed_at": row["reviewed_at"],
        }

    def create(
        self,
        name: str,
        description: str,
        instructions: str,
        allowed_tools: list[str],
        source: str = "manual",
    ) -> dict[str, Any]:
        clean = validate_proposal(name, description, instructions, allowed_tools)
        duplicate = self.db.query_one(
            "SELECT id FROM proposals WHERE name = ? AND status IN ('pending', 'active')",
            (clean["name"],),
        )
        if duplicate:
            raise ValueError(f"A pending proposal or active skill named '{clean['name']}' already exists.")
        proposal_id = uuid.uuid4().hex
        now = utc_now()
        self.db.execute(
            "INSERT INTO proposals(id, name, description, instructions, allowed_tools, status, source, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)",
            (
                proposal_id,
                clean["name"],
                clean["description"],
                clean["instructions"],
                json.dumps(clean["allowed_tools"]),
                "agent" if source == "agent" else "manual",
                now,
            ),
        )
        return self.get(proposal_id)  # type: ignore[return-value]

    def get(self, proposal_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM proposals WHERE id = ?", (proposal_id,))
        return self._row(row) if row else None

    def list(self) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT * FROM proposals ORDER BY created_at DESC LIMIT 200")
        return [self._row(row) for row in rows]

    def active(self) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT * FROM proposals WHERE status = 'active' ORDER BY name")
        return [self._row(row) for row in rows]

    def review(self, proposal_id: str, approve: bool) -> dict[str, Any]:
        proposal = self.get(proposal_id)
        if not proposal:
            raise ValueError("Proposal not found.")
        if proposal["status"] != "pending":
            raise ValueError("Only pending proposals can be reviewed.")
        if approve:
            # Re-validate at the trust boundary; database content is not assumed safe.
            clean = validate_proposal(
                proposal["name"],
                proposal["description"],
                proposal["instructions"],
                proposal["allowed_tools"],
            )
            proposal.update(clean)
        status = "active" if approve else "rejected"
        self.db.execute(
            "UPDATE proposals SET status = ?, reviewed_at = ? WHERE id = ?",
            (status, utc_now(), proposal_id),
        )
        updated = self.get(proposal_id)
        assert updated is not None
        if approve and self.on_activate:
            self.on_activate(updated)
        return updated

    def archive(self, proposal_id: str) -> dict[str, Any]:
        proposal = self.get(proposal_id)
        if not proposal:
            raise ValueError("Proposal not found.")
        self.db.execute(
            "UPDATE proposals SET status = 'archived', reviewed_at = ? WHERE id = ?",
            (utc_now(), proposal_id),
        )
        if proposal["status"] == "active" and self.on_deactivate:
            self.on_deactivate(proposal["name"])
        updated = self.get(proposal_id)
        assert updated is not None
        return updated

    def counts(self) -> dict[str, int]:
        rows = self.db.query("SELECT status, COUNT(*) AS count FROM proposals GROUP BY status")
        counts = {row["status"]: row["count"] for row in rows}
        return {
            "pending": counts.get("pending", 0),
            "active": counts.get("active", 0),
            "rejected": counts.get("rejected", 0),
            "archived": counts.get("archived", 0),
        }
