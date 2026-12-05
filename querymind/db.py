"""Database execution with defense in depth.

Even if the validator had a bug, the connection itself is:
  - opened read-only at the file level, with query_only set
  - guarded by a SQLite authorizer that allows reads only on whitelisted
    tables AND columns, and denies dangerous functions
  - limited in time, in rows, in size per value and in total result size
"""

import re
import sqlite3
import time
from collections.abc import Mapping
from decimal import Decimal

from querymind.config import settings
from querymind.engines import is_postgres, pg_role_name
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
    role: str | None = None,
    attrs: Mapping[str, str] | None = None,
) -> dict:
    """Run a validated SELECT in the sandbox. `role` is required for PostgreSQL, where the
    database itself enforces that role's table and column privileges. `attrs` (PostgreSQL:
    `qm.<name>` -> value) are the user's attributes that the role's row-level policies read."""
    db_path = db_path or settings.db_path
    max_rows = max_rows or settings.max_rows
    timeout = timeout or settings.query_timeout
    max_value_bytes = max_value_bytes or settings.max_value_bytes
    max_result_bytes = max_result_bytes or settings.max_result_bytes
    if is_postgres(db_path):
        if not role:
            raise ValueError("A role is required to query PostgreSQL.")
        return _execute_postgres(sql, db_path, role, max_rows, timeout, max_result_bytes, attrs)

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


def _pg_value(value):
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes | bytearray | memoryview):
        return f"<blob {len(value)} bytes>"
    if isinstance(value, list | tuple):
        return [_pg_value(v) for v in value]
    return str(value)  # dates, timestamps, intervals, UUIDs ...


_SETTING_NAME = re.compile(r"^qm\.[A-Za-z_]\w*$")


def _execute_postgres(
    sql: str,
    dsn: str,
    role: str,
    max_rows: int,
    timeout: float,
    max_result_bytes: int,
    attrs: Mapping[str, str] | None = None,
) -> dict:
    import psycopg
    from psycopg import sql as pgsql

    from querymind.pgtools import connect

    conn = connect(dsn)
    try:
        conn.read_only = True  # the whole transaction is read-only
        conn.execute(pgsql.SQL("SET LOCAL ROLE {}").format(pgsql.Identifier(pg_role_name(role))))
        conn.execute(f"SET LOCAL statement_timeout = {int(timeout * 1000)}")
        conn.execute("SET LOCAL lock_timeout = 1000")
        for name, value in (attrs or {}).items():  # read by the role's row-level-security policies
            if not _SETTING_NAME.match(name):
                raise ValueError(f"Invalid setting name {name!r}.")
            conn.execute("SELECT set_config(%s, %s, true)", (name, str(value)))
        try:
            with conn.cursor(name="querymind") as cur:  # server-side: rows are streamed, not loaded
                cur.execute(sql)
                columns = [d.name for d in cur.description] if cur.description else []
                raw = cur.fetchmany(max_rows + 1)
        except psycopg.errors.QueryCanceled as exc:
            raise ExecutionError(f"Query timed out after {timeout:g}s.") from exc
        except psycopg.Error as exc:
            first_line = (
                str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            )
            raise ExecutionError(f"Execution failed: {first_line}") from exc
    finally:
        try:
            conn.rollback()
        finally:
            conn.close()

    rows = [[_pg_value(v) for v in r] for r in raw]
    if sum(_size(v) for r in rows for v in r) > max_result_bytes:
        raise ExecutionError("Result too large.")
    return {"columns": columns, "rows": rows[:max_rows], "truncated": len(rows) > max_rows}
