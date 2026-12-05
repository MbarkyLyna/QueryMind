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

If the query uses `*`, the star-expanded (qualified) SQL is returned and is exactly what
runs. Otherwise the original query is returned unchanged, so output column names stay
as the model wrote them. The database authorizer enforces columns in both cases.
"""

import sqlglot
from sqlglot import exp
from sqlglot.errors import OptimizeError, SqlglotError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.qualify_columns import qualify_columns, validate_qualify_columns
from sqlglot.optimizer.qualify_tables import qualify_tables

from querymind.schema import Access, DbSchema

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
# sqlglot parses some of these into dedicated nodes instead of Anonymous calls.
BLOCKED_NODES = (exp.Repeat, exp.Pad, exp.Lock, exp.Into)


class ValidationError(Exception):
    """Raised when a generated query is rejected."""


def validate_sql(sql: str, access: Access, schema: DbSchema) -> str:
    """Return the safe, qualified SQL or raise ValidationError."""
    if not sql or not sql.strip():
        raise ValidationError("Empty query.")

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
        if name.lower() in BLOCKED_FUNCTIONS:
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

    return tree.sql(dialect=dialect) if has_projection_star else original
