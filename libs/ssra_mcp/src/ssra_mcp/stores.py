"""Pluggable in-memory & restart-safe SQLite stores for MCP 2026 tasks and T2/T3 idempotency (ADR-038)."""

from __future__ import annotations

import copy
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Protocol


class McpTaskStore(Protocol):
    def count_tasks(self) -> int: ...
    def evict_expired_tasks(self, now_iso: str) -> None: ...
    def reclaim_one_non_active_task(self) -> bool: ...
    def put_task(self, task_id: str, record: dict[str, Any]) -> None: ...
    def get_task(self, task_id: str) -> dict[str, Any] | None: ...


class McpIdempotencyStore(Protocol):
    def evict_expired_idempotent(self, now_iso: str) -> None: ...
    def get_idempotent(self, cache_key: str) -> tuple[str, str, dict[str, Any]] | None: ...
    def put_idempotent(
        self,
        cache_key: str,
        action_digest: str,
        expires_at_iso: str,
        envelope: dict[str, Any],
        *,
        max_entries: int,
    ) -> None: ...


class InMemoryMcpTaskStore:
    """Thread-safe process-local MCP task store used by default in reference/test mode."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._tasks: dict[str, dict[str, Any]] = {}

    def count_tasks(self) -> int:
        with self._lock:
            return len(self._tasks)

    def evict_expired_tasks(self, now_iso: str) -> None:
        with self._lock:
            expired = [
                tid
                for tid, trec in self._tasks.items()
                if str(trec.get("expiresAt", "9999")) < now_iso
            ]
            for tid in expired:
                self._tasks.pop(tid, None)

    def reclaim_one_non_active_task(self) -> bool:
        with self._lock:
            for tid, trec in list(self._tasks.items()):
                if trec.get("taskStatus") not in ("working", "input_required"):
                    self._tasks.pop(tid, None)
                    return True
            return False

    def put_task(self, task_id: str, record: dict[str, Any]) -> None:
        with self._lock:
            self._tasks[task_id] = copy.deepcopy(record)

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._tasks.get(task_id)
            return copy.deepcopy(rec) if rec is not None else None


class InMemoryMcpIdempotencyStore:
    """Thread-safe process-local MCP T2/T3 idempotency store used by default in reference/test mode."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: dict[str, tuple[str, str, dict[str, Any]]] = {}

    def evict_expired_idempotent(self, now_iso: str) -> None:
        with self._lock:
            expired = [k for k, (_, exp_iso, _) in self._entries.items() if exp_iso < now_iso]
            for k in expired:
                self._entries.pop(k, None)

    def get_idempotent(self, cache_key: str) -> tuple[str, str, dict[str, Any]] | None:
        with self._lock:
            entry = self._entries.get(cache_key)
            if entry is None:
                return None
            return entry[0], entry[1], copy.deepcopy(entry[2])

    def put_idempotent(
        self,
        cache_key: str,
        action_digest: str,
        expires_at_iso: str,
        envelope: dict[str, Any],
        *,
        max_entries: int,
    ) -> None:
        with self._lock:
            if len(self._entries) >= max_entries and cache_key not in self._entries:
                oldest = next(iter(self._entries))
                self._entries.pop(oldest, None)
            self._entries[cache_key] = (action_digest, expires_at_iso, copy.deepcopy(envelope))


class SqliteMcpStateStore:
    """Restart-safe SQLite WAL durable store backing both MCP 2026 tasks and T2/T3 idempotency."""

    def __init__(self, db_path: str | Path) -> None:
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        with self._lock, self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS mcp_tasks (
                    task_id TEXT PRIMARY KEY,
                    task_status TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    record_json TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS mcp_idempotency (
                    cache_key TEXT PRIMARY KEY,
                    action_digest TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    envelope_json TEXT NOT NULL
                )
                """
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def count_tasks(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM mcp_tasks").fetchone()
            return int(row[0]) if row is not None else 0

    def evict_expired_tasks(self, now_iso: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM mcp_tasks WHERE expires_at < ?", (now_iso,))

    def reclaim_one_non_active_task(self) -> bool:
        with self._lock, self._conn:
            row = self._conn.execute(
                """
                SELECT task_id FROM mcp_tasks
                WHERE task_status NOT IN ('working', 'input_required')
                ORDER BY created_at ASC
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                return False
            self._conn.execute("DELETE FROM mcp_tasks WHERE task_id = ?", (str(row[0]),))
            return True

    def put_task(self, task_id: str, record: dict[str, Any]) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO mcp_tasks (task_id, task_status, expires_at, created_at, record_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    str(record.get("taskStatus", "working")),
                    str(record.get("expiresAt", "9999")),
                    str(record.get("createdAt", "")),
                    json.dumps(record, sort_keys=True),
                ),
            )

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT record_json FROM mcp_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            if row is None:
                return None
            return dict(json.loads(str(row[0])))

    def evict_expired_idempotent(self, now_iso: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM mcp_idempotency WHERE expires_at < ?", (now_iso,))

    def get_idempotent(self, cache_key: str) -> tuple[str, str, dict[str, Any]] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT action_digest, expires_at, envelope_json FROM mcp_idempotency WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if row is None:
                return None
            return str(row[0]), str(row[1]), dict(json.loads(str(row[2])))

    def put_idempotent(
        self,
        cache_key: str,
        action_digest: str,
        expires_at_iso: str,
        envelope: dict[str, Any],
        *,
        max_entries: int,
    ) -> None:
        with self._lock, self._conn:
            cnt_row = self._conn.execute("SELECT COUNT(*) FROM mcp_idempotency").fetchone()
            existing = self._conn.execute(
                "SELECT 1 FROM mcp_idempotency WHERE cache_key = ?", (cache_key,)
            ).fetchone()
            if existing is None and cnt_row is not None and int(cnt_row[0]) >= max_entries:
                oldest = self._conn.execute(
                    "SELECT cache_key FROM mcp_idempotency ORDER BY expires_at ASC LIMIT 1"
                ).fetchone()
                if oldest is not None:
                    self._conn.execute(
                        "DELETE FROM mcp_idempotency WHERE cache_key = ?", (str(oldest[0]),)
                    )
            self._conn.execute(
                """
                INSERT OR REPLACE INTO mcp_idempotency (cache_key, action_digest, expires_at, envelope_json)
                VALUES (?, ?, ?, ?)
                """,
                (cache_key, action_digest, expires_at_iso, json.dumps(envelope, sort_keys=True)),
            )
