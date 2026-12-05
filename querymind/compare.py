"""Result-set comparison, shared by the evaluation harness and the consensus guard."""

from collections import Counter
from itertools import permutations

import sqlglot
from sqlglot import exp

MAX_PERMUTED_COLUMNS = 6


def _norm(value):
    if isinstance(value, float):
        rounded = round(value, 4)
        return int(rounded) if rounded == int(rounded) else rounded
    return value


def is_ordered(gold_sql: str, dialect: str = "sqlite") -> bool:
    """A query with a top-level ORDER BY defines row order; otherwise order is ignored."""
    tree = sqlglot.parse_one(gold_sql, read=dialect)
    return isinstance(tree, exp.Select | exp.Union) and tree.args.get("order") is not None


def results_match(gold_rows, pred_rows, ordered: bool) -> bool:
    """Same rows (multiset unless ordered), column order ignored, floats to 4dp."""
    gold = [tuple(_norm(v) for v in r) for r in gold_rows]
    pred = [tuple(_norm(v) for v in r) for r in pred_rows]
    if len(gold) != len(pred):
        return False
    if not gold:
        return True
    width = len(gold[0])
    if len(pred[0]) != width:
        return False

    def same(candidate) -> bool:
        return candidate == gold if ordered else Counter(candidate) == Counter(gold)

    if same(pred):
        return True
    if width > MAX_PERMUTED_COLUMNS:
        return False
    return any(
        same([tuple(r[i] for i in perm) for r in pred]) for perm in permutations(range(width))
    )


def signature(rows) -> tuple:
    """Order- and column-order-insensitive fingerprint of a result set (for voting)."""
    return tuple(sorted(tuple(sorted(repr(_norm(v)) for v in row)) for row in rows))
