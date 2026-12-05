"""Plain-language reading of the SQL that ran, built from the query itself (no model involved).

No check can prove an answer correct, and a wrong-but-valid query is only visible to someone
who reads SQL. This turns each query into short statements about what it actually does (which
tables, which filters, what is counted, how it is grouped and sorted), so a person who does not
read SQL can still compare it with the question. Because it is derived from the syntax tree it
cannot drift from the query the way a model's paraphrase can.
"""

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

_AGG = {
    exp.Sum: "the total of",
    exp.Avg: "the average of",
    exp.Min: "the smallest",
    exp.Max: "the largest",
}
MAX_LINES = 14


def _sql(node: exp.Expression, dialect: str) -> str:
    return node.sql(dialect=dialect)


def _value(node: exp.Expression, dialect: str) -> str:
    """One expression in words where that is exact, else as written."""
    if isinstance(node, exp.Alias):
        node = node.this
    if isinstance(node, exp.Count):
        arg = node.this
        if isinstance(arg, exp.Star):
            return "the number of rows"
        if isinstance(arg, exp.Distinct):
            inner = ", ".join(_sql(e, dialect) for e in arg.expressions)
            return f"the number of distinct {inner}"
        return f"the number of rows where {_sql(arg, dialect)} is not empty"
    for cls, words in _AGG.items():
        if isinstance(node, cls):
            arg = node.this
            if isinstance(arg, exp.Distinct):
                return f"{words} distinct {', '.join(_sql(e, dialect) for e in arg.expressions)}"
            return f"{words} {_sql(arg, dialect)}"
    if isinstance(node, exp.Star):
        return "every column"
    return _sql(node, dialect)


def _table(t: exp.Table, dialect: str) -> str:
    return f"{t.name} (as {t.alias})" if t.alias and t.alias != t.name else t.name


def _source(node: exp.Expression, dialect: str) -> str:
    if isinstance(node, exp.Table):
        return _table(node, dialect)
    if isinstance(node, exp.Subquery):
        return f"a sub-result{f' called {node.alias}' if node.alias else ''}"
    return _sql(node, dialect)


def _describe_select(sel: exp.Select, dialect: str, lines: list[str]) -> None:
    source = sel.args.get("from_") or sel.args.get("from")
    if source is not None:
        lines.append(f"Reads {_source(source.this, dialect)}.")
    for join in sel.args.get("joins") or []:
        side = (join.args.get("side") or "").lower()
        kind = (join.args.get("kind") or "").lower()
        label = " ".join(x for x in (side, kind) if x) or "inner"
        on = join.args.get("on")
        using = join.args.get("using")
        cond = (
            f" where {_sql(on, dialect)}"
            if on is not None
            else f" using {', '.join(_sql(u, dialect) for u in using)}"
            if using
            else ""
        )
        note = " (keeps rows with no match)" if side in ("left", "right", "full") else ""
        lines.append(f"Joins {_source(join.this, dialect)} ({label} join){cond}{note}.")
    if where := sel.args.get("where"):
        lines.append(f"Keeps only rows where {_sql(where.this, dialect)}.")
    if group := sel.args.get("group"):
        lines.append(
            "Groups the rows by " + ", ".join(_sql(e, dialect) for e in group.expressions) + "."
        )
    if having := sel.args.get("having"):
        lines.append(f"Keeps only groups where {_sql(having.this, dialect)}.")
    outputs = [_value(e, dialect) for e in sel.expressions]
    distinct = " (duplicates removed)" if sel.args.get("distinct") else ""
    if outputs:
        lines.append("Returns " + "; ".join(outputs) + distinct + ".")
    if order := sel.args.get("order"):
        parts = [
            _sql(o.this, dialect)
            + (" (largest first)" if o.args.get("desc") else " (smallest first)")
            for o in order.expressions
        ]
        lines.append("Sorts by " + ", ".join(parts) + ".")
    if limit := sel.args.get("limit"):
        lines.append(f"Keeps only the first {_sql(limit.expression, dialect)} row(s).")


def _branches(node: exp.Expression) -> list[exp.Select]:
    """The SELECTs of a (possibly nested) UNION / INTERSECT / EXCEPT, left to right."""
    if isinstance(node, exp.Union | exp.Intersect | exp.Except):
        return _branches(node.left) + _branches(node.right)
    if isinstance(node, exp.Subquery):
        return _branches(node.this)
    return [node] if isinstance(node, exp.Select) else []


def explain_sql(sql: str, dialect: str = "sqlite") -> list[str]:
    """Statements describing the query; empty if it cannot be read."""
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except SqlglotError:
        return []
    lines: list[str] = []
    ctes = list(tree.find_all(exp.CTE))
    if ctes:
        lines.append("Defines helper result(s): " + ", ".join(c.alias_or_name for c in ctes) + ".")
    root = tree.this if isinstance(tree, exp.Subquery) else tree
    if isinstance(root, exp.Union | exp.Intersect | exp.Except):
        branches = _branches(root)
        word = {
            "Union": "all rows of",
            "Intersect": "only the rows common to",
            "Except": "the rows of the first query minus those of the others, from",
        }[type(root).__name__]
        lines.append(f"Combines {word} {len(branches)} queries.")
        for i, branch in enumerate(branches, 1):
            part: list[str] = []
            _describe_select(branch, dialect, part)
            lines += [f"Query {i}: {p}" for p in part]
    elif isinstance(root, exp.Select):
        _describe_select(root, dialect, lines)
    top = {id(root), *(id(b) for b in _branches(root))} if isinstance(root, exp.Query) else set()
    nested = [
        s
        for s in tree.find_all(exp.Select)
        if id(s) not in top and s.find_ancestor(exp.CTE) is None
    ]
    if nested:
        lines.append(f"Contains {len(nested)} nested query(ies) that feed the conditions above.")
    return lines[:MAX_LINES]
