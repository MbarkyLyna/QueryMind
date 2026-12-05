"""PostgreSQL helpers: connection, SQLite -> PostgreSQL migration, and least-privilege roles.

Column-level access is enforced *by the database*: each QueryMind role is a NOLOGIN PostgreSQL
role holding `GRANT SELECT (allowed columns)`. The application logs in as a separate NOINHERIT
role with no privileges of its own and switches (`SET LOCAL ROLE`) per request.
"""

import re
import sqlite3
from pathlib import Path

import yaml

from querymind.engines import pg_role_name
from querymind.rowsecurity import check_predicate, pg_policy_sql


def connect(dsn: str):
    try:
        import psycopg
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "PostgreSQL support needs psycopg: run `uv sync --extra postgres`"
        ) from exc
    return psycopg.connect(dsn, connect_timeout=5)


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def pg_type(declared: str) -> str:
    d = (declared or "").upper().strip()
    if "BIGINT" in d:
        return "BIGINT"
    if "INT" in d:
        return "INTEGER"
    if "DATETIME" in d or "TIMESTAMP" in d:
        return "TIMESTAMP"
    if d == "DATE":
        return "DATE"
    if m := re.match(r"(?:N?VARCHAR|N?CHAR|CHARACTER)\s*\((\d+)\)", d):
        return f"VARCHAR({m.group(1)})"
    if m := re.match(r"(?:NUMERIC|DECIMAL)\s*(\(\d+\s*,\s*\d+\))?", d):
        return "NUMERIC" + (m.group(1) or "")
    if any(k in d for k in ("REAL", "FLOA", "DOUB")):
        return "DOUBLE PRECISION"
    if "BLOB" in d:
        return "BYTEA"
    return "TEXT"


def migrate_sqlite_to_postgres(sqlite_path: str, dsn: str, drop: bool = True) -> dict[str, int]:
    """Copy every table (lower-cased names) with types, primary keys, foreign keys and data."""
    src = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    names = [
        r[0]
        for r in src.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    counts: dict[str, int] = {}
    with connect(dsn) as conn:
        for name in names:
            cols = src.execute(f"PRAGMA table_info({_q(name)})").fetchall()
            if drop:
                conn.execute(f"DROP TABLE IF EXISTS {_q(name.lower())} CASCADE")
            defs = [
                f"{_q(c[1].lower())} {pg_type(c[2])}{' NOT NULL' if c[3] else ''}" for c in cols
            ]
            pks = [_q(c[1].lower()) for c in sorted((c for c in cols if c[5]), key=lambda c: c[5])]
            if pks:
                defs.append(f"PRIMARY KEY ({', '.join(pks)})")
            conn.execute(f"CREATE TABLE {_q(name.lower())} ({', '.join(defs)})")
            rows = src.execute(f"SELECT * FROM {_q(name)}").fetchall()
            if rows:
                marks = ", ".join(["%s"] * len(cols))
                with conn.cursor() as cur:
                    cur.executemany(f"INSERT INTO {_q(name.lower())} VALUES ({marks})", rows)
            counts[name.lower()] = len(rows)
        for name in names:  # foreign keys last, so load order does not matter
            for fk in src.execute(f"PRAGMA foreign_key_list({_q(name)})").fetchall():
                if fk[4] is None:
                    continue
                stmt = (
                    f"ALTER TABLE {_q(name.lower())} ADD FOREIGN KEY ({_q(fk[3].lower())}) "
                    f"REFERENCES {_q(fk[2].lower())} ({_q(fk[4].lower())})"
                )
                try:
                    with conn.transaction():
                        conn.execute(stmt)
                except Exception as exc:  # orphaned legacy data: keep the table, skip the FK
                    print(f"warning: skipped foreign key on {name}.{fk[3]}: {exc}")
        conn.commit()
    src.close()
    return counts


def setup_roles(
    admin_dsn: str,
    access_yaml: str,
    login_role: str = "qm_app",
    login_password: str | None = None,
) -> list[str]:
    """Create one least-privilege role per QueryMind role plus the application login role."""
    data = yaml.safe_load(Path(access_yaml).read_text(encoding="utf-8"))
    created = []
    policies: dict[str, dict[str, str]] = {}  # table -> pg role -> USING expression
    with connect(admin_dsn) as conn:
        existing = {
            r[0]
            for r in conn.execute(
                "SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relkind IN ('r','p')"
            )
        }
        existing_cols = {
            (r[0], r[1])
            for r in conn.execute(
                "SELECT c.relname, a.attname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
                "WHERE n.nspname = 'public' AND c.relkind IN ('r','p')"
            )
        }
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (login_role,)).fetchone():
            conn.execute(f"CREATE ROLE {_q(login_role)} LOGIN NOINHERIT")
        conn.execute(
            f"ALTER ROLE {_q(login_role)} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE"
        )
        # Resource ceilings that a role cannot raise itself (superuser-only settings).
        conn.execute(f"ALTER ROLE {_q(login_role)} SET temp_file_limit = '256MB'")
        conn.execute(f"ALTER ROLE {_q(login_role)} SET statement_timeout = '10s'")
        conn.execute(f"ALTER ROLE {_q(login_role)} SET work_mem = '16MB'")
        conn.execute(f"ALTER ROLE {_q(login_role)} SET idle_in_transaction_session_timeout = '15s'")
        if login_password:
            escaped = login_password.replace("'", "''")
            conn.execute(f"ALTER ROLE {_q(login_role)} PASSWORD '{escaped}'")
        attr_types = _attr_types(data)
        stale = conn.execute(  # policies from an earlier run: rebuilt below
            "SELECT tablename, policyname FROM pg_policies "
            "WHERE schemaname = 'public' AND policyname LIKE 'qm\\_%'"
        ).fetchall()
        for table, policy in stale:
            conn.execute(f"DROP POLICY {_q(policy)} ON {_q(table)}")
        filtered: set[str] = set()
        for role, spec in data["roles"].items():
            rname = pg_role_name(role)
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (rname,)).fetchone():
                conn.execute(f"CREATE ROLE {_q(rname)} NOLOGIN")
            conn.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {_q(rname)}")
            conn.execute(f"GRANT USAGE ON SCHEMA public TO {_q(rname)}")
            for table, rule in spec["tables"].items():
                t = str(table).lower()
                cols, where = rule, None
                if isinstance(rule, dict):
                    cols, where = rule.get("columns", "*"), rule.get("where")
                if where:
                    check_predicate(str(where), t)
                    policies.setdefault(t, {})[rname] = pg_policy_sql(str(where), attr_types)
                    filtered.add(t)
                else:
                    policies.setdefault(t, {}).setdefault(rname, "true")
                if t not in existing:
                    print(f"warning: table {table} (role {role}) does not exist; skipped")
                    continue
                if cols in ("*", None):
                    conn.execute(f"GRANT SELECT ON TABLE {_q(t)} TO {_q(rname)}")
                else:
                    allowed = [str(c).lower() for c in cols if (t, str(c).lower()) in existing_cols]
                    conn.execute(
                        f"GRANT SELECT ({', '.join(_q(c) for c in allowed)}) ON {_q(t)} TO {_q(rname)}"
                    )
            conn.execute(f"GRANT {_q(rname)} TO {_q(login_role)}")
            created.append(rname)
        # Row-level security. Once a table has RLS enabled a role without a policy sees no rows,
        # so every role that can read a filtered table gets a policy (`true` if unfiltered).
        for table in {t for t, _ in stale} | filtered:
            if table not in existing:
                continue
            if table in filtered:
                conn.execute(f"ALTER TABLE {_q(table)} ENABLE ROW LEVEL SECURITY")
                for rname, using in policies[table].items():
                    conn.execute(
                        f"CREATE POLICY {_q('qm_' + rname)} ON {_q(table)} FOR SELECT "
                        f"TO {_q(rname)} USING ({using})"
                    )
            else:
                conn.execute(f"ALTER TABLE {_q(table)} DISABLE ROW LEVEL SECURITY")
        conn.commit()
    return created


def _attr_types(data: dict) -> dict[str, type]:
    """Type of each user attribute (it decides the cast in the policy); users must agree."""
    types: dict[str, type] = {}
    for name, info in data["users"].items():
        for attr, value in (info.get("attrs") or {}).items():
            if not isinstance(value, bool | int | float | str):
                raise ValueError(f"Attribute '{attr}' of {name} must be text, number or boolean.")
            if types.setdefault(attr, type(value)) is not type(value):
                raise ValueError(f"Attribute '{attr}' has different types across users.")
    return types
