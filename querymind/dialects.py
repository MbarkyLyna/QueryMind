"""Gold queries and few-shot examples are written once, in SQLite, and transpiled."""

import sqlglot


def to_dialect(sql: str, dialect: str) -> str:
    """Translate SQLite SQL to the target dialect (identity for SQLite)."""
    if dialect == "sqlite":
        return sql
    return sqlglot.transpile(sql, read="sqlite", write=dialect)[0]
