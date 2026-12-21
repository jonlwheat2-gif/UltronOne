from __future__ import annotations

import json
import re
import sqlite3
import uuid
from typing import Any, Callable

from .config import SAFE_SKILL_TOOLS
from .database import Database, utc_now

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,48}$")
MAX_VERSIONS_PER_LINEAGE = 50


class ProposalConflictError(ValueError):
    """The proposal changed after the client read it."""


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
    if any(not isinstance(tool, str) for tool in allowed_tools):
        raise ValueError("Allowed tools must contain only strings.")
    allowed_tools = list(dict.fromkeys(tool.strip() for tool in allowed_tools))
    unsafe = set(allowed_tools) - SAFE_SKILL_TOOLS
    if unsafe:
        raise ValueError(f"Tools not allowed in generated skills: {', '.join(sorted(unsafe))}")
    return {
        "name": name,
        "description": description,
        "instructions": instructions,
        "allowed_tools": allowed_tools,
    }


def _expected_version(value: Any, field: str = "expected_version") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field} must be a positive integer.")
    return value


class ProposalStore:
    """Append-only, user-reviewed declarative skill versions.

    A revision never changes the live registry row. Approving a revision
    supersedes the previous active row in the same lineage and then binds the
    registry to the new proposal ID. Restoring an old version therefore creates
    another pending revision; it never bypasses review.
    """

    def __init__(
        self,
        db: Database,
        on_activate: Callable[[dict[str, Any]], None] | None = None,
        on_deactivate: Callable[[str, str | None], None] | None = None,
    ) -> None:
        self.db = db
        self.on_activate = on_activate
        self.on_deactivate = on_deactivate

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        try:
            tools = json.loads(row["allowed_tools"])
        except (json.JSONDecodeError, TypeError):
            tools = []
        if not isinstance(tools, list):
            tools = []
        keys = set(row.keys())
        lineage_id = row["lineage_id"] if "lineage_id" in keys else None
        return {
            "id": row["id"],
            "lineage_id": lineage_id or row["id"],
            "name": row["name"],
            "description": row["description"],
            "instructions": row["instructions"],
            "allowed_tools": tools,
            "status": row["status"],
            "source": row["source"],
            "version": row["version"],
            "supersedes_id": row["supersedes_id"] if "supersedes_id" in keys else None,
            "superseded_by_id": row["superseded_by_id"] if "superseded_by_id" in keys else None,
            "created_at": row["created_at"],
            "reviewed_at": row["reviewed_at"],
        }

    @staticmethod
    def _lineage_sql() -> str:
        # Startup migrates every legacy row to its own lineage. COALESCE also
        # fails closed to row identity if an old/null value is encountered.
        return "COALESCE(lineage_id, id)"

    def create(
        self,
        name: str,
        description: str,
        instructions: str,
        allowed_tools: list[str],
        source: str = "manual",
    ) -> dict[str, Any]:
        clean = validate_proposal(name, description, instructions, allowed_tools)
        proposal_id = uuid.uuid4().hex
        now = utc_now()
        with self.db.transaction() as conn:
            duplicate = conn.execute(
                "SELECT id FROM proposals WHERE name = ? AND status IN ('pending', 'active')",
                (clean["name"],),
            ).fetchone()
            if duplicate:
                raise ValueError(f"A pending proposal or active skill named '{clean['name']}' already exists.")
            conn.execute(
                "INSERT INTO proposals("
                "id, lineage_id, name, description, instructions, allowed_tools, status, source, "
                "version, supersedes_id, superseded_by_id, created_at, reviewed_at"
                ") VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, 1, NULL, NULL, ?, NULL)",
                (
                    proposal_id,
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
        rows = self.db.query("SELECT * FROM proposals ORDER BY created_at DESC, rowid DESC LIMIT 200")
        return [self._row(row) for row in rows]

    def active(self) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT * FROM proposals WHERE status = 'active' ORDER BY name")
        return [self._row(row) for row in rows]

    def revise(
        self,
        proposal_id: str,
        *,
        expected_version: int,
        expected_head_version: int,
        name: str | None = None,
        description: str | None = None,
        instructions: str | None = None,
        allowed_tools: list[str] | None = None,
        source: str = "manual",
    ) -> dict[str, Any]:
        """Create a pending successor, optionally copying an older version.

        ``expected_head_version`` protects the whole lineage, while
        ``expected_version`` protects the row the user inspected. Omitting all
        editable fields is the explicit restore-old-version operation.
        """
        expected_version = _expected_version(expected_version)
        expected_head_version = _expected_version(expected_head_version, "expected_head_version")
        new_id = uuid.uuid4().hex
        now = utc_now()
        with self.db.transaction() as conn:
            base_row = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
            if not base_row:
                raise ValueError("Proposal not found.")
            base = self._row(base_row)
            if base["version"] != expected_version:
                raise ProposalConflictError("This proposal changed after you opened it. Reload and review the latest version.")
            lineage_id = base["lineage_id"]
            lineage_sql = self._lineage_sql()
            rows = list(conn.execute(
                f"SELECT * FROM proposals WHERE {lineage_sql} = ? ORDER BY version",
                (lineage_id,),
            ).fetchall())
            if not rows:
                raise ValueError("Proposal lineage not found.")
            head_version = max(int(row["version"]) for row in rows)
            if head_version != expected_head_version:
                raise ProposalConflictError("A newer skill revision exists. Reload the history before creating another revision.")
            if head_version >= MAX_VERSIONS_PER_LINEAGE:
                raise ValueError(f"A skill lineage is limited to {MAX_VERSIONS_PER_LINEAGE} retained versions.")
            pending = [row for row in rows if row["status"] == "pending"]
            if pending and any(row["id"] != proposal_id for row in pending):
                raise ProposalConflictError("This skill already has a pending revision. Review or archive it first.")
            active = [row for row in rows if row["status"] == "active"]
            if len(active) > 1:
                raise ValueError("Skill lineage has more than one active row; repair it before editing.")

            requested_name = base["name"] if name is None else name
            clean = validate_proposal(
                requested_name,
                base["description"] if description is None else description,
                base["instructions"] if instructions is None else instructions,
                base["allowed_tools"] if allowed_tools is None else allowed_tools,
            )
            if clean["name"] != base["name"]:
                raise ValueError("Skill names are immutable across revisions; create a new proposal instead.")
            conflict = conn.execute(
                f"SELECT id FROM proposals WHERE name = ? AND status IN ('pending', 'active') "
                f"AND {lineage_sql} <> ?",
                (clean["name"], lineage_id),
            ).fetchone()
            if conflict:
                raise ValueError(f"A pending proposal or active skill named '{clean['name']}' already exists.")
            head_row = max(rows, key=lambda row: int(row["version"]))
            head = self._row(head_row)
            if all(clean[key] == head[key] for key in ("name", "description", "instructions", "allowed_tools")):
                raise ValueError("The revision matches the latest version; change something or choose an older version to restore.")

            # If an active version exists it remains live until the new row is
            # approved. A replaced pending draft is inert and can be marked
            # superseded immediately.
            predecessor = active[0] if active else base_row
            conn.execute(
                "INSERT INTO proposals("
                "id, lineage_id, name, description, instructions, allowed_tools, status, source, "
                "version, supersedes_id, superseded_by_id, created_at, reviewed_at"
                ") VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, NULL, ?, NULL)",
                (
                    new_id,
                    lineage_id,
                    clean["name"],
                    clean["description"],
                    clean["instructions"],
                    json.dumps(clean["allowed_tools"]),
                    "agent" if source == "agent" else "manual",
                    head_version + 1,
                    predecessor["id"],
                    now,
                ),
            )
            if base["status"] == "pending":
                conn.execute(
                    "UPDATE proposals SET status = 'superseded', superseded_by_id = ? "
                    "WHERE id = ? AND status = 'pending'",
                    (new_id, proposal_id),
                )
        return self.get(new_id)  # type: ignore[return-value]

    def review(
        self,
        proposal_id: str,
        approve: bool,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        if expected_version is not None:
            expected_version = _expected_version(expected_version)
        now = utc_now()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
            if not row:
                raise ValueError("Proposal not found.")
            proposal = self._row(row)
            if expected_version is not None and proposal["version"] != expected_version:
                raise ProposalConflictError("This proposal changed after you opened it. Reload and review the latest version.")
            if proposal["status"] != "pending":
                raise ValueError("Only pending proposals can be reviewed.")
            clean = validate_proposal(
                proposal["name"],
                proposal["description"],
                proposal["instructions"],
                proposal["allowed_tools"],
            )
            lineage_id = proposal["lineage_id"]
            lineage_sql = self._lineage_sql()
            if approve:
                # Re-check both the allowlist and name exposure at the trust
                # boundary. Database content is never assumed safe.
                conflict = conn.execute(
                    f"SELECT id FROM proposals WHERE name = ? AND status IN ('pending', 'active') "
                    f"AND id <> ? AND {lineage_sql} <> ?",
                    (clean["name"], proposal_id, lineage_id),
                ).fetchone()
                if conflict:
                    raise ValueError(f"A pending proposal or active skill named '{clean['name']}' already exists.")
                other_pending = conn.execute(
                    f"SELECT id FROM proposals WHERE {lineage_sql} = ? AND status = 'pending' AND id <> ?",
                    (lineage_id, proposal_id),
                ).fetchone()
                if other_pending:
                    raise ProposalConflictError("Another revision in this lineage is still pending. Reload and review that revision.")
                # The old row stays active during validation. Only this atomic
                # transaction supersedes it; the registry callback follows.
                conn.execute(
                    f"UPDATE proposals SET status = 'superseded', superseded_by_id = ? "
                    f"WHERE {lineage_sql} = ? AND status = 'active'",
                    (proposal_id, lineage_id),
                )
                if proposal["supersedes_id"]:
                    conn.execute(
                        "UPDATE proposals SET status = 'superseded', superseded_by_id = ? "
                        "WHERE id = ? AND status IN ('pending', 'active')",
                        (proposal_id, proposal["supersedes_id"]),
                    )
                conn.execute(
                    "UPDATE proposals SET status = 'active', reviewed_at = ?, "
                    "name = ?, description = ?, instructions = ?, allowed_tools = ? "
                    "WHERE id = ? AND status = 'pending'",
                    (
                        now,
                        clean["name"],
                        clean["description"],
                        clean["instructions"],
                        json.dumps(clean["allowed_tools"]),
                        proposal_id,
                    ),
                )
            else:
                conn.execute(
                    "UPDATE proposals SET status = 'rejected', reviewed_at = ? WHERE id = ? AND status = 'pending'",
                    (now, proposal_id),
                )
        updated = self.get(proposal_id)
        assert updated is not None
        if approve and self.on_activate:
            # Same-name activation replaces the old dynamic definition and its
            # proposal binding. If this callback fails, execution still fails
            # closed because the old database row is no longer active.
            self.on_activate(updated)
        return updated

    def archive(self, proposal_id: str, expected_version: int | None = None) -> dict[str, Any]:
        if expected_version is not None:
            expected_version = _expected_version(expected_version)
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
            if not row:
                raise ValueError("Proposal not found.")
            proposal = self._row(row)
            if expected_version is not None and proposal["version"] != expected_version:
                raise ProposalConflictError("This proposal changed after you opened it. Reload and review the latest version.")
            if proposal["status"] not in {"pending", "active", "rejected"}:
                raise ValueError("Only pending, active, or rejected proposals can be archived.")
            conn.execute(
                "UPDATE proposals SET status = 'archived', reviewed_at = ? WHERE id = ?",
                (utc_now(), proposal_id),
            )
        updated = self.get(proposal_id)
        assert updated is not None
        if proposal["status"] == "active" and self.on_deactivate:
            self.on_deactivate(proposal["name"], proposal["id"])
        return updated

    def counts(self) -> dict[str, int]:
        rows = self.db.query("SELECT status, COUNT(*) AS count FROM proposals GROUP BY status")
        counts = {row["status"]: row["count"] for row in rows}
        return {
            "pending": counts.get("pending", 0),
            "active": counts.get("active", 0),
            "rejected": counts.get("rejected", 0),
            "archived": counts.get("archived", 0),
            "superseded": counts.get("superseded", 0),
        }
