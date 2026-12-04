"""Schema introspection and role-visible schema.

`Access` maps table -> allowed columns. It is the single object shared by the
prompt builder, the validator and the database authorizer, so the model, the
validator and the engine can never disagree about what a role may see.
"""

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

Access = Mapping[str, frozenset[str]]  # lower-case table -> lower-case allowed columns

SAMPLE_MAX_DISTINCT = 12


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
                if col.type != "TEXT" or col.pk:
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
        return DbSchema(tables, ddl, samples)
    finally:
        conn.close()


def load_schema(db_path: str) -> DbSchema:
    return _load(db_path, Path(db_path).stat().st_mtime)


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
def _load_notes(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        return {}
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def render_schema(schema: DbSchema, access: Access, notes_path: str | None, detailed: bool) -> str:
    """Render only what `access` allows. detailed=False is the bare DDL-style baseline."""
    notes = _load_notes(notes_path) if (detailed and notes_path) else {}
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
    if detailed and (rel := notes.get("business_rules")):
        blocks.append("BUSINESS RULES\n" + "\n".join(f"- {r}" for r in rel))
    return "\n\n".join(blocks)
