"""Database execution with defense in depth.

Even if the validator had a bug, the connection itself is:
  - opened read-only at the file level, with query_only set
  - guarded by a SQLite authorizer that allows reads only on whitelisted
    tables AND columns, and denies dangerous functions
  - limited in time, in rows, in size per value and in total result size
"""

import sqlite3
import time

from querymind.config import settings
from querymind.schema import Access

# Kept here (not imported from the validator) so this layer has no sqlglot dependency.
BLOCKED_FUNCTIONS = frozenset(
    {"load_extension", "readfile", "writefile", "edit", "fts3_tokenizer", "zeroblob", "randomblob"}
)


class ExecutionError(Exception):
    pass


def _make_authorizer(access: Access):
    allowed = {t.lower(): {c.lower() for c in cols} for t, cols in access.items()}

    def authorizer(action, arg1, arg2, db_name, source):
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            cols = allowed.get((arg1 or "").lower())
            if cols is not None and (not arg2 or arg2.lower() in cols):
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION:
            if arg2 and arg2.lower() in BLOCKED_FUNCTIONS:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    return authorizer


def _jsonable(value):
    if isinstance(value, bytes | bytearray | memoryview):
        return f"<blob {len(value)} bytes>"
    return value


def _size(value) -> int:
    if isinstance(value, str | bytes | bytearray):
        return len(value)
    return 8


def execute_readonly(
    sql: str,
    access: Access,
    db_path: str | None = None,
    max_rows: int | None = None,
    timeout: float | None = None,
    max_value_bytes: int | None = None,
    max_result_bytes: int | None = None,
) -> dict:
    db_path = db_path or settings.db_path
    max_rows = max_rows or settings.max_rows
    timeout = timeout or settings.query_timeout
    max_value_bytes = max_value_bytes or settings.max_value_bytes
    max_result_bytes = max_result_bytes or settings.max_result_bytes

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only = ON")
        # Caps any single string/blob (and the SQL text) so one value cannot eat memory.
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, max_value_bytes)
        conn.set_authorizer(_make_authorizer(access))

        deadline = time.monotonic() + timeout
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)

        try:
            cursor = conn.execute(sql)
            raw = cursor.fetchmany(max_rows + 1)
            columns = [d[0] for d in cursor.description] if cursor.description else []
        except sqlite3.Error as exc:
            if "interrupted" in str(exc).lower():
                raise ExecutionError(f"Query timed out after {timeout:g}s.") from exc
            raise ExecutionError(f"Execution failed: {exc}") from exc
    finally:
        conn.close()

    if sum(_size(v) for r in raw for v in r) > max_result_bytes:
        raise ExecutionError("Result too large.")

    truncated = len(raw) > max_rows
    return {
        "columns": columns,
        "rows": [[_jsonable(v) for v in r] for r in raw[:max_rows]],
        "truncated": truncated,
    }
