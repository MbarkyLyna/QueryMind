"""Small durable state (sessions, rate-limit counters) in a SQLite file.

Why a file and not memory: counters and conversations survive a restart, and several worker
processes on one host share them (SQLite in WAL mode handles that). Timestamps are wall-clock
for the same reason: a monotonic clock means nothing to another process. Several hosts need a
shared server instead; `StateDB` is the only place that would change.
"""

import json
import sqlite3
import threading
import time
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS hits (scope TEXT NOT NULL, key TEXT NOT NULL, ts REAL NOT NULL);
CREATE INDEX IF NOT EXISTS hits_lookup ON hits (scope, key, ts);
CREATE TABLE IF NOT EXISTS sessions (
    user TEXT NOT NULL, sid TEXT NOT NULL, ts REAL NOT NULL, turns TEXT NOT NULL,
    PRIMARY KEY (user, sid)
);
CREATE INDEX IF NOT EXISTS sessions_ts ON sessions (ts);
"""


class StateDB:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(_SCHEMA)

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5, isolation_level=None)  # autocommit
        conn.execute("PRAGMA synchronous = NORMAL")
        return conn


class SqliteRateLimiter:
    """Sliding window, same interface as ratelimit.RateLimiter."""

    PURGE_EVERY = 500

    def __init__(self, db: StateDB, scope: str, limit: int, window: float = 60.0) -> None:
        self.db, self.scope, self.limit, self.window = db, scope, limit, window
        self._n = 0
        self._lock = threading.Lock()

    def retry_after(self, key: str) -> int | None:
        if self.limit <= 0:
            return None
        now = time.time()
        with self.db.connect() as conn:
            conn.execute(
                "DELETE FROM hits WHERE scope = ? AND key = ? AND ts < ?",
                (self.scope, key, now - self.window),
            )
            count, oldest = conn.execute(
                "SELECT COUNT(*), MIN(ts) FROM hits WHERE scope = ? AND key = ?",
                (self.scope, key),
            ).fetchone()
        if count >= self.limit:
            return max(1, int(self.window - (now - oldest)) + 1)
        return None

    def record(self, key: str) -> None:
        now = time.time()
        with self._lock:
            self._n += 1
            purge = self._n % self.PURGE_EVERY == 0
        with self.db.connect() as conn:
            conn.execute("INSERT INTO hits VALUES (?, ?, ?)", (self.scope, key, now))
            if purge:  # keys that never come back must not accumulate forever
                conn.execute(
                    "DELETE FROM hits WHERE scope = ? AND ts < ?", (self.scope, now - self.window)
                )

    def clear(self) -> None:
        with self.db.connect() as conn:
            conn.execute("DELETE FROM hits WHERE scope = ?", (self.scope,))


class SqliteSessionStore:
    """Conversation history per (user, session id), same interface as sessions.SessionStore."""

    def __init__(
        self, db: StateDB, max_turns: int = 3, ttl: float = 3600, max_sessions: int = 1000
    ) -> None:
        self.db, self.max_turns, self.ttl, self.max_sessions = db, max_turns, ttl, max_sessions

    def get(self, user: str, session_id: str | None) -> list[tuple[str, str]]:
        if not session_id:
            return []
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT ts, turns FROM sessions WHERE user = ? AND sid = ?", (user, session_id)
            ).fetchone()
            if row is None:
                return []
            if time.time() - row[0] > self.ttl:
                conn.execute("DELETE FROM sessions WHERE user = ? AND sid = ?", (user, session_id))
                return []
        return [(q, s) for q, s in json.loads(row[1])]

    def add(self, user: str, session_id: str | None, question: str, sql: str) -> None:
        if not session_id or self.max_turns <= 0:
            return
        with self.db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT turns FROM sessions WHERE user = ? AND sid = ?", (user, session_id)
            ).fetchone()
            turns = (json.loads(row[0]) if row else []) + [[question, sql]]
            conn.execute(
                "INSERT OR REPLACE INTO sessions VALUES (?, ?, ?, ?)",
                (user, session_id, time.time(), json.dumps(turns[-self.max_turns :])),
            )
            conn.execute(
                "DELETE FROM sessions WHERE rowid IN (SELECT rowid FROM sessions "
                "ORDER BY ts DESC LIMIT -1 OFFSET ?)",
                (self.max_sessions,),
            )
            conn.execute("COMMIT")

    def clear(self, user: str, session_id: str) -> None:
        with self.db.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE user = ? AND sid = ?", (user, session_id))

    def clear_all(self) -> None:
        with self.db.connect() as conn:
            conn.execute("DELETE FROM sessions")


_shared: dict[str, StateDB] = {}


def shared_db(path: str) -> StateDB:
    """One StateDB per file for the whole process."""
    if path not in _shared:
        _shared[path] = StateDB(path)
    return _shared[path]
