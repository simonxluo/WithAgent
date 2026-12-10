"""Hybrid local memory & coordination store for WithAgent.

Architecture:
1. Hot concurrent store: `.withagent/runtime/memory.db` (SQLite WAL + FTS5)
   - High-frequency concurrent reads/writes across multiple agents/harnesses.
   - Gitignored; can be rebuilt deterministically at any time.
2. Durable append-only log: `.withagent/events.jsonl`
   - O(1) locked append; Git-friendly and cross-harness portable.
   - `sync()` replays `events.jsonl` into a fresh SQLite WAL DB atomically.
3. Human/Git projections: `.withagent/handoff.md` & `.withagent/evidence/*.json`.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import sqlite3
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS features (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    target_paths TEXT NOT NULL DEFAULT '[]',
    skills TEXT NOT NULL DEFAULT '[]',
    verify_commands TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'failing',
    evidence_digest TEXT NOT NULL DEFAULT '',
    verified_by TEXT NOT NULL DEFAULT '',
    reject_count INTEGER NOT NULL DEFAULT 0,
    max_rounds INTEGER NOT NULL DEFAULT 3,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    msg_id TEXT UNIQUE NOT NULL,
    feature_id TEXT NOT NULL DEFAULT '',
    sender TEXT NOT NULL,
    recipient TEXT NOT NULL,
    kind TEXT NOT NULL,
    body TEXT NOT NULL,
    evidence_digest TEXT NOT NULL DEFAULT '',
    harness TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    acked INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_messages_recipient_acked
    ON messages(recipient, acked, id);
CREATE INDEX IF NOT EXISTS idx_messages_feature
    ON messages(feature_id, id);

CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    scope TEXT NOT NULL,
    mem_key TEXT NOT NULL,
    value TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    refs TEXT NOT NULL DEFAULT '[]',
    tags TEXT NOT NULL DEFAULT '[]',
    confidence REAL NOT NULL DEFAULT 0.8,
    promoted_to TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_memories_scope_key ON memories(scope, mem_key);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    mem_id UNINDEXED,
    scope,
    mem_key,
    value,
    tags,
    tokenize='porter unicode61'
);

CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(mem_id, scope, mem_key, value, tags)
    VALUES (new.id, new.scope, new.mem_key, new.value, new.tags);
END;

CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    DELETE FROM memories_fts WHERE mem_id = old.id;
END;

CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
    DELETE FROM memories_fts WHERE mem_id = old.id;
    INSERT INTO memories_fts(mem_id, scope, mem_key, value, tags)
    VALUES (new.id, new.scope, new.mem_key, new.value, new.tags);
END;

CREATE TABLE IF NOT EXISTS leases (
    resource TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    harness TEXT NOT NULL DEFAULT '',
    acquired_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
"""


def _safe_fts_query(raw: str) -> str:
    """Convert arbitrary text into a safe FTS5 MATCH expression."""
    tokens = re.findall(r"[\w]+", raw, flags=re.UNICODE)
    if not tokens:
        return ""
    return " AND ".join(f'"{t}"' for t in tokens)


class HybridStore:
    """SQLite WAL + FTS5 hot store paired with append-only events.jsonl."""

    def __init__(self, repo_root: Path) -> None:
        self.root = repo_root.resolve()
        self.base_dir = self.root / ".withagent"
        self.runtime_dir = self.base_dir / "runtime"
        self.evidence_dir = self.base_dir / "evidence"
        self.events_path = self.base_dir / "events.jsonl"
        self.handoff_path = self.base_dir / "handoff.md"
        self.intent_path = self.base_dir / "intent.md"
        self.db_path = self.runtime_dir / "memory.db"
        self.lock_path = self.runtime_dir / ".store.lock"

    def ensure_initialized(self) -> None:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        if not self.events_path.exists():
            self.events_path.touch()
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    @contextmanager
    def _file_lock(self) -> Iterator[None]:
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "a+") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    @contextmanager
    def _connect(self, db_override: Path | None = None) -> Iterator[sqlite3.Connection]:
        target = db_override or self.db_path
        target.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(target), timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.execute("PRAGMA busy_timeout = 10000;")
            conn.execute("PRAGMA foreign_keys = ON;")
            yield conn
        finally:
            conn.close()

    def append_and_apply(self, event_type: str, payload: dict[str, Any], harness: str = "") -> dict[str, Any]:
        """Atomically append to events.jsonl and apply to SQLite WAL."""
        self.ensure_initialized()
        event = {
            "event_id": uuid.uuid4().hex[:12],
            "type": event_type,
            "ts": time.time(),
            "harness": harness or os.environ.get("WITHAGENT_HARNESS", "cli"),
            "payload": payload,
        }
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._file_lock():
            with open(self.events_path, "a", encoding="utf-8") as ef:
                ef.write(line)
                ef.flush()
                os.fsync(ef.fileno())
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    self._apply_event(conn, event)
                    conn.execute("COMMIT;")
                except Exception:
                    conn.execute("ROLLBACK;")
                    raise
        return event

    def sync(self) -> dict[str, int]:
        """Rebuild the local SQLite WAL index deterministically from events.jsonl."""
        self.ensure_initialized()
        replayed = 0
        with self._file_lock():
            fd, tmp_name = tempfile.mkstemp(prefix="memory-sync-", suffix=".db", dir=str(self.runtime_dir))
            os.close(fd)
            tmp_path = Path(tmp_name)
            try:
                with self._connect(tmp_path) as conn:
                    conn.executescript(SCHEMA_SQL)
                    conn.execute("BEGIN IMMEDIATE;")
                    if self.events_path.exists():
                        with open(self.events_path, "r", encoding="utf-8") as ef:
                            for raw_line in ef:
                                raw_line = raw_line.strip()
                                if not raw_line:
                                    continue
                                event = json.loads(raw_line)
                                self._apply_event(conn, event)
                                replayed += 1
                    conn.execute("COMMIT;")
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                # Remove stale WAL/SHM sidecars before atomic swap
                for suffix in ("-wal", "-shm"):
                    sidecar = Path(str(self.db_path) + suffix)
                    if sidecar.exists():
                        sidecar.unlink()
                os.replace(tmp_path, self.db_path)
            except Exception:
                if tmp_path.exists():
                    tmp_path.unlink()
                raise
        return {"events_replayed": replayed}

    def _apply_event(self, conn: sqlite3.Connection, event: dict[str, Any]) -> None:
        etype = event["type"]
        p = event["payload"]
        ts = float(event["ts"])
        harness = str(event.get("harness", ""))

        if etype == "feature_add":
            conn.execute(
                """
                INSERT INTO features
                    (id, title, description, target_paths, skills, verify_commands,
                     status, evidence_digest, verified_by, reject_count, max_rounds, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'failing', '', '', 0, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title=excluded.title,
                    description=excluded.description,
                    target_paths=excluded.target_paths,
                    skills=excluded.skills,
                    verify_commands=excluded.verify_commands,
                    max_rounds=excluded.max_rounds,
                    updated_at=excluded.updated_at
                """,
                (
                    p["id"],
                    p["title"],
                    p.get("description", ""),
                    json.dumps(p.get("target_paths", []), ensure_ascii=False),
                    json.dumps(p.get("skills", []), ensure_ascii=False),
                    json.dumps(p.get("verify_commands", []), ensure_ascii=False),
                    int(p.get("max_rounds", 3)),
                    ts,
                    ts,
                ),
            )
        elif etype == "feature_pass":
            conn.execute(
                """
                UPDATE features
                SET status='passing', evidence_digest=?, verified_by=?, updated_at=?
                WHERE id=?
                """,
                (p["evidence_digest"], p.get("summary", ""), ts, p["feature_id"]),
            )
        elif etype == "feature_reject":
            conn.execute(
                """
                UPDATE features
                SET reject_count = reject_count + 1,
                    status = CASE WHEN reject_count + 1 >= max_rounds THEN 'blocked' ELSE 'failing' END,
                    updated_at = ?
                WHERE id=?
                """,
                (ts, p["feature_id"]),
            )
        elif etype == "feature_reset":
            conn.execute(
                """
                UPDATE features
                SET status='failing', reject_count=0, evidence_digest='', verified_by='', updated_at=?
                WHERE id=?
                """,
                (ts, p["feature_id"]),
            )
        elif etype == "msg_send":
            conn.execute(
                """
                INSERT OR IGNORE INTO messages
                    (msg_id, feature_id, sender, recipient, kind, body, evidence_digest, harness, created_at, acked)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    p["msg_id"],
                    p.get("feature_id", ""),
                    p["sender"],
                    p["recipient"],
                    p["kind"],
                    p["body"],
                    p.get("evidence_digest", ""),
                    harness,
                    ts,
                ),
            )
        elif etype == "msg_ack":
            for mid in p.get("msg_ids", []):
                conn.execute("UPDATE messages SET acked=1 WHERE msg_id=?", (mid,))
        elif etype == "mem_put":
            conn.execute(
                """
                INSERT INTO memories
                    (id, scope, mem_key, value, source, refs, tags, confidence, promoted_to, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    scope=excluded.scope,
                    mem_key=excluded.mem_key,
                    value=excluded.value,
                    source=excluded.source,
                    refs=excluded.refs,
                    tags=excluded.tags,
                    confidence=excluded.confidence,
                    updated_at=excluded.updated_at
                """,
                (
                    p["id"],
                    p["scope"],
                    p["key"],
                    p["value"],
                    p.get("source", ""),
                    json.dumps(p.get("refs", []), ensure_ascii=False),
                    json.dumps(p.get("tags", []), ensure_ascii=False),
                    float(p.get("confidence", 0.8)),
                    ts,
                    ts,
                ),
            )
        elif etype == "mem_promote":
            conn.execute(
                "UPDATE memories SET promoted_to=?, updated_at=? WHERE id=?",
                (p["target"], ts, p["id"]),
            )
        elif etype == "lease_acquire":
            conn.execute(
                """
                INSERT INTO leases(resource, owner, harness, acquired_at, expires_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(resource) DO UPDATE SET
                    owner=excluded.owner,
                    harness=excluded.harness,
                    acquired_at=excluded.acquired_at,
                    expires_at=excluded.expires_at
                """,
                (p["resource"], p["owner"], harness, ts, float(p["expires_at"])),
            )
        elif etype == "lease_release":
            conn.execute("DELETE FROM leases WHERE resource=? AND owner=?", (p["resource"], p["owner"]))
        elif etype in ("gate_run", "handoff_update"):
            pass

    # --- Query helpers (lock-free concurrent WAL reads) ---

    def list_features(self) -> list[dict[str, Any]]:
        self.ensure_initialized()
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM features ORDER BY created_at ASC, id ASC").fetchall()
        return [self._row_to_feature(r) for r in rows]

    def get_feature(self, feature_id: str) -> dict[str, Any] | None:
        self.ensure_initialized()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM features WHERE id=?", (feature_id,)).fetchone()
        return self._row_to_feature(row) if row else None

    def next_feature(self) -> dict[str, Any] | None:
        self.ensure_initialized()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM features WHERE status='failing' ORDER BY created_at ASC, id ASC LIMIT 1"
            ).fetchone()
        return self._row_to_feature(row) if row else None

    def get_inbox(self, recipient: str, unread_only: bool = True, limit: int = 20) -> list[dict[str, Any]]:
        self.ensure_initialized()
        sql = "SELECT * FROM messages WHERE recipient=?"
        params: list[Any] = [recipient]
        if unread_only:
            sql += " AND acked=0"
        sql += " ORDER BY id ASC LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def get_thread(self, feature_id: str, limit: int = 50) -> list[dict[str, Any]]:
        self.ensure_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM messages WHERE feature_id=? ORDER BY id ASC LIMIT ?",
                (feature_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def search_memories(self, query: str, scope: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
        self.ensure_initialized()
        fts = _safe_fts_query(query)
        with self._connect() as conn:
            if fts:
                sql = """
                    SELECT m.* FROM memories_fts f
                    JOIN memories m ON m.id = f.mem_id
                    WHERE memories_fts MATCH ?
                """
                params: list[Any] = [fts]
                if scope:
                    sql += " AND (m.scope = ? OR m.scope = 'repo' OR ? LIKE m.scope || '%')"
                    params.extend([scope, scope])
                sql += " ORDER BY bm25(memories_fts), m.updated_at DESC LIMIT ?"
                params.append(limit)
                rows = conn.execute(sql, params).fetchall()
            else:
                sql = "SELECT * FROM memories"
                params = []
                if scope:
                    sql += " WHERE scope = ? OR scope = 'repo'"
                    params.append(scope)
                sql += " ORDER BY updated_at DESC LIMIT ?"
                params.append(limit)
                rows = conn.execute(sql, params).fetchall()
        return [self._row_to_memory(r) for r in rows]

    def get_memory(self, mem_id: str) -> dict[str, Any] | None:
        self.ensure_initialized()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM memories WHERE id=?", (mem_id,)).fetchone()
        return self._row_to_memory(row) if row else None

    def get_active_lease(self, resource: str) -> dict[str, Any] | None:
        self.ensure_initialized()
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM leases WHERE resource=? AND expires_at > ?",
                (resource, now),
            ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _row_to_feature(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["target_paths"] = json.loads(d["target_paths"])
        d["skills"] = json.loads(d["skills"])
        d["verify_commands"] = json.loads(d["verify_commands"])
        return d

    @staticmethod
    def _row_to_memory(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["refs"] = json.loads(d["refs"])
        d["tags"] = json.loads(d["tags"])
        return d
