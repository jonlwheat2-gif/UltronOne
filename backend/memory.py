from __future__ import annotations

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


class MemoryStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _row(row: sqlite3.Row, score: float = 0.0) -> dict[str, Any]:
        try:
            tags = json.loads(row["tags"])
        except (json.JSONDecodeError, TypeError):
            tags = []
        return {
            "id": row["id"],
            "content": row["content"],
            "tags": tags,
            "source": row["source"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "last_used_at": row["last_used_at"],
            "score": score,
        }

    def add(self, content: str, tags: list[str] | None = None, source: str = "user") -> dict[str, Any]:
        content = (content or "").strip()
        if not content:
            raise ValueError("Memory content cannot be empty.")
        if len(content) > 20_000:
            raise ValueError("Memory content is limited to 20,000 characters.")
        clean_tags = sorted({str(tag).strip().lower()[:40] for tag in (tags or []) if str(tag).strip()})[:8]
        source = source.strip()[:80] or "user"
        memory_id = uuid.uuid4().hex
        now = utc_now()
        tokens = set(tokenize(content))

        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO memories(id, content, tags, source, created_at, updated_at, last_used_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (memory_id, content, json.dumps(clean_tags), source, now, now, now),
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
                    "VALUES (?, ?, 'related', ?, ?) "
                    "ON CONFLICT(source_id, target_id, relation) DO UPDATE SET weight = excluded.weight",
                    (memory_id, row["id"], weight, now),
                )

        row = self.db.query_one("SELECT * FROM memories WHERE id = ?", (memory_id,))
        assert row is not None
        return self._row(row)

    def list(self, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 500))
        rows = self.db.query(
            "SELECT * FROM memories ORDER BY created_at DESC LIMIT ?", (limit,)
        )
        return [self._row(row) for row in rows]

    def search(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 50))
        query = (query or "").strip()
        if not query:
            return self.list(limit)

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
                # A malformed or unavailable FTS index should never disable recall.
                pass

        # Include recent rows so lexical matching can catch inflections and tags.
        for row in self.db.query("SELECT * FROM memories ORDER BY created_at DESC LIMIT 250"):
            candidates.setdefault(row["id"], row)

        scored = []
        for row in candidates.values():
            tags = row["tags"] or ""
            score = lexical_score(query, f"{row['content']} {tags}")
            if score > 0:
                scored.append((score, row))
        scored.sort(key=lambda item: (item[0], item[1]["created_at"]), reverse=True)
        selected = scored[:limit]
        if selected:
            # Retrieval, not merely inspection, counts as use for opt-in retention.
            ids = [row["id"] for _, row in selected]
            placeholders = ",".join("?" for _ in ids)
            self.db.execute(
                f"UPDATE memories SET last_used_at = ? WHERE id IN ({placeholders})",
                (utc_now(), *ids),
            )
            selected = [(score, self.db.query_one("SELECT * FROM memories WHERE id = ?", (row["id"],))) for score, row in selected]
        return [self._row(row, score) for score, row in selected if row is not None]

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
        return {
            "memories": memory_count,
            "connections": edge_count,
            "latest": latest["created_at"] if latest else None,
        }
