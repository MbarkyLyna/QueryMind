"""Result-set comparison, shared by the evaluation harness and the consensus guard."""

import math
from collections import Counter
from itertools import permutations

import sqlglot
from sqlglot import exp

MAX_PERMUTED_COLUMNS = 6
SIGNIFICANT_DIGITS = 6
_NEAR_INTEGER = 1e-9  # relative; absorbs float noise on whole numbers of any size


def _norm(value):
    """Canonical form of one cell.

    Floats are compared to 6 significant digits. That keeps float noise (0.1 + 0.2) from
    counting as a difference but, unlike rounding to a fixed number of decimals, it never turns
    a small value such as 0.00004 into 0. A float that is a whole number (up to noise) becomes
    an int, so 3.0 and 3 are the same answer, whatever its size.
    """
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return value
        nearest = round(value)
        if abs(value - nearest) <= _NEAR_INTEGER * max(1.0, abs(value)):
            return int(nearest)
        return float(f"{value:.{SIGNIFICANT_DIGITS}g}")
    return value


def is_ordered(gold_sql: str, dialect: str = "sqlite") -> bool:
    """A query with a top-level ORDER BY defines row order; otherwise order is ignored."""
    tree = sqlglot.parse_one(gold_sql, read=dialect)
    return isinstance(tree, exp.Select | exp.Union) and tree.args.get("order") is not None


def results_match(gold_rows, pred_rows, ordered: bool, strict: bool = False) -> bool:
    """Same rows (a multiset unless `ordered`), floats to 6 significant digits.

    Lenient (default): the columns may be in any order, because "return the name and the count"
    does not say which comes first. Strict: columns must be in the gold order, so an answer
    that only matches after a column permutation does not count.
    """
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
    if strict or width > MAX_PERMUTED_COLUMNS:
        return False
    return any(
        same([tuple(r[i] for i in perm) for r in pred]) for perm in permutations(range(width))
    )


def signature(rows) -> tuple:
    """Order- and column-order-insensitive fingerprint of a result set (for voting)."""
    return tuple(sorted(tuple(sorted(repr(_norm(v)) for v in row)) for row in rows))
