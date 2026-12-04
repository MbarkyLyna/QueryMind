"""Deterministic guard against a common silent error: the wrong *shape* of answer.

A question like "How many orders contain more than one product?" wants one number.
If the query returns a table (for example it forgot to wrap a GROUP BY in a count), the
answer is wrong even though the SQL is valid and runs. The check is deliberately
conservative: it only fires for plain single-number questions, so it never blocks a
legitimate multi-row answer (verified against every gold query in tests/test_guards.py).
"""

import re

_SCALAR_START = re.compile(
    r"^\s*(how many|what is the (total|average|mean|sum|number|count|highest|lowest|maximum|minimum)"
    r"|what's the (total|average|mean|sum|number|count|highest|lowest|maximum|minimum))\b",
    re.IGNORECASE,
)
_NOT_SCALAR = re.compile(
    r"\b(each|per|by|every|group|grouped|list|show|which|names?|ids?|return|and the|for all|"
    r"breakdown|top|compare|between)\b",
    re.IGNORECASE,
)


def expects_scalar(question: str) -> bool:
    return bool(_SCALAR_START.search(question)) and not _NOT_SCALAR.search(question)


def shape_problem(question: str, columns: list[str], rows: list[list]) -> str | None:
    """Return a description of the mismatch, or None if the shape looks right."""
    if not rows or not expects_scalar(question):
        return None  # empty results are handled separately
    if len(rows) == 1 and len(columns) == 1:
        return None
    return (
        f"The question asks for a single number but the query returned {len(rows)} row(s) "
        f"and {len(columns)} column(s). Aggregate over the whole result (for example wrap a "
        "grouped subquery in SELECT COUNT(*) FROM (...)) so exactly one value is returned."
    )
