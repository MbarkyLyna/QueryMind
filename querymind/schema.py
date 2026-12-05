"""Schema introspection and role-visible schema.

`Access` maps table -> allowed columns. It is the single object shared by the
prompt builder, the validator and the database authorizer, so the model, the
validator and the engine can never disagree about what a role may see.
"""

import sqlite3
import time
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from querymind.engines import dialect_of, is_postgres, pg_role_name

Access = Mapping[str, frozenset[str]]  # lower-case table -> lower-case allowed columns

SAMPLE_MAX_DISTINCT = 12
_TEXT_HINTS = ("CHAR", "TEXT", "CLOB")  # SQLite text affinity (NVARCHAR, VARCHAR, ...)


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    pk: bool
    fk: str | None  # "table.column" or None


@dataclass(frozen=True)
class DbSchema:
    tables: Mapping[str, tuple[Column, ...]]  # lower-case table name -> columns
    ddl: Mapping[str, str]
    samples: Mapping[tuple[str, str], tuple[str, ...]]  # (table, column) -> sample values
    dialect: str = "sqlite"

    @property
    def table_names(self) -> frozenset[str]:
        return frozenset(self.tables)


@lru_cache(maxsize=8)
def _load(db_path: str, mtime: float) -> DbSchema:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT name, sql FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        tables, ddl, samples = {}, {}, {}
        for name, sql in rows:
            tname = name.lower()
            fks = {
                r[3]: f"{r[2]}.{r[4]}" for r in conn.execute(f'PRAGMA foreign_key_list("{name}")')
            }
            cols = tuple(
                Column(r[1].lower(), (r[2] or "").upper(), bool(r[5]), fks.get(r[1]))
                for r in conn.execute(f'PRAGMA table_info("{name}")')
            )
            tables[tname], ddl[tname] = cols, sql or ""
            for col in cols:
                if not any(h in col.type for h in _TEXT_HINTS) or col.pk:
                    continue
                vals = [
                    r[0]
                    for r in conn.execute(
                        f'SELECT DISTINCT "{col.name}" FROM "{name}" '
                        f'WHERE "{col.name}" IS NOT NULL LIMIT {SAMPLE_MAX_DISTINCT + 1}'
                    )
                ]
                # Only low-cardinality columns are useful as value hints (status, country...).
                if 0 < len(vals) <= SAMPLE_MAX_DISTINCT:
                    samples[(tname, col.name)] = tuple(sorted(str(v) for v in vals))
        return DbSchema(tables, ddl, samples, dialect_of(db_path))
    finally:
        conn.close()


_PG_COLUMNS = """
SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod),
       COALESCE(a.attnum = ANY(i.indkey), false) AS is_pk
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
LEFT JOIN pg_index i ON i.indrelid = c.oid AND i.indisprimary
WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
ORDER BY c.relname, a.attnum
"""

_PG_FKS = """
SELECT cl.relname, att.attname, fcl.relname, fatt.attname
FROM pg_constraint con
JOIN pg_class cl ON cl.oid = con.conrelid
JOIN pg_namespace n ON n.oid = cl.relnamespace
JOIN pg_class fcl ON fcl.oid = con.confrelid
CROSS JOIN LATERAL unnest(con.conkey, con.confkey) AS k(ck, fk)
JOIN pg_attribute att ON att.attrelid = con.conrelid AND att.attnum = k.ck
JOIN pg_attribute fatt ON fatt.attrelid = con.confrelid AND fatt.attnum = k.fk
WHERE con.contype = 'f' AND n.nspname = 'public'
"""


def _load_pg(dsn: str) -> DbSchema:
    """Introspect via pg_catalog, which every role can read regardless of table privileges."""
    from querymind.pgtools import connect

    with connect(dsn) as conn:
        conn.read_only = True
        fks = {(t, c): f"{ft}.{fc}" for t, c, ft, fc in conn.execute(_PG_FKS).fetchall()}
        tables: dict[str, list[Column]] = {}
        for table, col, typ, is_pk in conn.execute(_PG_COLUMNS).fetchall():
            tables.setdefault(table.lower(), []).append(
                Column(col.lower(), typ.upper(), bool(is_pk), fks.get((table, col)))
            )
        samples: dict[tuple[str, str], tuple[str, ...]] = {}
        try:  # value hints are read with the admin role; they are filtered per role when rendered
            conn.execute(f'SET LOCAL ROLE "{pg_role_name("admin")}"')
            for table, cols in tables.items():
                for col in cols:
                    if col.pk or not any(h in col.type for h in _TEXT_HINTS):
                        continue
                    vals = [
                        r[0]
                        for r in conn.execute(
                            f'SELECT DISTINCT "{col.name}" FROM "{table}" '
                            f'WHERE "{col.name}" IS NOT NULL LIMIT {SAMPLE_MAX_DISTINCT + 1}'
                        )
                    ]
                    if 0 < len(vals) <= SAMPLE_MAX_DISTINCT:
                        samples[(table, col.name)] = tuple(sorted(str(v) for v in vals))
        except Exception:  # no admin role configured: the prompt simply has no value hints
            samples = {}
        conn.rollback()
    return DbSchema({t: tuple(c) for t, c in tables.items()}, {}, samples, "postgres")


@lru_cache(maxsize=8)
def _load_pg_cached(dsn: str, minute: int) -> DbSchema:
    return _load_pg(dsn)


def load_schema(target: str) -> DbSchema:
    if is_postgres(target):
        return _load_pg_cached(target, int(time.time() // 60))
    return _load(target, Path(target).stat().st_mtime)


def resolve_access(spec: Mapping[str, frozenset[str] | None], schema: DbSchema) -> dict:
    """Turn a role spec (None = every column) into concrete table -> columns."""
    out: dict[str, frozenset[str]] = {}
    for table, cols in spec.items():
        if table not in schema.tables:
            continue
        existing = {c.name for c in schema.tables[table]}
        out[table] = frozenset(existing if cols is None else existing & cols)
    return out


@lru_cache(maxsize=4)
def load_notes(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        return {}
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def _lower_keys(notes: dict) -> dict:
    """Schema names are matched case-insensitively (SQLite is), so notes keys must be too."""
    out = dict(notes)
    out["tables"] = {str(k).lower(): v for k, v in (notes.get("tables") or {}).items()}
    out["columns"] = {
        str(t).lower(): {str(c).lower(): v for c, v in (cols or {}).items()}
        for t, cols in (notes.get("columns") or {}).items()
    }
    return out


def render_schema(schema: DbSchema, access: Access, notes_path: str | None, detailed: bool) -> str:
    """Render only what `access` allows. detailed=False is the bare DDL-style baseline."""
    notes = _lower_keys(load_notes(notes_path)) if (detailed and notes_path) else {}
    blocks = []
    for table in sorted(access):
        allowed = access[table]
        cols = [c for c in schema.tables[table] if c.name in allowed]
        if not detailed:
            lines = [f"  {c.name} {c.type}" for c in cols]
            blocks.append(f"CREATE TABLE {table} (\n" + ",\n".join(lines) + "\n);")
            continue
        header = f"TABLE {table}"
        if desc := (notes.get("tables") or {}).get(table):
            header += f" -- {desc}"
        lines = [header]
        col_notes = (notes.get("columns") or {}).get(table) or {}
        for c in cols:
            parts = [f"  {c.name} {c.type}"]
            if c.pk:
                parts.append("PRIMARY KEY")
            if c.fk and c.fk.split(".")[0].lower() in access:
                parts.append(f"-> {c.fk}")
            line = " ".join(parts)
            extras = []
            if note := col_notes.get(c.name):
                extras.append(note)
            if vals := schema.samples.get((table, c.name)):
                extras.append("values: " + ", ".join(vals))
            if extras:
                line += "  -- " + "; ".join(extras)
            lines.append(line)
        blocks.append("\n".join(lines))
    if detailed and (rules := notes.get("business_rules")):
        shown = []
        for rule in rules:
            text, needs = (
                (rule, []) if isinstance(rule, str) else (rule["rule"], rule.get("tables", []))
            )
            if all(t.lower() in access for t in needs):  # never mention a table the role cannot see
                shown.append(text)
        if shown:
            blocks.append("BUSINESS RULES\n" + "\n".join(f"- {r}" for r in shown))
    return "\n\n".join(blocks)
