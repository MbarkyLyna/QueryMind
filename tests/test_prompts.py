"""Guards against test-set contamination: few-shot examples must not resemble gold questions."""

import re

import pytest

from querymind.db import execute_readonly
from querymind.evaluation.runner import load_questions
from querymind.prompts import FEW_SHOT
from querymind.validator import validate_sql


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _norm_sql(sql: str) -> str:
    return re.sub(r"\s+", " ", sql.lower()).strip().rstrip(";")


@pytest.mark.parametrize(("question", "sql"), FEW_SHOT)
def test_few_shot_is_not_a_gold_question(question, sql):
    for gold in load_questions():
        a, b = _tokens(question), _tokens(gold["question"])
        assert len(a & b) / len(a | b) < 0.4, f"{question!r} too close to {gold['id']}"
        assert _norm_sql(sql) != _norm_sql(gold["gold_sql"]), f"same SQL as {gold['id']}"


@pytest.mark.parametrize(("question", "sql"), FEW_SHOT)
def test_few_shot_examples_are_valid_and_run(question, sql, admin, schema, demo_db):
    safe = validate_sql(sql, admin, schema)
    assert execute_readonly(safe, admin, demo_db)["rows"]
