"""PostgreSQL dialect handling in the validator. Needs no database server."""

import dataclasses

import pytest

from querymind.datasets import DATASETS
from querymind.dialects import to_dialect
from querymind.evaluation.runner import load_questions
from querymind.schema import load_schema, resolve_access
from querymind.validator import ValidationError, validate_sql


@pytest.fixture(scope="module")
def pg_schema():
    return dataclasses.replace(load_schema(DATASETS["chinook"].db_path), dialect="postgres")


@pytest.fixture(scope="module")
def pg_admin(pg_schema):
    return resolve_access({t: None for t in pg_schema.tables}, pg_schema)


@pytest.mark.parametrize(
    "fn",
    [
        "pg_sleep(10)", "set_config('role', 'qm_admin', true)", "pg_read_file('/etc/passwd')",
        "lo_import('/etc/passwd')", "query_to_xml('select 1', true, true, '')", "nextval('s')",
        "repeat('x', 1000000000)", "lpad('x', 1000000000)", "rpad('x', 1000000000)",
        "dblink('a', 'select 1')", "pg_terminate_backend(1)", "pg_ls_dir('/')",
    ],
)  # fmt: skip
def test_dangerous_postgres_functions_are_rejected(fn, pg_schema, pg_admin):
    with pytest.raises(ValidationError):
        validate_sql(f"SELECT {fn}", pg_admin, pg_schema)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT name INTO newt FROM genre",
        "SELECT name FROM genre FOR UPDATE",
        "COPY genre TO '/tmp/x'",
        "DO $$ BEGIN PERFORM 1; END $$",
        "SET ROLE postgres",
        "SELECT * FROM pg_catalog.pg_user",
        "SELECT * FROM pg_user",
        "SELECT * FROM information_schema.tables",
        "SELECT 1; SELECT 2",
        "EXPLAIN ANALYZE SELECT 1",
    ],
)
def test_postgres_specific_attacks_are_rejected(sql, pg_schema, pg_admin):
    with pytest.raises(ValidationError):
        validate_sql(sql, pg_admin, pg_schema)


def test_normal_postgres_syntax_is_accepted(pg_schema, pg_admin):
    for sql in (
        "SELECT name FROM genre WHERE name ILIKE '%rock%'",
        "SELECT name::text FROM genre ORDER BY 1 LIMIT 3",
        "SELECT EXTRACT(YEAR FROM invoicedate) AS y, COUNT(*) FROM invoice GROUP BY 1",
        "SELECT TO_CHAR(invoicedate, 'YYYY-MM') FROM invoice",
    ):
        validate_sql(sql, pg_admin, pg_schema)


def test_restricted_columns_are_rejected_in_postgres_dialect(pg_schema):
    support = resolve_access(
        {"customer": frozenset({"customerid", "firstname"})}, pg_schema
    )  # fmt: skip
    with pytest.raises(ValidationError):
        validate_sql("SELECT email FROM customer", support, pg_schema)
    expanded = validate_sql("SELECT * FROM customer", support, pg_schema).lower()
    assert "email" not in expanded and "firstname" in expanded


@pytest.mark.parametrize("name", ["demo", "chinook"])
def test_every_transpiled_gold_query_validates_as_postgres(name):
    ds = DATASETS[name]
    schema = dataclasses.replace(
        load_schema(ds.db_path if name != "demo" else _demo()), dialect="postgres"
    )
    access = resolve_access({t: None for t in schema.tables}, schema)
    for q in load_questions(ds.questions_path):
        validate_sql(to_dialect(q["gold_sql"], "postgres"), access, schema)


def _demo():
    import tempfile

    from querymind.demo import create_demo_db

    return str(create_demo_db(tempfile.mkdtemp() + "/demo.db"))
