"""Scoring: compare result sets (never SQL strings) and aggregate with confidence intervals."""

import math
from collections import Counter

from querymind.compare import is_ordered, results_match  # noqa: F401  (re-exported)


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

    # Records scored before the strict and multi-database checks existed lack these fields.
    scored_both_ways = n > 0 and all(
        "correct_strict" in r and "correct_original" in r for r in records
    )
    flagged = [r for r in records if r.get("flagged")]
    unflagged = [r for r in records if not r.get("flagged")]
    wrong = [r for r in records if not r["correct"]]
    return {
        "flagged": len(flagged),
        "accuracy_unflagged": (sum(r["correct"] for r in unflagged) / len(unflagged))
        if unflagged
        else None,
        "flag_precision": (sum(not r["correct"] for r in flagged) / len(flagged))
        if flagged
        else None,
        "flag_recall": (sum(bool(r.get("flagged")) for r in wrong) / len(wrong)) if wrong else None,
        "n": n,
        "correct": correct,
        "accuracy": correct / n if n else 0.0,
        "ci95": [lo, hi],
        # Same questions, scored with columns required in gold order / on the real database only.
        "accuracy_strict": sum(r["correct_strict"] for r in records) / n
        if scored_both_ways
        else None,
        "accuracy_original": sum(r["correct_original"] for r in records) / n
        if scored_both_ways
        else None,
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
