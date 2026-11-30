"""SQL validation: the core security layer.

The LLM output is never trusted. Before execution, the query must:
  1. parse as exactly one statement
  2. be a SELECT (or a UNION / INTERSECT / EXCEPT of SELECTs)
  3. contain no write or DDL node anywhere in the tree
  4. only reference tables from the user's allowed list
  5. not call dangerous functions
"""
import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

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

BLOCKED_FUNCTIONS = {
    "load_extension",
    "readfile",
    "writefile",
    "edit",
    "fts3_tokenizer",
}


class ValidationError(Exception):
    """Raised when a generated query is rejected."""


def validate_sql(sql: str, allowed_tables: set[str]) -> str:
    """Return the normalized SQL if it is safe, otherwise raise ValidationError."""
    allowed = {t.lower() for t in allowed_tables}

    if not sql or not sql.strip():
        raise ValidationError("Empty query.")

    try:
        statements = sqlglot.parse(sql, read="sqlite")
    except SqlglotError as exc:
        raise ValidationError(f"Query could not be parsed: {exc}") from exc

    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        raise ValidationError("Exactly one SQL statement is allowed.")

    tree = statements[0]

    if not isinstance(tree, ALLOWED_ROOTS):
        raise ValidationError("Only read-only SELECT queries are allowed.")

    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise ValidationError(f"Forbidden operation: {type(node).__name__}.")

    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}

    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            raise ValidationError("Table-valued functions are not allowed.")
        if table.db or table.catalog:
            raise ValidationError("Schema-qualified table names are not allowed.")
        name = table.name.lower()
        if name in cte_names:
            continue
        if name not in allowed:
            raise ValidationError(f"Table '{table.name}' is not allowed for your role.")

    for func in tree.find_all(exp.Anonymous):
        if func.name.lower() in BLOCKED_FUNCTIONS:
            raise ValidationError(f"Function '{func.name}' is not allowed.")

    return tree.sql(dialect="sqlite")
