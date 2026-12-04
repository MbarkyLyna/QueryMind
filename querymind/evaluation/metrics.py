"""Scoring: compare result sets (never SQL strings) and aggregate with confidence intervals."""

import math
from collections import Counter
from itertools import permutations

import sqlglot
from sqlglot import exp

MAX_PERMUTED_COLUMNS = 6


def _norm(value):
    return round(value, 4) if isinstance(value, float) else value


def is_ordered(gold_sql: str) -> bool:
    """A gold query with a top-level ORDER BY defines row order; otherwise order is ignored."""
    tree = sqlglot.parse_one(gold_sql, read="sqlite")
    return isinstance(tree, exp.Select | exp.Union) and tree.args.get("order") is not None


def results_match(gold_rows, pred_rows, ordered: bool) -> bool:
    """Execution match: same rows (multiset unless ordered), column order ignored, floats to 4dp."""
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


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval. With n ~ 50 it is wide: report it, do not hide it."""
    if n == 0:
        return (0.0, 0.0)
    p = successes / n
    denom = 1 + z**2 / n
    centre = (p + z**2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def summarize(records: list[dict]) -> dict:
    n = len(records)
    correct = sum(r["correct"] for r in records)
    lo, hi = wilson(correct, n)

    def group(key_fn) -> dict:
        buckets: dict[str, list[dict]] = {}
        for r in records:
            for k in key_fn(r):
                buckets.setdefault(k, []).append(r)
        return {
            k: {"n": len(v), "accuracy": sum(x["correct"] for x in v) / len(v)}
            for k, v in sorted(buckets.items())
        }

    return {
        "n": n,
        "correct": correct,
        "accuracy": correct / n if n else 0.0,
        "ci95": [lo, hi],
        "accuracy_no_repair": sum(r["correct"] and r["attempts"] == 1 for r in records) / n
        if n
        else 0.0,
        "rescued_by_repair": sum(r["correct"] and r["attempts"] > 1 for r in records),
        "outcomes": dict(Counter(r["outcome"] for r in records)),
        "by_difficulty": group(lambda r: [r["difficulty"]]),
        "by_tag": group(lambda r: r["tags"]),
        "mean_seconds": sum(r["seconds"] for r in records) / n if n else 0.0,
        "mean_attempts": sum(r["attempts"] for r in records) / n if n else 0.0,
    }
