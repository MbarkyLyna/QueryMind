"""Row-level security: a role can be limited to the rows that match a predicate.

    roles:
      regional:
        tables:
          customers: "*"
          orders:
            columns: "*"                  # or an allow-list of columns
            where: "region = :region"     # :name is filled from the user's `attrs`
    users:
      dave:
        api_key_sha256: "..."
        role: regional
        attrs: {region: EU}

How it is enforced
  SQLite      every reference to a filtered table (in any subquery, CTE, join or set operation)
              is replaced by `(SELECT <visible columns> FROM t WHERE <predicate>) AS alias`
              after the validator has accepted the query. The user's SQL can therefore not
              see, count or aggregate a row outside the predicate.
  PostgreSQL  native row-level security: `pgtools.setup_roles` creates one policy per role and
              table; the request sets `qm.<attr>` with `set_config(..., true)` before the query.
              The database refuses the rows, so the application rewrite is not used there.

Predicates are written by the administrator, not by the model or the user, but they are still
checked at load time: no subqueries, no unknown functions, only the table's own columns.
Attribute values are inserted as quoted literals, never as raw text.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from querymind.schema import Access, DbSchema

# A single-quoted string is skipped; `:name` (not `::cast`) is a parameter.
_PARAM = re.compile(r"'(?:[^']|'')*'|(?<![:\w]):([A-Za-z_]\w*)")

_SAFE_FUNCS = (exp.Lower, exp.Upper, exp.Coalesce, exp.Abs, exp.Cast, exp.Length, exp.Substring)
_SAFE_FUNCS += (exp.Connector, exp.Case, exp.If)  # AND / OR / CASE are Func nodes in sqlglot
_SAFE_ANON = frozenset({"ifnull", "nullif", "date", "strftime", "trim", "round"})
_FORBIDDEN = (exp.Select, exp.Subquery, exp.Exists, exp.Placeholder, exp.Parameter, exp.Star)
_FORBIDDEN += (exp.Window, exp.Command)

_SCALARS = (str, int, float, bool)


class RowSecurityError(ValueError):
    """The row-level security configuration is invalid."""


def param_names(template: str) -> set[str]:
    return {m.group(1) for m in _PARAM.finditer(template) if m.group(1)}


def _literal(value: Any) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int | float):
        return repr(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    raise RowSecurityError(f"Attribute values must be text, numbers or booleans, got {value!r}.")


def bind_params(template: str, attrs: Mapping[str, Any]) -> str:
    """Replace `:name` by a quoted literal taken from `attrs`. Missing attribute -> error."""

    def repl(m: re.Match) -> str:
        name = m.group(1)
        if name is None:
            return m.group(0)  # a string literal: leave untouched
        if name not in attrs:
            raise RowSecurityError(f"Row filter needs attribute '{name}', which the user lacks.")
        return _literal(attrs[name])

    return _PARAM.sub(repl, template)


def check_predicate(template: str, table: str) -> set[str]:
    """Validate a row-filter template and return the lower-case columns it reads."""
    dummy = _PARAM.sub(lambda m: "('x')" if m.group(1) else m.group(0), template)
    columns: set[str] = set()
    for dialect in ("sqlite", "postgres"):
        try:
            tree = sqlglot.parse_one(dummy, read=dialect)
        except SqlglotError as exc:
            raise RowSecurityError(f"Row filter for '{table}' does not parse: {exc}") from exc
        if tree is None or isinstance(tree, exp.Select):
            raise RowSecurityError(f"Row filter for '{table}' must be a condition: {template!r}")
        for node in tree.walk():
            if isinstance(node, _FORBIDDEN):
                raise RowSecurityError(
                    f"Row filter for '{table}' may not contain {type(node).__name__}."
                )
            if isinstance(node, exp.Anonymous) and node.name.lower() not in _SAFE_ANON:
                raise RowSecurityError(
                    f"Row filter for '{table}': function {node.name} not allowed."
                )
            if isinstance(node, exp.Func) and not isinstance(node, (*_SAFE_FUNCS, exp.Anonymous)):
                raise RowSecurityError(
                    f"Row filter for '{table}': {type(node).__name__} is not allowed."
                )
        for col in tree.find_all(exp.Column):
            if col.table and col.table.lower() != table.lower():
                raise RowSecurityError(
                    f"Row filter for '{table}' may only use its own columns, not '{col.table}'."
                )
            columns.add(col.name.lower())
    if not columns:
        raise RowSecurityError(f"Row filter for '{table}' reads no column: {template!r}")
    return columns


@dataclass(frozen=True)
class RowPolicy:
    """What a request must additionally enforce. Empty = no row restriction."""

    filters: Mapping[str, str] = field(default_factory=dict)  # table -> bound predicate
    settings: Mapping[str, str] = field(default_factory=dict)  # PostgreSQL: qm.<attr> -> text

    def __bool__(self) -> bool:
        return bool(self.filters)

    def filter_columns(self) -> dict[str, frozenset[str]]:
        """Columns each predicate reads. The engine must be allowed to read them even when the
        role may not select them (the validator already stops the *query* from naming them)."""
        out: dict[str, frozenset[str]] = {}
        for table, pred in self.filters.items():
            tree = sqlglot.parse_one(pred, read="sqlite")
            out[table] = frozenset(c.name.lower() for c in tree.find_all(exp.Column))
        return out


def apply_row_filters(sql: str, policy: RowPolicy, access: Access, dialect: str = "sqlite") -> str:
    """Wrap every reference to a filtered table in its predicate (SQLite path)."""
    if not policy:
        return sql
    tree = sqlglot.parse_one(sql, read=dialect)
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    targets = [
        t
        for t in tree.find_all(exp.Table)
        if t.name.lower() not in ctes and t.name.lower() in policy.filters
    ]
    for table in targets:  # collected first: the replacements contain Table nodes of their own
        name = table.name.lower()
        cols = sorted(access[name])
        inner = (
            exp.select(*[exp.column(exp.to_identifier(c, quoted=True)) for c in cols])
            .from_(exp.to_identifier(name, quoted=True))
            .where(sqlglot.parse_one(policy.filters[name], read=dialect))
        )
        alias = table.alias or table.name
        table.replace(exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier(alias))))
    return tree.sql(dialect=dialect)


def pg_policy_sql(template: str, attr_types: Mapping[str, type]) -> str:
    """Translate a template into a PostgreSQL policy expression using `qm.<attr>` settings.
    An unset setting is NULL, so a user without the attribute sees no rows (fail closed)."""
    casts = {int: "::bigint", float: "::double precision", bool: "::boolean", str: ""}

    def repl(m: re.Match) -> str:
        name = m.group(1)
        if name is None:
            return m.group(0)
        if name not in attr_types:
            raise RowSecurityError(f"Attribute '{name}' is not defined for any user.")
        return f"(current_setting('qm.{name}', true){casts[attr_types[name]]})"

    return _PARAM.sub(repl, template)


def attr_settings(attrs: Mapping[str, Any]) -> dict[str, str]:
    """PostgreSQL custom settings carrying a user's attributes (values are text)."""
    out = {}
    for name, value in attrs.items():
        if not isinstance(value, _SCALARS):
            raise RowSecurityError(f"Attribute '{name}' must be text, a number or a boolean.")
        if not re.fullmatch(r"[A-Za-z_]\w*", str(name)):
            raise RowSecurityError(f"Invalid attribute name {name!r}.")
        out[f"qm.{name}"] = (
            ("true" if value else "false") if isinstance(value, bool) else str(value)
        )
    return out


def validate_against_schema(where: Mapping[str, str], schema: DbSchema, who: str = "role") -> None:
    """Every filtered table and column must exist (a typo would otherwise fail closed or open
    depending on the engine, so it is refused up front)."""
    for table, template in where.items():
        if table not in schema.tables:
            raise RowSecurityError(f"Row filter on unknown table '{table}' ({who}).")
        known = {c.name for c in schema.tables[table]}
        missing = check_predicate(template, table) - known
        if missing:
            raise RowSecurityError(
                f"Row filter on '{table}' ({who}) uses unknown column(s): {sorted(missing)}."
            )
