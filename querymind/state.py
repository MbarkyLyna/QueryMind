"""Small durable state (sessions, rate-limit counters), in a SQLite file or in PostgreSQL.

`STATE_DB` is a file path or a `postgresql://` DSN.

A file survives a restart and is shared by the worker processes of one host (SQLite in WAL mode
handles that). Timestamps are wall-clock for the same reason: a monotonic clock means nothing to
another process.

A PostgreSQL DSN is for several hosts behind a load balancer: every host sees the same counters
and conversations. There all timestamps come from the database server's clock, so hosts whose
own clocks disagree still agree on what "one minute ago" means.
"""

import json
import sqlite3
import threading
import time
from pathlib import Path

from querymind.engines import is_postgres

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


# ----------------------------------------------------------------------------- PostgreSQL
_NOW = "EXTRACT(EPOCH FROM clock_timestamp())::float8"  # the server's clock, in seconds
_PG_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS qm_hits "
    "(scope text NOT NULL, key text NOT NULL, ts double precision NOT NULL)",
    "CREATE INDEX IF NOT EXISTS qm_hits_lookup ON qm_hits (scope, key, ts)",
    "CREATE TABLE IF NOT EXISTS qm_sessions (username text NOT NULL, sid text NOT NULL, "
    "ts double precision NOT NULL, turns text NOT NULL, PRIMARY KEY (username, sid))",
    "CREATE INDEX IF NOT EXISTS qm_sessions_ts ON qm_sessions (ts)",
)
_SCHEMA_LOCK = 727274  # advisory lock key: workers starting together must not race the DDL


class PgStateDB:
    """The same state in a PostgreSQL database; tables are created on first use."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self._ready = False
        self._lock = threading.Lock()

    def connect(self):
        from querymind.pgtools import connect

        conn = connect(self.dsn)
        if not self._ready:
            with self._lock:
                if not self._ready:
                    with conn.transaction():
                        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SCHEMA_LOCK,))
                        for statement in _PG_SCHEMA:
                            conn.execute(statement)
                    self._ready = True
        return conn  # use as `with db.connect() as conn:` (commits, then closes)


class PgRateLimiter:
    """Sliding window shared by every host, same interface as ratelimit.RateLimiter."""

    PURGE_EVERY = 500

    def __init__(self, db: PgStateDB, scope: str, limit: int, window: float = 60.0) -> None:
        self.db, self.scope, self.limit, self.window = db, scope, limit, window
        self._n = 0
        self._lock = threading.Lock()

    def retry_after(self, key: str) -> int | None:
        if self.limit <= 0:
            return None
        with self.db.connect() as conn:
            conn.execute(
                f"DELETE FROM qm_hits WHERE scope = %s AND key = %s AND ts < {_NOW} - %s",
                (self.scope, key, self.window),
            )
            count, oldest, now = conn.execute(
                f"SELECT COUNT(*), MIN(ts), {_NOW} FROM qm_hits WHERE scope = %s AND key = %s",
                (self.scope, key),
            ).fetchone()
        if count >= self.limit:
            return max(1, int(self.window - (now - oldest)) + 1)
        return None

    def record(self, key: str) -> None:
        with self._lock:
            self._n += 1
            purge = self._n % self.PURGE_EVERY == 0
        with self.db.connect() as conn:
            conn.execute(
                f"INSERT INTO qm_hits (scope, key, ts) VALUES (%s, %s, {_NOW})",
                (self.scope, key),
            )
            if purge:  # keys that never come back must not accumulate forever
                conn.execute(
                    f"DELETE FROM qm_hits WHERE scope = %s AND ts < {_NOW} - %s",
                    (self.scope, self.window),
                )

    def clear(self) -> None:
        with self.db.connect() as conn:
            conn.execute("DELETE FROM qm_hits WHERE scope = %s", (self.scope,))


class PgSessionStore:
    """Conversation history per (user, session id) shared by every host."""

    def __init__(
        self, db: PgStateDB, max_turns: int = 3, ttl: float = 3600, max_sessions: int = 1000
    ) -> None:
        self.db, self.max_turns, self.ttl, self.max_sessions = db, max_turns, ttl, max_sessions

    def get(self, user: str, session_id: str | None) -> list[tuple[str, str]]:
        if not session_id:
            return []
        with self.db.connect() as conn:
            row = conn.execute(
                f"SELECT ts, turns, {_NOW} FROM qm_sessions WHERE username = %s AND sid = %s",
                (user, session_id),
            ).fetchone()
            if row is None:
                return []
            if row[2] - row[0] > self.ttl:
                conn.execute(
                    "DELETE FROM qm_sessions WHERE username = %s AND sid = %s", (user, session_id)
                )
                return []
        return [(q, s) for q, s in json.loads(row[1])]

    def add(self, user: str, session_id: str | None, question: str, sql: str) -> None:
        if not session_id or self.max_turns <= 0:
            return
        with self.db.connect() as conn:
            # Two hosts adding a turn to one conversation at the same moment must both survive.
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"{user}:{session_id}",))
            row = conn.execute(
                "SELECT turns FROM qm_sessions WHERE username = %s AND sid = %s",
                (user, session_id),
            ).fetchone()
            turns = (json.loads(row[0]) if row else []) + [[question, sql]]
            conn.execute(
                f"INSERT INTO qm_sessions (username, sid, ts, turns) VALUES (%s, %s, {_NOW}, %s) "
                "ON CONFLICT (username, sid) DO UPDATE SET ts = EXCLUDED.ts, turns = EXCLUDED.turns",
                (user, session_id, json.dumps(turns[-self.max_turns :])),
            )
            conn.execute(
                "DELETE FROM qm_sessions WHERE (username, sid) IN "
                "(SELECT username, sid FROM qm_sessions ORDER BY ts DESC OFFSET %s)",
                (self.max_sessions,),
            )

    def clear(self, user: str, session_id: str) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "DELETE FROM qm_sessions WHERE username = %s AND sid = %s", (user, session_id)
            )

    def clear_all(self) -> None:
        with self.db.connect() as conn:
            conn.execute("DELETE FROM qm_sessions")


# --------------------------------------------------------------------------------- selection
_shared: dict[str, object] = {}


def shared_db(target: str):
    """One StateDB (file) or PgStateDB (DSN) per target for the whole process."""
    if target not in _shared:
        _shared[target] = PgStateDB(target) if is_postgres(target) else StateDB(target)
    return _shared[target]


def make_rate_limiter(target: str, scope: str, limit: int):
    db = shared_db(target)
    return (PgRateLimiter if is_postgres(target) else SqliteRateLimiter)(db, scope, limit)


def make_session_store(target: str, max_turns: int):
    db = shared_db(target)
    return (PgSessionStore if is_postgres(target) else SqliteSessionStore)(db, max_turns=max_turns)
