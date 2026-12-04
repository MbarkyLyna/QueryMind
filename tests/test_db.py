"""Execution-layer tests. They bypass the validator on purpose, to prove the database
connection refuses unsafe queries on its own."""

import pytest

from querymind.db import ExecutionError, execute_readonly

SUPPORT_ACCESS = {"customers": frozenset({"id", "name"}), "orders": frozenset({"id", "status"})}


def run(sql, access, db, **kw):
    return execute_readonly(sql, access, db_path=db, **kw)


def test_allowed_read(admin, demo_db):
    assert run("SELECT COUNT(*) FROM customers", admin, demo_db)["rows"] == [[60]]


def test_unlisted_table_denied(demo_db):
    with pytest.raises(ExecutionError):
        run("SELECT * FROM employees", SUPPORT_ACCESS, demo_db)


def test_sqlite_master_denied(admin, demo_db):
    with pytest.raises(ExecutionError):
        run("SELECT * FROM sqlite_master", admin, demo_db)


def test_unlisted_column_denied_by_engine(demo_db):
    with pytest.raises(ExecutionError):
        run("SELECT email FROM customers", SUPPORT_ACCESS, demo_db)
    with pytest.raises(ExecutionError):  # SQLite expands * itself; the authorizer still blocks
        run("SELECT * FROM customers", SUPPORT_ACCESS, demo_db)


def test_count_star_works_with_column_rules(demo_db):
    assert run("SELECT COUNT(*) FROM customers", SUPPORT_ACCESS, demo_db)["rows"] == [[60]]


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO customers VALUES (999, 'x', 'x', 'x', 'x')",
        "DELETE FROM customers",
        "DROP TABLE customers",
        "ATTACH DATABASE ':memory:' AS m",
        "PRAGMA table_info(customers)",
    ],
)
def test_writes_and_admin_denied(sql, admin, demo_db):
    with pytest.raises(ExecutionError):
        run(sql, admin, demo_db)


@pytest.mark.parametrize("fn", ["zeroblob(1000000000)", "randomblob(10)", "load_extension('x')"])
def test_dangerous_functions_denied_by_engine(fn, admin, demo_db):
    with pytest.raises(ExecutionError):
        run(f"SELECT {fn}", admin, demo_db)


def test_single_value_size_is_capped(admin, demo_db):
    with pytest.raises(ExecutionError):
        run(
            "SELECT replace(printf('%050d', 0), '0', 'abcdefghij')",
            admin,
            demo_db,
            max_value_bytes=100,
        )


def test_total_result_size_is_capped(admin, demo_db):
    with pytest.raises(ExecutionError, match="too large"):
        run("SELECT name, email FROM customers", admin, demo_db, max_result_bytes=50)


def test_row_limit_and_truncation(admin, demo_db):
    result = run("SELECT * FROM customers", admin, demo_db, max_rows=2)
    assert len(result["rows"]) == 2 and result["truncated"] is True


def test_blob_values_are_json_safe(admin, demo_db):
    assert run("SELECT x'00ff'", admin, demo_db)["rows"] == [["<blob 2 bytes>"]]


def test_recursive_cte_runs(admin, demo_db):
    sql = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x < 5) SELECT SUM(x) FROM n"
    assert run(sql, admin, demo_db)["rows"] == [[15]]


def test_runaway_recursive_cte_times_out(admin, demo_db):
    sql = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n) SELECT MAX(x) FROM n"
    with pytest.raises(ExecutionError, match="timed out"):
        run(sql, admin, demo_db, timeout=0.3)
