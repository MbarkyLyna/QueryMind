import pytest

from querymind.evaluation.metrics import is_ordered, results_match, summarize, wilson
from querymind.evaluation.runner import OracleBackend, evaluate, load_questions
from querymind.pipeline import PipelineConfig
from tests.conftest import ROOT


def test_match_ignores_row_order_unless_ordered():
    assert results_match([(1,), (2,)], [(2,), (1,)], ordered=False)
    assert not results_match([(1,), (2,)], [(2,), (1,)], ordered=True)


def test_match_ignores_column_order_and_float_noise():
    assert results_match([("a", 1.0000001)], [(1.0000002, "a")], ordered=False)
    assert results_match([(0.1 + 0.2,)], [(0.3,)], ordered=True)  # 0.30000000000000004
    assert results_match([(3.0,)], [(3,)], ordered=True)  # a whole float is an int


def test_strict_mode_requires_gold_column_order():
    gold, swapped = [("a", 1), ("b", 2)], [(1, "a"), (2, "b")]
    assert results_match(gold, swapped, ordered=False)  # lenient: columns may be permuted
    assert not results_match(gold, swapped, ordered=False, strict=True)
    assert results_match(gold, gold, ordered=False, strict=True)


def test_floats_compare_to_six_significant_digits_not_four_decimals():
    # Small values were all "0.0000" under the old 4-decimal rounding and so counted as equal.
    assert not results_match([(0.00004,)], [(0.00005,)], ordered=False)
    assert not results_match([(0.123456,)], [(0.123457,)], ordered=False)
    assert results_match([(0.1234561,)], [(0.1234562,)], ordered=False)
    assert not results_match([(1.00001,)], [(1.00002,)], ordered=False)
    # large numbers: exact when whole, six digits when not
    assert results_match([(1234567.0000001,)], [(1234567,)], ordered=False)
    assert not results_match([(1234567,)], [(1234568,)], ordered=False)
    assert results_match([(float("nan"),)], [(float("nan"),)], ordered=False)


def test_match_detects_wrong_values_counts_and_duplicates():
    assert not results_match([(1,)], [(2,)], False)
    assert not results_match([(1,), (1,)], [(1,)], False)
    assert not results_match([(1,), (1,), (2,)], [(1,), (2,), (2,)], False)
    assert not results_match([(1, 2)], [(1,)], False)


def test_match_empty_sets():
    assert results_match([], [], False)
    assert not results_match([], [(1,)], False)


def test_is_ordered():
    assert is_ordered("SELECT a FROM t ORDER BY a LIMIT 3")
    assert not is_ordered("SELECT a FROM t GROUP BY a")


def test_wilson_interval_is_sane():
    lo, hi = wilson(40, 50)
    assert lo < 0.8 < hi and lo > 0.65 and hi < 0.92
    assert wilson(0, 0) == (0.0, 0.0)


def test_gold_set_shape():
    qs = load_questions()
    assert len(qs) >= 50
    assert len({q["id"] for q in qs}) == len(qs)
    assert {q["difficulty"] for q in qs} == {"easy", "medium", "hard"}


def _cfg(demo_db, repairs=0):
    return PipelineConfig(
        db_path=demo_db,
        notes_path=str(ROOT / "config/schema_notes.yaml"),
        max_repairs=repairs,
        retry_on_empty=False,
        max_rows=100000,
    )


async def test_every_gold_query_passes_validator_and_matches_raw_execution(demo_db):
    """The oracle answers with the gold SQL. 100% proves (a) every gold query is valid and
    (b) the validator's rewriting never changes a result."""
    oracle = OracleBackend()
    run = await evaluate(
        {},
        oracle,
        load_questions(),
        _cfg(demo_db),
        set_current=lambda sql: setattr(oracle, "current", sql),
        progress=False,
    )
    assert run["summary"]["accuracy"] == 1.0, [r for r in run["records"] if not r["correct"]]


async def test_scoring_categories(demo_db):
    qs = [q for q in load_questions() if q["id"] in {"q01", "q02", "q29", "q05"}]
    # q01 right, q02 wrong number, q29 (gold empty) wrongly non-empty, q05 invalid SQL
    replies = {
        "How many customers are there?": "SELECT COUNT(*) FROM customers",
        "How many products do we sell?": "SELECT COUNT(*) FROM customers",
        "List the customers from Spain.": "SELECT name FROM customers",
        "How many orders are cancelled?": "DROP TABLE orders",
    }

    class ByQuestion:
        async def chat(self, messages, temperature=0.0):
            return replies[next(m["content"] for m in messages if m["role"] == "user")]

    run = await evaluate({}, ByQuestion(), qs, _cfg(demo_db), progress=False)
    out = {r["id"]: r["outcome"] for r in run["records"]}
    assert out == {
        "q01": "correct",
        "q02": "wrong_result",
        "q29": "wrong_result",
        "q05": "rejected",
    }
    assert run["summary"]["accuracy"] == pytest.approx(0.25)


async def test_empty_wrong_and_repair_rescue_are_tracked(demo_db):
    qs = [q for q in load_questions() if q["id"] in {"q03", "q01"}]

    class Script:
        def __init__(self):
            self.n = 0

        async def chat(self, messages, temperature=0.0):
            q = next(m["content"] for m in messages if m["role"] == "user")
            if "France" in q:
                return "SELECT name FROM customers WHERE country = 'france'"  # empty, gold not
            self.n += 1
            return "SELECT COUNT(*) FROM nope" if self.n == 1 else "SELECT COUNT(*) FROM customers"

    run = await evaluate({}, Script(), qs, _cfg(demo_db, repairs=1), progress=False)
    out = {r["id"]: r["outcome"] for r in run["records"]}
    assert out == {"q03": "empty_wrong", "q01": "correct"}
    s = run["summary"]
    assert s["rescued_by_repair"] == 1 and s["accuracy_no_repair"] == 0.0


def test_summarize_groups():
    recs = [
        {
            "correct": True,
            "attempts": 1,
            "outcome": "correct",
            "difficulty": "easy",
            "tags": ["a"],
            "seconds": 1,
        },
        {
            "correct": False,
            "attempts": 3,
            "outcome": "wrong_result",
            "difficulty": "hard",
            "tags": ["a", "b"],
            "seconds": 3,
        },
    ]
    s = summarize(recs)
    assert s["by_tag"]["a"]["accuracy"] == 0.5 and s["by_difficulty"]["hard"]["accuracy"] == 0.0
    assert s["mean_seconds"] == 2 and s["mean_attempts"] == 2


def test_flag_metrics():
    base = {"attempts": 1, "outcome": "x", "difficulty": "easy", "tags": [], "seconds": 1}
    recs = [
        {**base, "correct": True, "flagged": False},
        {**base, "correct": False, "flagged": True},
        {**base, "correct": False, "flagged": False},
        {**base, "correct": True, "flagged": True},
    ]
    s = summarize(recs)
    assert s["flagged"] == 2
    assert s["flag_precision"] == 0.5  # of flagged, half were wrong
    assert s["flag_recall"] == 0.5  # of wrong, half were flagged
    assert s["accuracy_unflagged"] == 0.5
