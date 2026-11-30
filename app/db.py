"""Database execution with defense in depth.

Even if the validator had a bug, the connection itself is:
  - opened read-only at the file level
  - set to query_only
  - guarded by a SQLite authorizer that only allows reads on whitelisted tables
  - limited in time and in number of rows returned
"""
import sqlite3
import time

from app.config import settings

# Kept here (not imported from the validator) so this module has no dependency on sqlglot.
BLOCKED_FUNCTIONS = {"load_extension", "readfile", "writefile", "edit", "fts3_tokenizer"}


class ExecutionError(Exception):
    pass


def _make_authorizer(allowed_tables: set[str]):
    allowed = {t.lower() for t in allowed_tables}

    def authorizer(action, arg1, arg2, db_name, source):
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            if arg1 and arg1.lower() in allowed:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION:
            if arg2 and arg2.lower() in BLOCKED_FUNCTIONS:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    return authorizer


def get_schema_ddl(db_path: str, tables: set[str]) -> str:
    """Return CREATE TABLE statements for the allowed tables only."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'table' ORDER BY name"
        ).fetchall()
    finally:
        conn.close()
    allowed = {t.lower() for t in tables}
    return "\n\n".join(sql for name, sql in rows if name.lower() in allowed and sql)


def execute_readonly(
    sql: str,
    allowed_tables: set[str],
    db_path: str | None = None,
    max_rows: int | None = None,
    timeout: float | None = None,
) -> dict:
    db_path = db_path or settings.db_path
    max_rows = max_rows or settings.max_rows
    timeout = timeout or settings.query_timeout

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only = ON")
        conn.set_authorizer(_make_authorizer(allowed_tables))

        deadline = time.monotonic() + timeout
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)

        try:
            cursor = conn.execute(sql)
            rows = cursor.fetchmany(max_rows + 1)
            columns = [d[0] for d in cursor.description] if cursor.description else []
        except sqlite3.Error as exc:
            raise ExecutionError(f"Execution failed: {exc}") from exc
    finally:
        conn.close()

    truncated = len(rows) > max_rows
    return {
        "columns": columns,
        "rows": [list(r) for r in rows[:max_rows]],
        "truncated": truncated,
    }
