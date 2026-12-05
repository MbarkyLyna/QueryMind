"""The second dataset: a different schema (CamelCase, NVARCHAR, DATETIME text, composite keys)."""

import pytest
import yaml

from querymind.auth import parse_config
from querymind.datasets import DATASETS
from querymind.db import ExecutionError, execute_readonly
from querymind.evaluation.runner import OracleBackend, evaluate, load_questions
from querymind.guards import shape_problem
from querymind.pipeline import PipelineConfig
from querymind.schema import load_schema, render_schema, resolve_access
from querymind.validator import ValidationError, validate_sql

CH = DATASETS["chinook"]


@pytest.fixture(scope="module")
def schema():
    return load_schema(CH.db_path)


@pytest.fixture(scope="module")
def admin(schema):
    return resolve_access({t: None for t in schema.tables}, schema)


def role(name, schema):
    cfg = parse_config(yaml.safe_load(open(CH.access_path, encoding="utf-8")))  # noqa: SIM115
    user = next(u for _, _, _, u in cfg.users if u.role == name)
    return resolve_access(user.spec, schema)


def test_gold_set_shape():
    qs = load_questions(CH.questions_path)
    assert len(qs) >= 40 and len({q["id"] for q in qs}) == len(qs)
    assert {q["difficulty"] for q in qs} == {"easy", "medium", "hard"}
    assert sum("followup" in q["tags"] for q in qs) >= 3


async def test_oracle_scores_100_percent_through_validator_and_sandbox():
    """Every Chinook gold query validates, runs in the sandbox and matches itself."""
    oracle = OracleBackend()
    cfg = PipelineConfig(
        db_path=CH.db_path, notes_path=CH.notes_path, max_repairs=0, retry_on_empty=False,
        max_rows=100000,
    )  # fmt: skip
    run = await evaluate(
        {}, oracle, load_questions(CH.questions_path), cfg,
        set_current=lambda sql: setattr(oracle, "current", sql), progress=False,
    )  # fmt: skip
    assert run["summary"]["accuracy"] == 1.0, [r["id"] for r in run["records"] if not r["correct"]]


def test_shape_guard_never_flags_a_gold_answer(admin):
    for q in load_questions(CH.questions_path):
        res = execute_readonly(q["gold_sql"], admin, CH.db_path, max_rows=100000)
        assert shape_problem(q["question"], res["columns"], res["rows"]) is None, q["id"]


def test_nvarchar_columns_get_value_hints(schema):
    assert ("mediatype", "name") in schema.samples  # NVARCHAR(120), 5 values
    assert ("customer", "email") not in schema.samples  # high cardinality


def test_prompt_shows_notes_for_visible_columns(schema):
    text = render_schema(schema, role("support", schema), CH.notes_path, detailed=True).lower()
    assert "firstname" in text and "supportrepid" in text and "support agent" in text
    assert "store customers" in text  # table notes are matched despite CamelCase names


def test_support_role_cannot_read_contact_details(schema):
    support = role("support", schema)
    for sql in (
        "SELECT Email FROM Customer",
        "SELECT Phone FROM Customer",
        "SELECT * FROM Employee",
    ):
        with pytest.raises(ValidationError):
            validate_sql(sql, support, schema)
    expanded = validate_sql("SELECT * FROM Customer", support, schema).lower()
    assert "email" not in expanded and "phone" not in expanded and "lastname" in expanded
    rows = execute_readonly(expanded, support, CH.db_path)["rows"]
    assert len(rows) == 59 and all("@" not in str(v) for r in rows for v in r)


def test_analyst_role_has_no_personal_data(schema):
    analyst = role("analyst", schema)
    for sql in ("SELECT * FROM Customer", "SELECT BillingAddress FROM Invoice"):
        with pytest.raises(ValidationError):
            validate_sql(sql, analyst, schema)
    validate_sql("SELECT BillingCountry, SUM(Total) FROM Invoice GROUP BY 1", analyst, schema)


def test_support_cannot_reach_addresses_through_invoice(schema):
    """Contact details must not leak through a second table (Invoice.BillingAddress)."""
    support = role("support", schema)
    with pytest.raises(ValidationError):
        validate_sql("SELECT BillingAddress FROM Invoice", support, schema)
    with pytest.raises(ValidationError):
        validate_sql("SELECT BillingPostalCode FROM Invoice", support, schema)


def test_engine_enforces_columns_even_without_validator(schema):
    support = role("support", schema)
    with pytest.raises(ExecutionError):
        execute_readonly("SELECT Email FROM Customer", support, CH.db_path)
    with pytest.raises(ExecutionError):
        execute_readonly("SELECT * FROM Customer", support, CH.db_path)


def test_shipped_database_is_untouched(admin):
    assert execute_readonly("SELECT COUNT(*) FROM Track", admin, CH.db_path)["rows"] == [[3503]]
