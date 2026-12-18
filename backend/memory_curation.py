"""Local, review-gated memory learning and graph curation.

The organizer uses deterministic lexical observations only. It never calls a
provider, grants trust, deletes memories, or applies its own suggestions.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import sqlite3
import uuid
from typing import Any

from .database import Database, utc_now
from .memory import MemoryStore, normalize_memory_content, tokenize

KIND_TARGET_COUNTS = {"link": 2, "deduplicate": 2, "forget": 1, "conflict": 2}
APPLY_CONFIRMATION = "APPLY MEMORY CHANGE"
DISMISS_CONFIRMATION = "DISMISS MEMORY CHANGE"
MAX_PENDING_CURATION = 200


def curation_revision(kind: str, targets: list[sqlite3.Row]) -> str:
    """Bind an action to ordered targets, exact content, trust, and feedback."""
    payload = {
        "format": 1,
        "kind": kind,
        "targets": [
            {
                "id": row["id"],
                "content": row["content"],
                "trust": str(row["trust"]).strip().lower(),
                "reinforcement": float(row["reinforcement"]),
                "feedback_signal": str(row["feedback_signal"] or ""),
            }
            for row in targets
        ],
    }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _normalized(content: str) -> str:
    return normalize_memory_content(content)


_CONFLICT_CUES = {
    "preference": (
        re.compile(r"\b(?:(?:do\s+not|don't|never)\s+(?:prefer|like|enjoy|want)|dislike|hate|disprefer)\b", re.IGNORECASE),
        re.compile(r"\b(?:prefer|like|enjoy|want)\b", re.IGNORECASE),
    ),
    "frequency": (
        re.compile(r"\bnever\b", re.IGNORECASE),
        re.compile(r"\balways\b", re.IGNORECASE),
    ),
}
_CONFLICT_TOPIC_WORDS = {
    "always", "never", "prefer", "prefers", "preferred", "like", "liked", "dislike",
    "hate", "enjoy", "want", "disprefer", "don", "do",
}


def _conflict_polarity(content: str) -> dict[str, str] | None:
    """Return only simple, single-polarity cues; mixed text is not classified."""
    normalized = _normalized(content)
    result: dict[str, str] = {}
    for group, (negative, positive) in _CONFLICT_CUES.items():
        has_negative = bool(negative.search(normalized))
        # Mask negative phrases so "do not like" is not also read as "like".
        has_positive = bool(positive.search(negative.sub(" ", normalized)))
        if has_negative and has_positive:
            return None
        if has_negative:
            result[group] = "negative"
        elif has_positive:
            result[group] = "positive"
    return result


def _conflict_observation(left: str, right: str) -> tuple[str, float, float] | None:
    left_polarity = _conflict_polarity(left)
    right_polarity = _conflict_polarity(right)
    if left_polarity is None or right_polarity is None:
        return None
    opposing = [
        group for group in left_polarity.keys() & right_polarity.keys()
        if left_polarity[group] != right_polarity[group]
    ]
    if not opposing:
        return None
    left_topics = set(tokenize(left)) - _CONFLICT_TOPIC_WORDS
    right_topics = set(tokenize(right)) - _CONFLICT_TOPIC_WORDS
    shared = len(left_topics & right_topics)
    if shared < 2:
        return None
    union = len(left_topics | right_topics)
    containment = shared / max(1, min(len(left_topics), len(right_topics)))
    if containment < 0.75:
        return None
    return opposing[0], shared / max(1, union), containment


class MemoryCurator:
    def __init__(self, db: Database, memory: MemoryStore) -> None:
        self.db = db
        self.memory = memory

    @staticmethod
    def _targets(conn: sqlite3.Connection, proposal_id: str) -> list[sqlite3.Row]:
        return list(conn.execute(
            "SELECT m.* FROM memory_proposal_targets t "
            "JOIN memories m ON m.id = t.memory_id "
            "WHERE t.proposal_id = ? ORDER BY t.position",
            (proposal_id,),
        ).fetchall())

    def _serialize(self, row: sqlite3.Row, targets: list[sqlite3.Row]) -> dict[str, Any]:
        actual = curation_revision(row["kind"], targets) if len(targets) == row["target_count"] else ""
        expected = str(row["revision"])
        return {
            "id": row["id"],
            "kind": row["kind"],
            "status": row["status"],
            "reason": row["reason"],
            "weight": float(row["weight"]),
            "revision": expected,
            "current_revision": actual,
            "stale": row["status"] == "pending" and not hmac.compare_digest(actual, expected),
            "created_at": row["created_at"],
            "reviewed_at": row["reviewed_at"],
            "targets": [
                {
                    "id": target["id"],
                    "content": target["content"],
                    "source": target["source"],
                    "trust": target["trust"],
                    "reinforcement": float(target["reinforcement"]),
                    "feedback_signal": str(target["feedback_signal"] or ""),
                }
                for target in targets
            ],
        }

    def get(self, proposal_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM memory_proposals WHERE id = ?", (proposal_id,))
        if row is None:
            return None
        with self.db.connect() as conn:
            targets = self._targets(conn, proposal_id)
        return self._serialize(row, targets)

    def list(self, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 200))
        rows = self.db.query(
            "SELECT * FROM memory_proposals ORDER BY "
            "CASE status WHEN 'pending' THEN 0 ELSE 1 END, created_at DESC LIMIT ?",
            (limit,),
        )
        result = []
        with self.db.connect() as conn:
            for row in rows:
                result.append(self._serialize(row, self._targets(conn, row["id"])))
        return result

    def _create(
        self,
        conn: sqlite3.Connection,
        kind: str,
        targets: list[sqlite3.Row],
        reason: str,
        weight: float = 1.0,
    ) -> str | None:
        expected_count = KIND_TARGET_COUNTS[kind]
        if len(targets) != expected_count or len({row["id"] for row in targets}) != expected_count:
            raise ValueError(f"{kind} requires {expected_count} distinct memory targets.")
        revision = curation_revision(kind, targets)
        duplicate = conn.execute(
            "SELECT id FROM memory_proposals WHERE status = 'pending' AND revision = ?",
            (revision,),
        ).fetchone()
        if duplicate:
            return None
        pending = conn.execute(
            "SELECT COUNT(*) FROM memory_proposals WHERE status = 'pending'"
        ).fetchone()[0]
        if pending >= MAX_PENDING_CURATION:
            return None
        proposal_id = uuid.uuid4().hex
        now = utc_now()
        conn.execute(
            "INSERT INTO memory_proposals("
            "id, kind, status, reason, revision, target_count, weight, created_at"
            ") VALUES (?, ?, 'pending', ?, ?, ?, ?, ?)",
            (
                proposal_id, kind, reason[:1000], revision, expected_count,
                max(0.0, min(1.0, weight)), now,
            ),
        )
        conn.executemany(
            "INSERT INTO memory_proposal_targets(proposal_id, memory_id, position) VALUES (?, ?, ?)",
            [(proposal_id, row["id"], position) for position, row in enumerate(targets)],
        )
        return proposal_id

    def organize(self, limit: int = 20) -> list[dict[str, Any]]:
        """Create bounded local suggestions; never apply them automatically."""
        limit = max(1, min(limit, 50))
        created: list[str] = []
        with self.db.transaction() as conn:
            rows = list(conn.execute(
                "SELECT * FROM memories WHERE source NOT LIKE 'doc:%' "
                "AND trust IN ('trusted', 'auto') ORDER BY created_at DESC LIMIT 250"
            ).fetchall())
            approved = {
                tuple(sorted((row["source_id"], row["target_id"])))
                for row in conn.execute(
                    "SELECT source_id, target_id FROM memory_edges "
                    "WHERE relation IN ('related', 'conflicts_with')"
                ).fetchall()
            }
            groups: dict[str, list[sqlite3.Row]] = {}
            for row in rows:
                groups.setdefault(_normalized(row["content"]), []).append(row)
            for group in groups.values():
                if len(group) < 2:
                    continue
                ordered = sorted(
                    group,
                    key=lambda row: (
                        row["trust"] == "trusted",
                        float(row["reinforcement"]),
                        row["updated_at"],
                    ),
                    reverse=True,
                )
                keep = ordered[0]
                for duplicate in ordered[1:]:
                    proposal_id = self._create(
                        conn, "deduplicate", [keep, duplicate],
                        "Exact normalized duplicate. The kept row was selected by trust, feedback, and recency; no text was merged.",
                    )
                    if proposal_id:
                        created.append(proposal_id)
                    if len(created) >= limit:
                        break
                if len(created) >= limit:
                    break

            entries = [
                (row, set(tokenize(f"{row['content']} {row['tags']}")))
                for row in rows
            ]
            stop = len(created) >= limit
            for index, (left, left_tokens) in enumerate(entries):
                if stop:
                    break
                if len(left_tokens) < 3:
                    continue
                for right, right_tokens in entries[index + 1:]:
                    if len(right_tokens) < 3 or _normalized(left["content"]) == _normalized(right["content"]):
                        continue
                    pair = tuple(sorted((left["id"], right["id"])))
                    if pair in approved:
                        continue
                    conflict = _conflict_observation(left["content"], right["content"])
                    if conflict:
                        group, conflict_jaccard, conflict_containment = conflict
                        ordered = sorted(
                            (left, right),
                            key=lambda row: (
                                row["trust"] == "trusted",
                                float(row["reinforcement"]),
                                row["updated_at"],
                            ),
                            reverse=True,
                        )
                        proposal_id = self._create(
                            conn, "conflict", ordered,
                            f"Possible {group} contradiction with shared-topic Jaccard {conflict_jaccard:.2f} "
                            f"and containment {conflict_containment:.2f}. This narrow cue match is not verified semantics. "
                            "Approval keeps the first target and quarantines the second; dismissal changes nothing.",
                            conflict_jaccard,
                        )
                        if proposal_id:
                            created.append(proposal_id)
                        if len(created) >= limit:
                            stop = True
                            break
                        continue
                    shared = len(left_tokens & right_tokens)
                    if not shared:
                        continue
                    union = len(left_tokens | right_tokens)
                    jaccard = shared / max(1, union)
                    containment = shared / max(1, min(len(left_tokens), len(right_tokens)))
                    if jaccard < 0.34 or containment < 0.75:
                        continue
                    proposal_id = self._create(
                        conn, "link", [left, right],
                        f"Local lexical overlap: Jaccard {jaccard:.2f}, containment {containment:.2f}. This is a candidate relationship, not verified semantics.",
                        jaccard,
                    )
                    if proposal_id:
                        created.append(proposal_id)
                    if len(created) >= limit:
                        stop = True
                        break
        return [item for proposal_id in created if (item := self.get(proposal_id)) is not None]

    def feedback(
        self, memory_id: str, signal: str, expected_content: str
    ) -> dict[str, Any] | None:
        """Record idempotent user feedback and optionally suggest forgetting."""
        if signal not in {"helpful", "not_helpful"}:
            raise ValueError("Feedback must be helpful or not_helpful.")
        proposal_id: str | None = None
        changed = False
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
            if row is None:
                return None
            if row["content"] != expected_content:
                raise ValueError("Memory content changed after it was displayed. Reload and try again.")
            previous = str(row["feedback_signal"] or "")
            if previous == signal:
                return {
                    "memory": self.memory._row(row),
                    "proposal": None,
                    "changed": False,
                }
            # A current, explicit signal is easier to understand and audit than
            # repeat-click farming. Identical signals were returned above.
            reinforcement = 1.0 if signal == "helpful" else -2.0
            now = utc_now()
            conn.execute(
                "UPDATE memories SET reinforcement = ?, feedback_count = feedback_count + 1, "
                "feedback_signal = ?, last_feedback_at = ?, updated_at = ? WHERE id = ?",
                (reinforcement, signal, now, now, memory_id),
            )
            changed = True
            updated = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
            assert updated is not None
            if reinforcement <= -2 and signal == "not_helpful":
                proposal_id = self._create(
                    conn, "forget", [updated],
                    f"Negative feedback lowered the bounded ranking to {reinforcement:.1f}. Review before quarantining; nothing was deleted or hidden automatically.",
                )
            result_memory = self.memory._row(updated)
        proposal = self.get(proposal_id) if proposal_id else None
        return {"memory": result_memory, "proposal": proposal, "changed": changed}

    def review(
        self,
        proposal_id: str,
        approve: bool,
        expected_revision: str,
        confirmation: str,
    ) -> dict[str, Any] | None:
        required = APPLY_CONFIRMATION if approve else DISMISS_CONFIRMATION
        if confirmation != required:
            raise ValueError(f"Type {required} exactly to confirm this curation review.")
        if not re.fullmatch(r"[0-9a-f]{64}", expected_revision or ""):
            raise ValueError("Memory curation revision is invalid.")
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM memory_proposals WHERE id = ?", (proposal_id,)
            ).fetchone()
            if row is None:
                return None
            if row["status"] != "pending":
                raise ValueError("Only pending memory curation proposals can be reviewed.")
            if not hmac.compare_digest(str(row["revision"]), expected_revision):
                raise ValueError("Memory curation proposal changed. Reload and review again.")
            targets = self._targets(conn, proposal_id)
            actual = curation_revision(row["kind"], targets) if len(targets) == row["target_count"] else ""
            if approve and not hmac.compare_digest(actual, expected_revision):
                raise ValueError("Memory targets changed after they were displayed. Reload and review again.")
            now = utc_now()
            if approve and row["kind"] == "link":
                left, right = targets
                conn.execute(
                    "DELETE FROM memory_edges WHERE relation = 'lexical_candidate' "
                    "AND ((source_id = ? AND target_id = ?) OR (source_id = ? AND target_id = ?))",
                    (left["id"], right["id"], right["id"], left["id"]),
                )
                conn.execute(
                    "INSERT INTO memory_edges(source_id, target_id, relation, weight, created_at) "
                    "VALUES (?, ?, 'related', ?, ?) "
                    "ON CONFLICT(source_id, target_id, relation) DO UPDATE SET weight = excluded.weight",
                    (left["id"], right["id"], float(row["weight"]), now),
                )
            elif approve and row["kind"] in {"deduplicate", "conflict"}:
                keep, duplicate = targets
                is_conflict = row["kind"] == "conflict"
                conn.execute(
                    "UPDATE memories SET trust = 'untrusted', "
                    "trust_reason = ?, reviewed_at = ?, updated_at = ? WHERE id = ?",
                    (
                        "user_approved_conflict" if is_conflict else "user_approved_duplicate",
                        now, now, duplicate["id"],
                    ),
                )
                conn.execute(
                    "INSERT INTO memory_edges(source_id, target_id, relation, weight, created_at) "
                    "VALUES (?, ?, ?, 1.0, ?) "
                    "ON CONFLICT(source_id, target_id, relation) DO UPDATE SET weight = 1.0",
                    (
                        duplicate["id"], keep["id"],
                        "conflicts_with" if is_conflict else "duplicate_of", now,
                    ),
                )
            elif approve and row["kind"] == "forget":
                conn.execute(
                    "UPDATE memories SET trust = 'untrusted', "
                    "trust_reason = 'user_approved_forget', reviewed_at = ?, updated_at = ? WHERE id = ?",
                    (now, now, targets[0]["id"]),
                )
            conn.execute(
                "UPDATE memory_proposals SET status = ?, reviewed_at = ? WHERE id = ?",
                ("applied" if approve else "rejected", now, proposal_id),
            )
        return self.get(proposal_id)
