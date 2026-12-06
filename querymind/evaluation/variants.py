"""Altered copies of the evaluation database, and scoring an answer against all of them.

On a small database a wrong query can return the right answer by chance: the same single
count, the same top row. Removing a random share of the rows (30 % by default) changes the true
answers, and a query that only matched by coincidence stops matching. An answer is therefore
correct only if its result matches the gold result on the real database and on every copy.

A copy must be a database the schema allows. Deleting rows table by table would leave invoices
whose customer is gone, and then an unnecessary `JOIN Customer` would look wrong although it
changes nothing on any valid database. So after the random removal the foreign keys are repaired:
a row that points at a removed row is removed too, unless the reference is nullable, in which
case it is set to NULL (NULL is a legal value there, and a query that silently drops such rows
with an inner join is genuinely different from one that keeps them).

One thing has to be handled or the check punishes correct answers: ties. After rows are removed,
`ORDER BY revenue DESC LIMIT 5` may have two rows tied for fifth place, and two correct queries
may legitimately pick different ones. Before comparing, the gold query is re-run with its ties
broken in opposite directions. If that changes its result, the copy cannot tell right from wrong
for that question. If different rows come back (a LIMIT cuts through the tie) the copy is
skipped; if only the order of the tied rows changes, the answer is compared as an unordered set.
"""

import contextlib
import random
import sqlite3
import tempfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import sqlglot
from sqlglot import exp

from querymind.compare import results_match
from querymind.db import ExecutionError, execute_readonly
from querymind.engines import is_postgres
from querymind.schema import Access

MAX_ROWS = 100_000
TIMEOUT = 30


class VariantError(RuntimeError):
    """The altered copies could not be built."""


@dataclass(frozen=True)
class VariantSpec:
    count: int = 3  # altered copies; 0 = score on the real database only
    fraction: float = 0.3  # share of each table's rows removed before the foreign keys are repaired
    seed: int = 1  # copy i uses seed + i, so a run is reproducible
    min_rows: int = 30  # smaller (lookup) tables are kept whole: see _thin_sqlite
    admin_dsn: str | None = None  # PostgreSQL only: a superuser, to create the copies

    def __post_init__(self) -> None:
        if self.count < 0:
            raise ValueError("count must be >= 0")
        if not 0 < self.fraction < 1:
            raise ValueError("fraction must be between 0 and 1 (exclusive)")
        if self.min_rows < 0:
            raise ValueError("min_rows must be >= 0")


@dataclass(frozen=True)
class Verdict:
    original: bool  # lenient match on the real database only (the old scoring)
    lenient: bool  # lenient match on the real database and on every checked copy
    strict: bool  # the same, with columns required in the gold order
    checked: int  # copies that took part
    skipped: int  # copies skipped because the gold result there depends on a tie


# --------------------------------------------------------------------------- building the copies
def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


@dataclass(frozen=True)
class _ForeignKey:
    child: str
    cols: tuple[str, ...]
    parent: str
    parent_cols: tuple[str, ...]
    nullable: bool  # every child column may be NULL: repair by clearing it, not by deleting


def _repair_sql(fk: _ForeignKey, qualify=_quote) -> str:
    """One statement that fixes the rows of `fk.child` whose reference no longer resolves."""
    child, parent = qualify(fk.child), qualify(fk.parent)
    present = " AND ".join(f"{_quote(c)} IS NOT NULL" for c in fk.cols)  # MATCH SIMPLE
    same = " AND ".join(
        f"p.{_quote(pc)} = {child}.{_quote(c)}"
        for c, pc in zip(fk.cols, fk.parent_cols, strict=True)
    )
    orphan = f"{present} AND NOT EXISTS (SELECT 1 FROM {parent} AS p WHERE {same})"
    if fk.nullable:
        clear = ", ".join(f"{_quote(c)} = NULL" for c in fk.cols)
        return f"UPDATE {child} SET {clear} WHERE {orphan}"
    return f"DELETE FROM {child} WHERE {orphan}"


def _repair_until_stable(fks: list[_ForeignKey], execute, qualify=_quote) -> None:
    """Deleting a row can orphan its children's children: repeat until nothing changes."""
    for _ in range(1000):
        if not sum(execute(_repair_sql(fk, qualify)) for fk in fks):
            return
    raise VariantError("Foreign keys could not be repaired (cyclic references?).")


def _sqlite_foreign_keys(conn: sqlite3.Connection, tables: list[str]) -> list[_ForeignKey]:
    fks = []
    for table in tables:
        columns = {r[1]: r for r in conn.execute(f"PRAGMA table_info({_quote(table)})")}
        groups: dict[int, list] = {}
        for row in conn.execute(f"PRAGMA foreign_key_list({_quote(table)})"):
            groups.setdefault(row[0], []).append(row)  # id, seq, table, from, to, ...
        for rows in groups.values():
            rows.sort(key=lambda r: r[1])
            parent = rows[0][2]
            cols = tuple(r[3] for r in rows)
            if any(r[4] is None for r in rows):  # "REFERENCES parent" means its primary key
                pk = [c for c in conn.execute(f"PRAGMA table_info({_quote(parent)})") if c[5]]
                parent_cols = tuple(c[1] for c in sorted(pk, key=lambda c: c[5]))
            else:
                parent_cols = tuple(r[4] for r in rows)
            nullable = all(not columns[c][3] and not columns[c][5] for c in cols)
            fks.append(_ForeignKey(table, cols, parent, parent_cols, nullable))
    return fks


def _thin_sqlite(source: str, dest: Path, spec: VariantSpec, seed: int) -> None:
    """Copy `source`, remove `spec.fraction` of the rows of every table with at least
    `spec.min_rows` rows, then repair the foreign keys. A table of a handful of rows (a media
    type, a genre) is kept whole: removing one of five rows would take an arbitrary, possibly
    dominant, part of everything that refers to it along."""
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        src.close()
    try:
        tables = sorted(
            r[0]
            for r in dst.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        )
        rng = random.Random(seed)
        for table in tables:
            try:
                rowids = [r[0] for r in dst.execute(f"SELECT rowid FROM {_quote(table)}")]
            except sqlite3.OperationalError as exc:  # WITHOUT ROWID
                raise VariantError(f"Cannot remove rows from {table!r}: {exc}") from exc
            if len(rowids) < spec.min_rows:
                continue
            k = min(round(len(rowids) * spec.fraction), len(rowids) - 1)  # never empty a table
            dst.executemany(
                f"DELETE FROM {_quote(table)} WHERE rowid = ?",
                [(r,) for r in rng.sample(rowids, k)],
            )
        _repair_until_stable(
            _sqlite_foreign_keys(dst, tables), lambda stmt: dst.execute(stmt).rowcount
        )
        dst.commit()
    finally:
        dst.close()


@contextlib.contextmanager
def _sqlite_variants(source: str, spec: VariantSpec) -> Iterator[list[str]]:
    with tempfile.TemporaryDirectory(prefix="querymind_variants_") as tmp:
        paths = []
        for i in range(spec.count):
            path = Path(tmp) / f"variant{i + 1}.db"
            _thin_sqlite(source, path, spec, spec.seed + i)
            paths.append(str(path))
        yield paths


def _with_database(dsn: str, name: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit((parts.scheme, parts.netloc, "/" + name, parts.query, ""))


def _postgres_foreign_keys(conn) -> list[_ForeignKey]:
    def names(rel: str, keys: str) -> str:  # the columns of a constraint, in constraint order
        return (
            f"ARRAY(SELECT a.attname::text FROM unnest(con.{keys}) WITH ORDINALITY AS k(n, o) "
            f"JOIN pg_attribute a ON a.attrelid = con.{rel} AND a.attnum = k.n ORDER BY k.o)"
        )

    rows = conn.execute(
        f"""
        SELECT child.relname, {names("conrelid", "conkey")},
               parent.relname, {names("confrelid", "confkey")},
               NOT EXISTS (SELECT 1 FROM pg_attribute a
                           WHERE a.attrelid = con.conrelid AND a.attnum = ANY (con.conkey)
                             AND a.attnotnull)
        FROM pg_constraint con
        JOIN pg_class child ON child.oid = con.conrelid
        JOIN pg_class parent ON parent.oid = con.confrelid
        JOIN pg_namespace n ON n.oid = child.relnamespace
        WHERE con.contype = 'f' AND n.nspname = 'public'
        ORDER BY child.relname, con.conname
        """
    ).fetchall()
    return [_ForeignKey(c, tuple(cc), p, tuple(pc), bool(nul)) for c, cc, p, pc, nul in rows]


def _thin_postgres(admin_dsn: str, name: str, spec: VariantSpec, salt: str) -> None:
    from psycopg import sql

    from querymind.pgtools import connect

    with connect(_with_database(admin_dsn, name)) as conn:
        conn.execute("SET session_replication_role = replica")  # a superuser may skip FK checks
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
            )
        ]
        for table in tables:
            ident = sql.Identifier("public", table)
            n = conn.execute(sql.SQL("SELECT count(*) FROM {}").format(ident)).fetchone()[0]
            k = min(round(n * spec.fraction), max(n - 1, 0)) if n >= spec.min_rows else 0
            if k:  # the k rows with the smallest hash: deterministic for the same data and salt
                conn.execute(
                    sql.SQL(
                        "DELETE FROM {t} WHERE ctid IN "
                        "(SELECT ctid FROM {t} AS r ORDER BY md5(r::text || %s) LIMIT %s)"
                    ).format(t=ident),
                    (salt, k),
                )
        _repair_until_stable(
            _postgres_foreign_keys(conn),
            lambda stmt: conn.execute(stmt).rowcount,
            lambda name: sql.Identifier("public", name).as_string(conn),
        )
        conn.commit()


@contextlib.contextmanager
def _postgres_variants(dsn: str, spec: VariantSpec) -> Iterator[list[str]]:
    """Copy the database (CREATE DATABASE ... TEMPLATE keeps tables, grants and policies)."""
    if not spec.admin_dsn:
        raise VariantError(
            "Altered copies of a PostgreSQL database need a superuser connection to create "
            "them: pass --variant-admin-dsn postgresql://postgres:<password>@localhost:5432/postgres "
            "(or --variants 0 to score on the real database only)."
        )
    import psycopg
    from psycopg import sql

    from querymind.pgtools import connect

    base = urlsplit(dsn).path.lstrip("/")
    names = [f"{base}_qmvariant{i + 1}" for i in range(spec.count)]
    drop = sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)")
    admin = connect(_with_database(spec.admin_dsn, "postgres"))
    admin.autocommit = True
    made: list[str] = []
    try:
        for i, name in enumerate(names):
            admin.execute(drop.format(sql.Identifier(name)))
            made.append(name)
            try:
                admin.execute(
                    sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                        sql.Identifier(name), sql.Identifier(base)
                    )
                )
            except psycopg.errors.ObjectInUse as exc:
                raise VariantError(
                    f"Cannot copy {base!r} while other sessions are connected to it "
                    "(stop the web app, or any open psql/pgAdmin session, and retry)."
                ) from exc
            _thin_postgres(spec.admin_dsn, name, spec, f"{spec.seed + i}")
        yield [_with_database(dsn, n) for n in names]
    finally:
        for name in made:  # a copy that survives is dropped at the start of the next run
            with contextlib.suppress(Exception):
                admin.execute(drop.format(sql.Identifier(name)))
        admin.close()


@contextlib.contextmanager
def variant_databases(target: str, spec: VariantSpec) -> Iterator[list[str]]:
    """Yield the targets (SQLite paths or PostgreSQL DSNs) of `spec.count` altered copies."""
    if spec.count == 0:
        yield []
    elif is_postgres(target):
        with _postgres_variants(target, spec) as targets:
            yield targets
    else:
        with _sqlite_variants(target, spec) as targets:
            yield targets


# ------------------------------------------------------------------------------ judging answers
def _run(sql: str, access: Access, target: str, role: str | None) -> list:
    out = execute_readonly(sql, access, target, max_rows=MAX_ROWS, timeout=TIMEOUT, role=role)
    return out["rows"]


def tie_probes(gold_sql: str, width: int, dialect: str) -> tuple[str, str, bool] | None:
    """The gold query with every output column appended to its ORDER BY, ascending and then
    descending, plus whether it has a LIMIT. None if it has no top-level ORDER BY."""
    tree = sqlglot.parse_one(gold_sql, read=dialect)
    order = tree.args.get("order") if isinstance(tree, exp.Select | exp.Union) else None
    if order is None:
        return None

    def broken(desc: bool) -> str:
        copy = tree.copy()
        keys = [e.copy() for e in order.expressions]
        keys += [exp.Ordered(this=exp.Literal.number(i + 1), desc=desc) for i in range(width)]
        copy.set("order", exp.Order(expressions=keys))
        return copy.sql(dialect=dialect)

    return broken(False), broken(True), tree.args.get("limit") is not None


def tie_effect(
    gold_sql: str, width: int, dialect: str, access: Access, target: str, role: str | None
) -> str:
    """How much the gold result on this database depends on how ties are broken:
    "none"  - not at all;
    "order" - only the order of tied rows (the set of rows is the same);
    "set"   - which rows are returned (a LIMIT cuts through a group of tied rows).
    A probe that cannot run is treated as a tie, so that doubt never becomes a false failure."""
    probes = tie_probes(gold_sql, width, dialect)
    if probes is None:
        return "none"
    asc, desc, limited = probes
    try:
        a, d = _run(asc, access, target, role), _run(desc, access, target, role)
    except ExecutionError:
        return "set" if limited else "order"
    if results_match(a, d, True, strict=True):
        return "none"
    return "order" if results_match(a, d, False, strict=True) else "set"


def judge(
    gold_sql: str,
    pred_sql: str,
    gold_rows: list,
    pred_rows: list,
    ordered: bool,
    dialect: str,
    access: Access,
    variants: Sequence[str] = (),
    role: str | None = None,
) -> Verdict:
    """Compare on the real database (rows already in hand), then on every altered copy."""
    original = results_match(gold_rows, pred_rows, ordered)
    if not original:
        return Verdict(False, False, False, 0, 0)
    strict = results_match(gold_rows, pred_rows, ordered, strict=True)
    width = len(gold_rows[0]) if gold_rows else len(pred_rows[0]) if pred_rows else 1
    has_order = tie_probes(gold_sql, width, dialect) is not None
    checked = skipped = 0
    for target in variants:
        try:
            gold = _run(gold_sql, access, target, role)
        except ExecutionError:
            skipped += 1  # the gold query itself cannot run here: nothing to compare against
            continue
        use_order = ordered
        if has_order:
            effect = tie_effect(
                gold_sql, len(gold[0]) if gold else width, dialect, access, target, role
            )
            if effect == "set":  # which rows survive a LIMIT is arbitrary on this copy
                skipped += 1
                continue
            use_order = ordered and effect == "none"  # the order of tied rows is arbitrary
        checked += 1
        try:
            pred = _run(pred_sql, access, target, role)
        except ExecutionError:
            return Verdict(True, False, False, checked, skipped)
        if not results_match(gold, pred, use_order):
            return Verdict(True, False, False, checked, skipped)
        strict = strict and results_match(gold, pred, use_order, strict=True)
    return Verdict(True, True, strict, checked, skipped)
