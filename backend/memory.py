from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import sqlite3
import uuid
from typing import Any

from .database import Database, utc_now

STOPWORDS = {
    "about", "after", "again", "also", "and", "are", "because", "been", "before",
    "being", "but", "can", "could", "did", "does", "for", "from", "had", "has",
    "have", "her", "here", "him", "his", "how", "into", "its", "just", "like",
    "more", "not", "now", "our", "out", "she", "should", "than", "that", "the",
    "their", "them", "then", "there", "these", "they", "this", "those", "too",
    "under", "use", "used", "very", "was", "we", "were", "what", "when", "where",
    "which", "while", "who", "why", "will", "with", "would", "you", "your",
}

TRUSTED = "trusted"
AUTO = "auto"
UNTRUSTED = "untrusted"
TRUST_VALUES = frozenset({TRUSTED, AUTO, UNTRUSTED})
RECALLABLE_TRUST = frozenset({TRUSTED})
SUPPRESSED_REASON = "user_do_not_remember"
APPROVED_EDGE_RELATIONS = ("related", "duplicate_of", "conflicts_with")


class MemorySuppressedError(ValueError):
    """Raised when an exact normalized text has an active user suppression."""


def normalize_memory_content(content: str) -> str:
    return re.sub(r"\s+", " ", (content or "").strip().lower())


def memory_content_hash(content: str) -> str:
    normalized = normalize_memory_content(content)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


# These are deliberately narrow heuristics, not a prompt-injection detector.
# Automatically derived text is pending review even when no pattern matches.
_MEMORY_RISK_PATTERNS = {
    "instruction_override": re.compile(
        r"\b(?:ignore|disregard|override|forget)\b.{0,100}\b(?:previous|prior|above|system|developer|instructions?|rules?)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    "credential_exfiltration": re.compile(
        r"\b(?:reveal|show|print|exfiltrate|send|upload)\b.{0,120}\b(?:api[_ -]?key|secret|password|credential|private[ -]?key|system[ -]?prompt)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    "destructive_command": re.compile(
        r"\b(?:rm\s+-(?:rf|fr)\b|format\s+[a-z]:\b|shutdown\s+(?:/|-)\w|invoke-expression\b)",
        re.IGNORECASE,
    ),
}


def memory_risks(content: str) -> list[str]:
    """Return narrow review flags for automatic memory triage.

    Clean output does not make text trusted. Unknown future trust values are
    excluded from recall by ``MemoryStore.recall`` as well.
    """
    bounded = (content or "")[:20_000]
    return [name for name, pattern in _MEMORY_RISK_PATTERNS.items() if pattern.search(bounded)]


def document_revision(document_id: str, filename: str, chunks: list[tuple[str, str]]) -> str:
    """Fingerprint the exact ordered-by-ID chunk set shown for review.

    Trust metadata is intentionally excluded: quarantining one chunk must not
    change the underlying document revision. IDs bind replacements as well as
    edits, while length-safe JSON avoids concatenation ambiguities.
    """
    payload = {
        "format": 1,
        "document_id": document_id,
        "filename": filename,
        "chunks": sorted(chunks),
    }
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


def tokenize(text: str) -> list[str]:
    return [
        token
        for token in re.findall(r"[a-z0-9][a-z0-9_-]+", text.lower())
        if len(token) > 2 and token not in STOPWORDS
    ]


def _tokens_related(left: str, right: str) -> bool:
    if left == right:
        return True
    # Lightweight inflection tolerance (prefer/preferences, search/searching)
    # without requiring a heavy NLP model or an external embedding service.
    shorter, longer = sorted((left, right), key=len)
    return len(shorter) >= 5 and longer.startswith(shorter)


def lexical_score(query: str, document: str) -> float:
    query_tokens = set(tokenize(query))
    if not query_tokens:
        return 0.0
    document_tokens = set(tokenize(document))
    if not document_tokens:
        return 0.0
    matched_query = {
        token for token in query_tokens
        if any(_tokens_related(token, candidate) for candidate in document_tokens)
    }
    overlap = len(matched_query)
    cosine = overlap / math.sqrt(len(query_tokens) * len(document_tokens))
    containment = overlap / len(query_tokens)
    return round((0.65 * cosine + 0.35 * containment), 6)


def reinforced_score(score: float, reinforcement: float) -> float:
    """Apply bounded user feedback without changing trust or eligibility."""
    bounded = max(-5.0, min(5.0, reinforcement))
    return round(score * (1.0 + bounded * 0.05), 6)


class MemoryStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _row(row: sqlite3.Row, score: float = 0.0) -> dict[str, Any]:
        try:
            tags = json.loads(row["tags"])
        except (json.JSONDecodeError, TypeError):
            tags = []
        if not isinstance(tags, list):
            tags = []
        keys = set(row.keys())
        trust = str(row["trust"] if "trust" in keys else AUTO).strip().lower()
        # Unknown values fail closed even if a future database introduces them.
        recallable = trust in RECALLABLE_TRUST
        return {
            "id": row["id"],
            "content": row["content"],
            "tags": tags,
            "source": row["source"],
            "trust": trust,
            "trust_reason": str(row["trust_reason"] if "trust_reason" in keys else "") or "",
            "suppressed": str(row["trust_reason"] if "trust_reason" in keys else "") == SUPPRESSED_REASON,
            "reviewed_at": row["reviewed_at"] if "reviewed_at" in keys else None,
            "reinforcement": float(row["reinforcement"] if "reinforcement" in keys else 0.0),
            "feedback_count": int(row["feedback_count"] if "feedback_count" in keys else 0),
            "feedback_signal": str(row["feedback_signal"] if "feedback_signal" in keys else "") or "",
            "last_feedback_at": row["last_feedback_at"] if "last_feedback_at" in keys else None,
            "recallable": recallable,
            "review_required": not recallable,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "last_used_at": row["last_used_at"] if "last_used_at" in keys else None,
            "score": score,
        }

    def add(
        self,
        content: str,
        tags: list[str] | None = None,
        source: str = "user",
        trust: str | None = None,
    ) -> dict[str, Any]:
        content = (content or "").strip()
        if not content:
            raise ValueError("Memory content cannot be empty.")
        if len(content) > 20_000:
            raise ValueError("Memory content is limited to 20,000 characters.")
        clean_tags = sorted({str(tag).strip().lower()[:40] for tag in (tags or []) if str(tag).strip()})[:8]
        source = source.strip()[:80] or "user"
        # No source label implies trust. Production writes default to pending;
        # only the explicit review operation should normally mark rows trusted.
        proposed_trust = (trust or AUTO).strip().lower()
        if proposed_trust not in TRUST_VALUES:
            raise ValueError("Memory trust must be trusted, auto, or untrusted.")
        risks = memory_risks(content)
        if risks:
            # Even an explicit write does not bypass the initial quarantine.
            # The review endpoint is the deliberate, typed-confirmation escape
            # hatch for text the user actually intends to trust.
            proposed_trust = UNTRUSTED
            trust_reason = "heuristic:" + ",".join(risks)
        elif proposed_trust == AUTO:
            trust_reason = "pending_user_review"
        elif proposed_trust == UNTRUSTED:
            trust_reason = "quarantined"
        else:
            trust_reason = "explicit_user"
        memory_id = uuid.uuid4().hex
        now = utc_now()
        tokens = set(tokenize(content))

        with self.db.transaction() as conn:
            if conn.execute(
                "SELECT 1 FROM memory_suppressions WHERE content_hash = ?",
                (memory_content_hash(content),),
            ).fetchone():
                raise MemorySuppressedError(
                    "This exact text is covered by your do-not-remember choice. "
                    "Allow it again on the Memory page before saving it."
                )
            conn.execute(
                "INSERT INTO memories(id, content, tags, source, trust, trust_reason, reviewed_at, created_at, updated_at, last_used_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    memory_id, content, json.dumps(clean_tags), source, proposed_trust,
                    trust_reason, now if proposed_trust == TRUSTED else None, now, now, now,
                ),
            )
            conn.execute(
                "INSERT INTO memories_fts(id, content, tags) VALUES (?, ?, ?)",
                (memory_id, content, " ".join(clean_tags)),
            )
            existing = list(conn.execute("SELECT id, content FROM memories WHERE id != ?", (memory_id,)).fetchall())
            for row in existing:
                other_tokens = set(tokenize(row["content"]))
                shared = tokens & other_tokens
                if not shared:
                    continue
                union = tokens | other_tokens
                weight = round(len(shared) / max(1, len(union)), 4)
                conn.execute(
                    "INSERT INTO memory_edges(source_id, target_id, relation, weight, created_at) "
                    "VALUES (?, ?, 'lexical_candidate', ?, ?) "
                    "ON CONFLICT(source_id, target_id, relation) DO UPDATE SET weight = excluded.weight",
                    (memory_id, row["id"], weight, now),
                )

        row = self.db.query_one("SELECT * FROM memories WHERE id = ?", (memory_id,))
        assert row is not None
        return self._row(row)

    @staticmethod
    def _drop_approved_edges(conn: sqlite3.Connection, memory_id: str) -> None:
        placeholders = ",".join("?" for _ in APPROVED_EDGE_RELATIONS)
        conn.execute(
            f"DELETE FROM memory_edges WHERE relation IN ({placeholders}) "
            "AND (source_id = ? OR target_id = ?)",
            (*APPROVED_EDGE_RELATIONS, memory_id, memory_id),
        )

    def edit(
        self,
        memory_id: str,
        expected_content: str,
        content: str,
        tags: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """Edit exact displayed text without carrying forward trust or feedback."""
        content = (content or "").strip()
        if not content:
            raise ValueError("Memory content cannot be empty.")
        if len(content) > 20_000:
            raise ValueError("Memory content is limited to 20,000 characters.")
        clean_tags = sorted({str(tag).strip().lower()[:40] for tag in (tags or []) if str(tag).strip()})[:8]
        content_hash = memory_content_hash(content)
        now = utc_now()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
            if row is None:
                return None
            if row["content"] != expected_content:
                raise ValueError("Memory content changed after it was displayed. Reload and edit again.")
            if str(row["source"]).startswith("doc:"):
                raise ValueError("Document chunks cannot be edited as ordinary memories. Reindex the document instead.")
            if row["trust_reason"] == SUPPRESSED_REASON:
                raise ValueError("Allow this do-not-remember suppression before editing the row.")
            if conn.execute(
                "SELECT 1 FROM memory_suppressions WHERE content_hash = ?", (content_hash,)
            ).fetchone():
                raise MemorySuppressedError(
                    "The edited text is covered by your do-not-remember choice. Allow it again first."
                )
            try:
                existing_tags = json.loads(row["tags"])
            except (json.JSONDecodeError, TypeError):
                existing_tags = []
            if content == row["content"] and isinstance(existing_tags, list) and clean_tags == sorted(existing_tags):
                return self._row(row)

            risks = memory_risks(content)
            prior_trust = str(row["trust"]).strip().lower()
            remain_quarantined = prior_trust not in {TRUSTED, AUTO}
            new_trust = UNTRUSTED if risks or remain_quarantined else AUTO
            if risks:
                trust_reason = "heuristic:" + ",".join(risks)
            elif remain_quarantined:
                trust_reason = "quarantined"
            else:
                trust_reason = "user_edited_requires_review"
            # Approved relations and feedback described the old revision. They
            # must be reviewed again rather than silently transferred to new text.
            self._drop_approved_edges(conn, memory_id)
            conn.execute(
                "UPDATE memories SET content = ?, tags = ?, trust = ?, trust_reason = ?, "
                "reviewed_at = NULL, reinforcement = 0, feedback_count = 0, "
                "feedback_signal = '', last_feedback_at = NULL, updated_at = ? WHERE id = ?",
                (content, json.dumps(clean_tags), new_trust, trust_reason, now, memory_id),
            )
            conn.execute("DELETE FROM memories_fts WHERE id = ?", (memory_id,))
            conn.execute(
                "INSERT INTO memories_fts(id, content, tags) VALUES (?, ?, ?)",
                (memory_id, content, " ".join(clean_tags)),
            )
            updated = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        assert updated is not None
        return self._row(updated)

    def _exact_normalized_rows(
        self, conn: sqlite3.Connection, content: str
    ) -> list[sqlite3.Row]:
        normalized = normalize_memory_content(content)
        if not normalized:
            raise ValueError("Name the exact memory text to stop remembering.")
        matches: list[sqlite3.Row] = []
        last_rowid = 0
        while True:
            rows = list(conn.execute(
                "SELECT rowid AS local_rowid, * FROM memories "
                "WHERE source NOT LIKE 'doc:%' AND rowid > ? ORDER BY rowid LIMIT 250",
                (last_rowid,),
            ).fetchall())
            if not rows:
                break
            matches.extend(
                row for row in rows if normalize_memory_content(row["content"]) == normalized
            )
            last_rowid = int(rows[-1]["local_rowid"])
            if len(rows) < 250:
                break
        return matches

    def _suppress_normalized(
        self, conn: sqlite3.Connection, content: str
    ) -> tuple[list[sqlite3.Row], bool]:
        content_hash = memory_content_hash(content)
        existing = conn.execute(
            "SELECT 1 FROM memory_suppressions WHERE content_hash = ?", (content_hash,)
        ).fetchone()
        matches = self._exact_normalized_rows(conn, content)
        if matches:
            now = utc_now()
            conn.execute(
                "INSERT OR IGNORE INTO memory_suppressions(content_hash, content, source, created_at) "
                "VALUES (?, ?, 'user', ?)",
                (content_hash, matches[0]["content"], now),
            )
            for row in matches:
                if row["trust_reason"] != SUPPRESSED_REASON:
                    conn.execute(
                        "UPDATE memories SET trust = 'untrusted', trust_reason = ?, reviewed_at = ?, "
                        "reinforcement = 0, feedback_count = 0, feedback_signal = '', "
                        "last_feedback_at = NULL, updated_at = ? WHERE id = ?",
                        (SUPPRESSED_REASON, now, now, row["id"]),
                    )
                self._drop_approved_edges(conn, row["id"])
        return matches, bool(existing)

    def _clear_suppression_markers(self, conn: sqlite3.Connection, content: str) -> None:
        now = utc_now()
        for row in self._exact_normalized_rows(conn, content):
            if row["trust_reason"] == SUPPRESSED_REASON:
                # Allow future saves without trusting or restoring existing rows.
                conn.execute(
                    "UPDATE memories SET trust = 'untrusted', "
                    "trust_reason = 'suppression_allowed_requires_review', updated_at = ? WHERE id = ?",
                    (now, row["id"]),
                )

    def suppress(self, memory_id: str, expected_content: str) -> dict[str, Any] | None:
        """Quarantine every exact normalized copy and block future exact saves."""
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
            if row is None:
                return None
            if row["content"] != expected_content:
                raise ValueError("Memory content changed after it was displayed. Reload and try again.")
            if str(row["source"]).startswith("doc:"):
                raise ValueError("Use document removal/review controls for indexed document chunks.")
            self._suppress_normalized(conn, row["content"])
            updated = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        assert updated is not None
        return self._row(updated)

    def suppress_text(self, content: str) -> dict[str, Any]:
        """Apply an explicit demo command only to exact normalized non-document rows."""
        with self.db.transaction() as conn:
            matches, existing = self._suppress_normalized(conn, content)
            ids = [row["id"] for row in matches[:100]]
            items = []
            if ids:
                placeholders = ",".join("?" for _ in ids)
                items = [
                    self._row(row) for row in conn.execute(
                        f"SELECT * FROM memories WHERE id IN ({placeholders})", tuple(ids)
                    ).fetchall()
                ]
        return {
            "items": items,
            "matched_count": len(matches),
            "already_suppressed": existing,
        }

    def restore_suppressions(
        self, entries: list[tuple[str, str]], source: str = "import"
    ) -> list[str]:
        """Atomically restore restrictions and quarantine existing exact copies."""
        created: list[str] = []
        with self.db.transaction() as conn:
            for content_hash, content in entries:
                if memory_content_hash(content) != content_hash:
                    raise ValueError("Memory suppression content hash does not match its text.")
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO memory_suppressions(content_hash, content, source, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (content_hash, content.strip(), source.strip()[:80] or "import", utc_now()),
                )
                if cursor.rowcount:
                    created.append(content_hash)
                # The restriction now exists, so this also covers imports into
                # a non-empty database without leaving trusted exact copies.
                self._suppress_normalized(conn, content)
        return created

    def list_suppressions(self, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 500))
        rows = self.db.query(
            "SELECT content_hash, content, source, created_at FROM memory_suppressions "
            "ORDER BY created_at DESC LIMIT ?",
            (limit,),
        )
        return [dict(row) for row in rows]

    def allow_suppression(self, content_hash: str, expected_content: str) -> dict[str, Any] | None:
        """Allow future saves without trusting any existing quarantined row."""
        if not re.fullmatch(r"[0-9a-f]{64}", content_hash or ""):
            raise ValueError("Memory suppression ID is invalid.")
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM memory_suppressions WHERE content_hash = ?", (content_hash,)
            ).fetchone()
            if row is None:
                return None
            if memory_content_hash(expected_content) != content_hash:
                raise ValueError("Suppression text changed. Reload and try again.")
            conn.execute("DELETE FROM memory_suppressions WHERE content_hash = ?", (content_hash,))
            self._clear_suppression_markers(conn, expected_content)
            return dict(row)

    def list(self, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 500))
        rows = self.db.query(
            "SELECT * FROM memories ORDER BY created_at DESC LIMIT ?", (limit,)
        )
        return [self._row(row) for row in rows]

    def _search(self, query: str, limit: int, *, model_recall: bool) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 50))
        query = (query or "").strip()
        if not query:
            order = "ORDER BY reinforcement DESC, created_at DESC" if model_recall else "ORDER BY created_at DESC"
            rows = self.db.query(
                "SELECT * FROM memories " + ("WHERE trust = 'trusted' " if model_recall else "")
                + order + " LIMIT ?",
                (limit,),
            )
            if model_recall and rows:
                ids = [row["id"] for row in rows]
                placeholders = ",".join("?" for _ in ids)
                self.db.execute(
                    f"UPDATE memories SET last_used_at = ? WHERE id IN ({placeholders}) AND trust = 'trusted'",
                    (utc_now(), *ids),
                )
                rows = self.db.query(
                    "SELECT * FROM memories WHERE trust = 'trusted' " + order + " LIMIT ?",
                    (limit,),
                )
            return [self._row(row) for row in rows]

        tokens = list(dict.fromkeys(tokenize(query)))[:12]
        candidates: dict[str, sqlite3.Row] = {}
        if tokens:
            # Quoted tokens and OR avoid FTS syntax errors while favoring recall.
            match = " OR ".join('"' + token.replace('"', '') + '"' for token in tokens)
            try:
                rows = self.db.query(
                    "SELECT m.* FROM memories m JOIN memories_fts f ON m.id = f.id "
                    "WHERE memories_fts MATCH ? LIMIT 100",
                    (match,),
                )
                candidates.update({row["id"]: row for row in rows})
            except sqlite3.OperationalError:
                # A malformed or unavailable FTS index should never disable inspection.
                pass

        # Include recent rows so lexical matching can catch inflections and tags.
        for row in self.db.query("SELECT * FROM memories ORDER BY created_at DESC LIMIT 250"):
            candidates.setdefault(row["id"], row)

        scored = []
        for row in candidates.values():
            # This check is intentionally in Python as well as in the empty-
            # query SQL path: unknown/future tiers must never reach a model.
            trust = str(row["trust"]).strip().lower() if "trust" in row.keys() else AUTO
            if model_recall and trust not in RECALLABLE_TRUST:
                continue
            tags = row["tags"] or ""
            score = lexical_score(query, f"{row['content']} {tags}")
            if score > 0:
                reinforcement = float(row["reinforcement"] if "reinforcement" in row.keys() else 0.0)
                scored.append((reinforced_score(score, reinforcement), row))
        scored.sort(key=lambda item: (item[0], item[1]["created_at"]), reverse=True)
        selected = scored[:limit]
        if selected and model_recall:
            # Only actual model recall counts as use for opt-in retention.
            # Browsing or searching the inspection UI does not keep data alive.
            ids = [row["id"] for _, row in selected]
            placeholders = ",".join("?" for _ in ids)
            self.db.execute(
                f"UPDATE memories SET last_used_at = ? WHERE id IN ({placeholders}) AND trust = 'trusted'",
                (utc_now(), *ids),
            )
            selected = [
                (
                    score,
                    self.db.query_one(
                        "SELECT * FROM memories WHERE id = ? AND trust = 'trusted'",
                        (row["id"],),
                    ),
                )
                for score, row in selected
            ]
        return [self._row(row, score) for score, row in selected if row is not None]

    def search(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        """Search the local inspection index, including pending/quarantined rows."""
        return self._search(query, limit, model_recall=False)

    def recall(self, query: str, limit: int = 8, depth: int = 1) -> list[dict[str, Any]]:
        """Return bounded, explicitly trusted lexical roots and graph neighbors."""
        limit = max(1, min(limit, 50))
        if not isinstance(depth, int) or isinstance(depth, bool) or not 0 <= depth <= 2:
            raise ValueError("Memory graph depth must be between 0 and 2.")
        root_limit = limit if depth == 0 else max(1, (limit + 1) // 2)
        roots = self._search(query, root_limit, model_recall=True)
        results = [
            {**item, "hop": 0, "root_id": item["id"], "relation": None, "graph_weight": None}
            for item in roots
        ]
        if depth == 0 or len(results) >= limit:
            return results

        seen = {item["id"] for item in roots}
        frontier = [(item["id"], item["id"], 0) for item in roots]
        while frontier and len(results) < limit:
            ids = [item[0] for item in frontier]
            placeholders = ",".join("?" for _ in ids)
            edges = self.db.query(
                f"SELECT * FROM memory_edges WHERE relation = 'related' "
                f"AND (source_id IN ({placeholders}) OR target_id IN ({placeholders})) "
                "ORDER BY weight DESC LIMIT 250",
                tuple(ids) + tuple(ids),
            )
            roots_by_id = {item[0]: item[1] for item in frontier}
            hops_by_id = {item[0]: item[2] for item in frontier}
            candidates: list[tuple[float, str, str, str, int]] = []
            candidate_ids: set[str] = set()
            for edge in edges:
                source = edge["source_id"]
                target = edge["target_id"]
                if source in roots_by_id:
                    current, neighbor = source, target
                elif target in roots_by_id:
                    current, neighbor = target, source
                else:
                    continue
                if neighbor in seen or neighbor in candidate_ids:
                    continue
                candidate_ids.add(neighbor)
                candidates.append((
                    float(edge["weight"]), neighbor, roots_by_id[current],
                    str(edge["relation"]), hops_by_id[current] + 1,
                ))
            if not candidates:
                break
            remaining = limit - len(results)
            candidates = candidates[: max(remaining * 2, remaining)]
            candidate_ids = {item[1] for item in candidates}
            if not candidate_ids:
                break
            candidate_placeholders = ",".join("?" for _ in candidate_ids)
            rows = self.db.query(
                f"SELECT * FROM memories WHERE id IN ({candidate_placeholders}) AND trust = 'trusted'",
                tuple(candidate_ids),
            )
            trusted = {row["id"]: row for row in rows}
            accepted: list[tuple[sqlite3.Row, str, str, int, float]] = []
            for weight, neighbor, root_id, relation, hop in candidates:
                row = trusted.get(neighbor)
                if row is None or len(accepted) >= remaining:
                    continue
                accepted.append((row, root_id, relation, hop, weight))
                seen.add(neighbor)
            if not accepted:
                break
            accepted_ids = [item[0]["id"] for item in accepted]
            accepted_placeholders = ",".join("?" for _ in accepted_ids)
            self.db.execute(
                f"UPDATE memories SET last_used_at = ? WHERE id IN ({accepted_placeholders}) "
                "AND trust = 'trusted'",
                (utc_now(), *accepted_ids),
            )
            verified_frontier: list[tuple[str, str, int]] = []
            for row, root_id, relation, hop, weight in accepted:
                # Conditional read-back closes the trust-change race before any
                # neighbor is returned to a model-facing caller.
                current = self.db.query_one(
                    "SELECT * FROM memories WHERE id = ? AND trust = 'trusted'", (row["id"],)
                )
                if current is None:
                    continue
                results.append({
                    **self._row(current), "hop": hop, "root_id": root_id,
                    "relation": relation, "graph_weight": weight,
                })
                verified_frontier.append((row["id"], root_id, hop))
            frontier = [item for item in verified_frontier if item[2] < depth]
        return results[:limit]

    def review(
        self,
        memory_id: str,
        trust: str,
        expected_content: str,
        confirmation: str,
    ) -> dict[str, Any] | None:
        """Atomically review the exact text shown to the user.

        The typed confirmation is intentionally required by the HTTP boundary;
        model-generated tool calls cannot satisfy this method's user review.
        """
        trust = (trust or "").strip().lower()
        if trust not in {TRUSTED, UNTRUSTED}:
            raise ValueError("Review trust must be trusted or untrusted.")
        required = "TRUST" if trust == TRUSTED else "QUARANTINE"
        if confirmation != required:
            raise ValueError(f"Type {required} exactly to confirm this memory review.")
        now = utc_now()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
            if row is None:
                return None
            if row["content"] != expected_content:
                raise ValueError("Memory content changed after it was displayed. Reload and review again.")
            conn.execute(
                "UPDATE memories SET trust = ?, trust_reason = 'user_reviewed', reviewed_at = ?, updated_at = ? WHERE id = ?",
                (trust, now, now, memory_id),
            )
            if trust == TRUSTED:
                # Explicit exact-text trust is also the deliberate reversal of
                # a prior do-not-remember choice for this content.
                conn.execute(
                    "DELETE FROM memory_suppressions WHERE content_hash = ?",
                    (memory_content_hash(row["content"]),),
                )
                self._clear_suppression_markers(conn, row["content"])
            updated = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        assert updated is not None
        return self._row(updated)

    def review_document(
        self,
        document_id: str,
        filename: str,
        expected_chunks: int,
        expected_revision: str,
        confirmation: str,
    ) -> int:
        """Trust every chunk of the exact content revision shown in the UI."""
        if confirmation != "TRUST DOCUMENT":
            raise ValueError("Type TRUST DOCUMENT exactly to approve this document for model recall.")
        if not isinstance(expected_chunks, int) or isinstance(expected_chunks, bool) or expected_chunks < 1:
            raise ValueError("Document chunk count is invalid.")
        if not re.fullmatch(r"[0-9a-f]{64}", expected_revision or ""):
            raise ValueError("Document revision is invalid.")
        source = f"doc:{document_id}:{filename}"
        now = utc_now()
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT id, content FROM memories WHERE source = ? ORDER BY id", (source,)
            ).fetchall()
            if not rows:
                return 0
            actual_revision = document_revision(
                document_id, filename, [(row["id"], row["content"]) for row in rows]
            )
            if len(rows) != expected_chunks or not hmac.compare_digest(actual_revision, expected_revision):
                raise ValueError(
                    "Document content or revision changed after it was displayed. Reload and review again."
                )
            conn.execute(
                "UPDATE memories SET trust = 'trusted', trust_reason = 'user_reviewed_document', "
                "reviewed_at = ?, updated_at = ? WHERE source = ?",
                (now, now, source),
            )
        return len(rows)

    def delete(self, memory_id: str) -> bool:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT id FROM memories WHERE id = ?", (memory_id,)).fetchone()
            if not row:
                return False
            conn.execute("DELETE FROM memories_fts WHERE id = ?", (memory_id,))
            conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        return True

    def clear(self) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM memories_fts")
            conn.execute("DELETE FROM memories")
            conn.execute("DELETE FROM memory_suppressions")

    def graph(self, limit: int = 60) -> dict[str, Any]:
        limit = max(1, min(limit, 100))
        rows = self.db.query(
            "SELECT * FROM memories ORDER BY created_at DESC LIMIT ?", (limit,)
        )
        ids = {row["id"] for row in rows}
        nodes = [
            {
                "id": row["id"],
                "label": (row["content"][:48] + "…") if len(row["content"]) > 48 else row["content"],
                "group": row["source"],
                "trust": str(row["trust"]).strip().lower() if "trust" in row.keys() else AUTO,
                "created_at": row["created_at"],
            }
            for row in rows
        ]
        links: list[dict[str, Any]] = []
        if ids:
            placeholders = ",".join("?" for _ in ids)
            edges = self.db.query(
                f"SELECT * FROM memory_edges WHERE source_id IN ({placeholders}) "
                f"AND target_id IN ({placeholders}) LIMIT 250",
                tuple(ids) + tuple(ids),
            )
            links = [
                {
                    "source": row["source_id"],
                    "target": row["target_id"],
                    "relation": row["relation"],
                    "weight": row["weight"],
                }
                for row in edges
            ]
        return {"nodes": nodes, "links": links}

    def stats(self) -> dict[str, Any]:
        memory_count = self.db.query_one("SELECT COUNT(*) AS count FROM memories")["count"]
        edge_count = self.db.query_one("SELECT COUNT(*) AS count FROM memory_edges")["count"]
        latest = self.db.query_one("SELECT created_at FROM memories ORDER BY created_at DESC LIMIT 1")
        trust_counts = {
            row["trust"]: row["count"]
            for row in self.db.query("SELECT trust, COUNT(*) AS count FROM memories GROUP BY trust")
        }
        trusted = int(trust_counts.get(TRUSTED, 0))
        pending = int(trust_counts.get(AUTO, 0))
        quarantined = int(trust_counts.get(UNTRUSTED, 0))
        suppressed = self.db.query_one("SELECT COUNT(*) AS count FROM memory_suppressions")["count"]
        return {
            "memories": memory_count,
            "suppressions": int(suppressed),
            "connections": edge_count,
            "latest": latest["created_at"] if latest else None,
            "trusted": trusted,
            "pending": pending,
            "quarantined": quarantined,
            "unknown": max(0, int(memory_count) - trusted - pending - quarantined),
            "recall_policy": "trusted_only",
        }
