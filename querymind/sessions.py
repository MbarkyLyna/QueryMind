"""Short in-memory conversation history so follow-ups like "now only France" work."""

import re
import threading
import time
from collections import OrderedDict

SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class SessionStore:
    def __init__(self, max_turns: int = 3, ttl: float = 3600, max_sessions: int = 1000):
        self.max_turns, self.ttl, self.max_sessions = max_turns, ttl, max_sessions
        self._data: OrderedDict[tuple[str, str], tuple[float, list[tuple[str, str]]]] = (
            OrderedDict()
        )
        self._lock = threading.Lock()

    def get(self, user: str, session_id: str | None) -> list[tuple[str, str]]:
        if not session_id:
            return []
        with self._lock:
            entry = self._data.get((user, session_id))
            if entry is None or time.monotonic() - entry[0] > self.ttl:
                self._data.pop((user, session_id), None)
                return []
            return list(entry[1])

    def add(self, user: str, session_id: str | None, question: str, sql: str) -> None:
        if not session_id or self.max_turns <= 0:
            return
        key = (user, session_id)
        with self._lock:
            turns = self._data.pop(key, (0, []))[1]
            turns.append((question, sql))
            self._data[key] = (time.monotonic(), turns[-self.max_turns :])
            while len(self._data) > self.max_sessions:
                self._data.popitem(last=False)

    def clear(self, user: str, session_id: str) -> None:
        with self._lock:
            self._data.pop((user, session_id), None)

    def clear_all(self) -> None:
        with self._lock:
            self._data.clear()


def make_session_store(max_turns: int):
    """Durable store when STATE_DB is set (survives restarts, shared by workers), else memory."""
    from querymind.config import settings

    if settings.state_db:
        from querymind.state import SqliteSessionStore, shared_db

        return SqliteSessionStore(shared_db(settings.state_db), max_turns=max_turns)
    return SessionStore(max_turns=max_turns)
