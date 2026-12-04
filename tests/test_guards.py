import pytest

from querymind.db import execute_readonly
from querymind.evaluation.runner import load_questions
from querymind.guards import expects_scalar, shape_problem


@pytest.mark.parametrize(
    "question",
    [
        "How many customers are there?",
        "How many orders contain more than one distinct product?",
        "What is the average product price?",
        "What is the total revenue (quantity times price) of all order lines, ignoring order status?",
    ],
)
def test_single_number_questions(question):
    assert expects_scalar(question)


@pytest.mark.parametrize(
    "question",
    [
        "How many orders does each customer have?",
        "List the names of customers from France.",
        "Which customers have placed at least 8 orders?",
        "How many orders were placed in each month of 2025?",
        "Show the average salary per department",
        "Now do the same for Japan.",
    ],
)
def test_multi_row_questions_are_never_forced_to_one_value(question):
    assert not expects_scalar(question)


def test_never_flags_a_correct_gold_answer(admin, demo_db):
    """Precision check: the guard must not fire on any gold (known-correct) result."""
    for q in load_questions():
        res = execute_readonly(q["gold_sql"], admin, demo_db, max_rows=100000)
        assert shape_problem(q["question"], res["columns"], res["rows"]) is None, q["id"]


def test_catches_the_real_q45_failure(admin, demo_db):
    """The exact SQL qwen2.5-coder:7b produced for q45 returns one row per order."""
    sql = (
        "SELECT COUNT(DISTINCT order_id) FROM order_items "
        "GROUP BY order_id HAVING COUNT(DISTINCT product_id) > 1"
    )
    res = execute_readonly(sql, admin, demo_db, max_rows=100000)
    assert len(res["rows"]) > 1
    q = "How many orders contain more than one distinct product?"
    assert shape_problem(q, res["columns"], res["rows"]) is not None


def test_empty_results_are_not_shape_problems():
    assert shape_problem("How many customers are there?", ["c"], []) is None
