"""SQL validation: the first security layer (the database authorizer is the second).

The LLM output is never trusted. A query is accepted only if it:
  1. parses as exactly one statement
  2. is a SELECT (or UNION / INTERSECT / EXCEPT of SELECTs)
  3. contains no write or DDL node anywhere in the tree
  4. reads only tables the role may see, with no table-valued functions
  5. defines no CTE that shadows a real table (a CTE named like a forbidden table
     would otherwise hide a reference to it)
  6. reads only columns the role may see: the query is *qualified* against the
     role's visible schema, so `SELECT *` is expanded to allowed columns only and a
     reference to a restricted or unknown column fails
  7. calls no dangerous function
  8. (PostgreSQL) cannot grow a string without bound: stacked concatenations are measured
     (`growth_bits`) and refused above MAX_AMPLIFY_DEPTH bits

If the query uses `*`, the star-expanded (qualified) SQL is returned and is exactly what
runs. Otherwise the original query is returned unchanged, so output column names stay
as the model wrote them. The database authorizer enforces columns in both cases.
"""

import math

import sqlglot
from sqlglot import exp
from sqlglot.errors import OptimizeError, SqlglotError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.qualify_columns import qualify_columns, validate_qualify_columns
from sqlglot.optimizer.qualify_tables import qualify_tables
from sqlglot.optimizer.scope import Scope, build_scope, walk_in_scope

from querymind.config import settings
from querymind.schema import Access, DbSchema

MAX_SQL_CHARS = 20_000  # no legitimate question needs more, and it bounds every expression below

ALLOWED_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)

FORBIDDEN_NODES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.Merge,
    exp.Command,
)

# Functions that read files, run arbitrary SQL text, change session state, sleep, or allocate
# arbitrary memory in one call. (zeroblob / repeat / lpad can build a gigabyte value.)
BLOCKED_FUNCTIONS = frozenset(
    {
        # SQLite
        "load_extension", "readfile", "writefile", "edit", "fts3_tokenizer", "zeroblob", "randomblob",
        # PostgreSQL
        "pg_sleep", "pg_sleep_for", "pg_sleep_until", "set_config", "pg_read_file",
        "pg_read_binary_file", "pg_ls_dir", "pg_stat_file", "lo_import", "lo_export", "lo_get",
        "lo_put", "dblink", "dblink_exec", "query_to_xml", "query_to_xml_and_xmlschema",
        "table_to_xml", "cursor_to_xml", "nextval", "setval", "pg_terminate_backend",
        "pg_cancel_backend", "pg_advisory_lock", "pg_advisory_xact_lock", "pg_reload_conf",
        "repeat", "lpad", "rpad", "array_fill", "pg_logical_emit_message",
    }
)  # fmt: skip
# PostgreSQL only: `format('%1000000000s', x)` builds a gigabyte string in one call.
PG_BLOCKED_FUNCTIONS = frozenset({"format"})
# Functions whose output can be several times longer than their input (escaping).
EXPANDING_FUNCTIONS = frozenset(
    {
        "quote_literal", "quote_ident", "quote_nullable", "to_json", "to_jsonb", "row_to_json",
        "array_to_json", "json_build_array", "json_build_object", "jsonb_build_array",
        "jsonb_build_object", "array_to_string",
    }
)  # fmt: skip
EXPANDING_BITS = 3.0  # counted as growing a value 8x per call
# sqlglot parses some of these into dedicated nodes instead of Anonymous calls.
BLOCKED_NODES = (exp.Repeat, exp.Pad, exp.Lock, exp.Into)


class ValidationError(Exception):
    """Raised when a generated query is rejected."""


def _flatten_concat(node: exp.Expression) -> list[exp.Expression]:
    """`a || b || c` is nested binary nodes; it is one three-operand concatenation."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.DPipe):
        return _flatten_concat(node.this) + _flatten_concat(node.expression)
    return [node]


def _literal_len(node: exp.Expression | None) -> int | None:
    return len(node.name) if isinstance(node, exp.Literal) and node.is_string else None


def growth_bits(tree: exp.Expression) -> float:
    """Worst-case growth, in bits (log2), that string-building operations stack in this query.

    PostgreSQL has no per-value memory cap, and `'x'||'x'` repeated through a chain of CTEs
    doubles the value at every level: thirty levels make a gigabyte. This follows values through
    CTEs, derived tables and scalar subqueries and adds log2(operands) for every concatenation,
    log2(len(replacement)) for every replace, and a fixed amount for escaping functions. A
    column or literal is 0 bits. Ordinary queries (`first || ' ' || last`) stay near 1-2 bits.
    """
    root = build_scope(tree)
    if root is None:
        return 0.0
    memo: dict[int, float] = {}
    scopes = {id(s.expression): s for s in root.traverse()}

    def projection(source: Scope, name: str) -> exp.Expression | None:
        node = source.expression
        selects = node.selects if hasattr(node, "selects") else []
        return next((e for e in selects if e.alias_or_name.lower() == name.lower()), None)

    def bits(node: exp.Expression, scope: Scope) -> float:
        if id(node) in memo:
            return memo[id(node)]
        memo[id(node)] = 0.0  # a cycle cannot occur in valid SQL; this only guards recursion
        result = _bits(node, scope)
        memo[id(node)] = result
        return result

    def _bits(node: exp.Expression, scope: Scope) -> float:
        if isinstance(node, exp.Column):
            src = scope.sources.get(node.table)
            if isinstance(src, Scope) and (proj := projection(src, node.name)) is not None:
                return bits(proj, src)
            return 0.0
        if isinstance(node, exp.Subquery | exp.Select | exp.Union):
            inner = node.this if isinstance(node, exp.Subquery) else node
            sub = scopes.get(id(inner))
            if sub is None:
                return 0.0
            return max((bits(e, sub) for e in getattr(inner, "selects", [])), default=0.0)
        if isinstance(node, exp.DPipe):
            ops = _flatten_concat(node)
            return max(bits(o, scope) for o in ops) + math.log2(len(ops))
        base = max((bits(c, scope) for c in node.iter_expressions()), default=0.0)
        if isinstance(node, exp.Concat | exp.ConcatWs):
            n = len(list(node.iter_expressions()))
            return base + (math.log2(n) if n > 1 else 0.0)
        if isinstance(node, exp.Overlay):
            return base + 1.0
        if isinstance(node, exp.Replace | exp.RegexpReplace):
            rep = node.args.get("replacement") or node.args.get("expression")
            size = _literal_len(rep)
            extra = math.log2(max(size, 1) + 1) if size is not None else 8.0
            return base + (extra + 1.0 if isinstance(node, exp.RegexpReplace) else extra)
        name = (
            node.name
            if isinstance(node, exp.Anonymous)
            else getattr(node, "sql_name", lambda: "")()
        ).lower()
        if name in EXPANDING_FUNCTIONS:
            return base + EXPANDING_BITS
        return base

    worst = 0.0
    for scope in root.traverse():
        for node in walk_in_scope(scope.expression):
            worst = max(worst, bits(node, scope))
    return worst


def validate_sql(sql: str, access: Access, schema: DbSchema) -> str:
    """Return the safe, qualified SQL or raise ValidationError."""
    if not sql or not sql.strip():
        raise ValidationError("Empty query.")
    if len(sql) > MAX_SQL_CHARS:
        raise ValidationError(f"Query is longer than {MAX_SQL_CHARS} characters.")

    dialect = schema.dialect
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except SqlglotError as exc:
        raise ValidationError(f"Query could not be parsed: {exc}") from exc

    if len(statements) != 1:
        raise ValidationError("Exactly one SQL statement is allowed.")
    tree = statements[0]

    if not isinstance(tree, ALLOWED_ROOTS):
        raise ValidationError("Only read-only SELECT queries are allowed.")

    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise ValidationError(f"Forbidden operation: {type(node).__name__}.")
        if isinstance(node, BLOCKED_NODES):
            raise ValidationError(f"Forbidden construct: {type(node).__name__}.")

    for func in tree.find_all(exp.Func):
        name = func.name if isinstance(func, exp.Anonymous) else func.sql_name()
        if name.lower() in BLOCKED_FUNCTIONS or (
            dialect == "postgres" and name.lower() in PG_BLOCKED_FUNCTIONS
        ):
            raise ValidationError(f"Function '{name}' is not allowed.")

    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    for name in cte_names:
        if name in schema.table_names or name.startswith("sqlite_"):
            raise ValidationError(
                f"CTE name '{name}' collides with a real table; pick another name."
            )

    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            raise ValidationError("Table-valued functions are not allowed.")
        if table.db or table.catalog:
            raise ValidationError("Schema-qualified table names are not allowed.")
        name = table.name.lower()
        if name in cte_names:
            continue
        if name not in access:
            raise ValidationError(f"Table '{table.name}' is not allowed for your role.")

    visible = {  # types are irrelevant to qualification; a constant keeps every dialect parseable
        table: {c.name: "TEXT" for c in schema.tables[table] if c.name in cols}
        for table, cols in access.items()
    }
    original = tree.sql(dialect=dialect)
    has_projection_star = any(
        isinstance(star.parent, exp.Select | exp.Column) for star in tree.find_all(exp.Star)
    )
    try:
        tree = normalize_identifiers(tree, dialect=dialect)
        tree = qualify_tables(tree, dialect=dialect)
        tree = qualify_columns(tree, visible, dialect=dialect)
        validate_qualify_columns(tree)
    except (OptimizeError, SqlglotError) as exc:
        raise ValidationError(f"Unknown or restricted column: {exc}") from exc

    if dialect == "postgres":  # SQLite caps every value in the engine; PostgreSQL does not
        try:
            grown = growth_bits(tree)
        except Exception:  # unknown AST shape: fall back to the crudest safe bound
            grown = sum(1 for _ in tree.find_all(exp.DPipe, exp.Concat, exp.Replace))
        if grown > settings.max_amplify_depth:
            raise ValidationError(
                "The query stacks too many string-building operations (concatenation, replace) "
                "and could create an enormous value. Simplify it."
            )

    return tree.sql(dialect=dialect) if has_projection_star else original
