"""Shared state in PostgreSQL: several hosts, one set of counters and conversations.

The dispatch tests run anywhere. The behaviour tests need a server: set
QUERYMIND_TEST_PG_ADMIN_DSN to a superuser connection, e.g.
    postgresql://postgres:secret@127.0.0.1:5432/postgres
They create and drop the database qm_it_state.
"""

import os
import threading
import time
from urllib.parse import urlsplit, urlunsplit

import pytest

from querymind import ratelimit, sessions
from querymind.config import settings
from querymind.pgtools import connect
from querymind.ratelimit import RateLimiter
from querymind.sessions import SessionStore
from querymind.state import (
    PgRateLimiter,
    PgSessionStore,
    PgStateDB,
    SqliteRateLimiter,
    SqliteSessionStore,
)

ADMIN_DSN = os.getenv("QUERYMIND_TEST_PG_ADMIN_DSN")
needs_server = pytest.mark.skipif(not ADMIN_DSN, reason="QUERYMIND_TEST_PG_ADMIN_DSN not set")
DSN = "postgresql://u:p@127.0.0.1:5432/state"


# ------------------------------------------------------------------ choosing the store (offline)
def test_state_db_setting_picks_the_store(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "state_db", DSN)  # no connection is made until first use
    assert isinstance(sessions.make_session_store(3), PgSessionStore)
    assert isinstance(ratelimit.make_limiter("t", 5), PgRateLimiter)
    monkeypatch.setattr(settings, "state_db", str(tmp_path / "s.db"))
    assert isinstance(sessions.make_session_store(3), SqliteSessionStore)
    assert isinstance(ratelimit.make_limiter("t", 5), SqliteRateLimiter)
    monkeypatch.setattr(settings, "state_db", "")
    assert isinstance(sessions.make_session_store(3), SessionStore)
    assert isinstance(ratelimit.make_limiter("t", 5), RateLimiter)


def test_creating_a_pg_store_does_not_connect():
    PgSessionStore(PgStateDB(DSN))
    PgRateLimiter(PgStateDB(DSN), "t", 5)


# --------------------------------------------------------------------------- behaviour (server)
def _dsn(dbname: str) -> str:
    parts = urlsplit(ADMIN_DSN)
    return urlunsplit((parts.scheme, parts.netloc, "/" + dbname, "", ""))


@pytest.fixture(scope="module")
def state_dsn():
    with connect(ADMIN_DSN) as conn:
        conn.autocommit = True
        conn.execute('DROP DATABASE IF EXISTS "qm_it_state" WITH (FORCE)')
        conn.execute('CREATE DATABASE "qm_it_state"')
    yield _dsn("qm_it_state")
    with connect(ADMIN_DSN) as conn:
        conn.autocommit = True
        conn.execute('DROP DATABASE IF EXISTS "qm_it_state" WITH (FORCE)')


def host(dsn):
    """A separate PgStateDB object, as a second application server would have."""
    return PgStateDB(dsn)


@needs_server
def test_rate_limit_is_shared_between_hosts(state_dsn):
    a = PgRateLimiter(host(state_dsn), "t-share", 2)
    b = PgRateLimiter(host(state_dsn), "t-share", 2)
    a.clear()
    assert b.retry_after("ip") is None
    a.record("ip")
    assert b.retry_after("ip") is None
    a.record("ip")
    wait = b.retry_after("ip")  # the second host sees the first host's hits
    assert wait is not None and 1 <= wait <= 61
    assert b.retry_after("someone-else") is None
    b.clear()
    assert a.retry_after("ip") is None


@needs_server
def test_rate_limit_window_slides(state_dsn):
    lim = PgRateLimiter(host(state_dsn), "t-slide", 1, window=0.5)
    lim.clear()
    lim.record("k")
    assert lim.retry_after("k") is not None
    time.sleep(0.7)
    assert lim.retry_after("k") is None


@needs_server
def test_limit_zero_disables(state_dsn):
    lim = PgRateLimiter(host(state_dsn), "t-off", 0)
    for _ in range(5):
        lim.record("k")
    assert lim.retry_after("k") is None


@needs_server
def test_sessions_are_shared_and_isolated_by_user(state_dsn):
    a = PgSessionStore(host(state_dsn), max_turns=2)
    b = PgSessionStore(host(state_dsn), max_turns=2)
    a.clear_all()
    a.add("alice", "session-aaaa", "q1", "SELECT 1")
    a.add("alice", "session-aaaa", "q2", "SELECT 2")
    a.add("alice", "session-aaaa", "q3", "SELECT 3")
    assert b.get("alice", "session-aaaa") == [("q2", "SELECT 2"), ("q3", "SELECT 3")]
    assert b.get("bob", "session-aaaa") == []
    assert b.get("alice", None) == []
    b.clear("alice", "session-aaaa")
    assert a.get("alice", "session-aaaa") == []


@needs_server
def test_session_expires_and_oldest_sessions_are_dropped(state_dsn):
    short = PgSessionStore(host(state_dsn), ttl=0.3)
    short.clear_all()
    short.add("u", "session-ttl1", "q", "SELECT 1")
    assert short.get("u", "session-ttl1")
    time.sleep(0.5)
    assert short.get("u", "session-ttl1") == []
    capped = PgSessionStore(host(state_dsn), max_sessions=2)
    capped.clear_all()
    for i in range(3):
        capped.add("u", f"session-cap{i}", "q", "SELECT 1")
        time.sleep(0.02)
    assert capped.get("u", "session-cap0") == []
    assert capped.get("u", "session-cap2")


@needs_server
def test_simultaneous_turns_from_two_hosts_are_both_kept(state_dsn):
    stores = [PgSessionStore(host(state_dsn), max_turns=50) for _ in range(2)]
    stores[0].clear_all()
    errors = []

    def work(store, tag):
        try:
            for i in range(10):
                store.add("u", "session-race1", f"{tag}{i}", "SELECT 1")
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [
        threading.Thread(target=work, args=(s, t)) for s, t in zip(stores, "ab", strict=True)
    ]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert len(stores[0].get("u", "session-race1")) == 20


@needs_server
def test_workers_starting_together_create_the_tables_once(state_dsn):
    with connect(ADMIN_DSN) as conn:
        conn.autocommit = True
        conn.execute('DROP DATABASE IF EXISTS "qm_it_state2" WITH (FORCE)')
        conn.execute('CREATE DATABASE "qm_it_state2"')
    dsn = _dsn("qm_it_state2")
    errors = []

    def start():
        try:
            PgSessionStore(host(dsn)).get("u", "session-boot1")
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=start) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    with connect(ADMIN_DSN) as conn:
        conn.autocommit = True
        conn.execute('DROP DATABASE IF EXISTS "qm_it_state2" WITH (FORCE)')
    assert not errors
