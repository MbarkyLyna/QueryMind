"""Tiny in-memory sliding-window rate limiter (single process)."""

import threading
import time
from collections import defaultdict, deque


class RateLimiter:
    def __init__(self, limit: int, window: float = 60.0) -> None:
        self.limit, self.window = limit, window
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def retry_after(self, key: str) -> int | None:
        """Seconds to wait if `key` is over the limit, else None. limit <= 0 disables."""
        if self.limit <= 0:
            return None
        now = time.monotonic()
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                return None
            while hits and now - hits[0] > self.window:
                hits.popleft()
            if not hits:
                del self._hits[key]  # a key that went quiet must not stay in memory forever
                return None
            if len(hits) >= self.limit:
                return max(1, int(self.window - (now - hits[0])) + 1)
        return None

    def record(self, key: str) -> None:
        with self._lock:
            self._hits[key].append(time.monotonic())

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()


def make_limiter(scope: str, limit: int):
    """Durable limiter (shared by workers, survives restarts) when STATE_DB is set, else memory."""
    from querymind.config import settings

    if settings.state_db:
        from querymind.state import SqliteRateLimiter, shared_db

        return SqliteRateLimiter(shared_db(settings.state_db), scope, limit)
    return RateLimiter(limit)
