"""Tests for the execution layer. They bypass the validator on purpose,
to prove the database connection itself refuses unsafe queries."""
import sqlite3

import pytest

from app.db import ExecutionError, execute_readonly, get_schema_ddl


@pytest.fixture()
def db_path(tmp_path):
    path = tmp_path / "test.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE secrets (id INTEGER PRIMARY KEY, value TEXT);
        INSERT INTO customers VALUES (1, 'Amine'), (2, 'Sarra'), (3, 'Youssef');
        INSERT INTO secrets VALUES (1, 'top-secret');
        """
    )
    conn.commit()
    conn.close()
    return str(path)


def test_allowed_read_works(db_path):
    result = execute_readonly("SELECT * FROM customers", {"customers"}, db_path=db_path)
    assert result["columns"] == ["id", "name"]
    assert len(result["rows"]) == 3


def test_unlisted_table_is_denied_by_authorizer(db_path):
    with pytest.raises(ExecutionError):
        execute_readonly("SELECT * FROM secrets", {"customers"}, db_path=db_path)


def test_sqlite_master_is_denied(db_path):
    with pytest.raises(ExecutionError):
        execute_readonly("SELECT * FROM sqlite_master", {"customers"}, db_path=db_path)


@pytest.mark.parametrize("sql", [
    "INSERT INTO customers VALUES (9, 'x')",
    "DELETE FROM customers",
    "DROP TABLE customers",
])
def test_writes_are_denied(db_path, sql):
    with pytest.raises(ExecutionError):
        execute_readonly(sql, {"customers"}, db_path=db_path)


def test_row_limit_and_truncation(db_path):
    result = execute_readonly("SELECT * FROM customers", {"customers"}, db_path=db_path, max_rows=2)
    assert len(result["rows"]) == 2
    assert result["truncated"] is True


def test_schema_only_contains_allowed_tables(db_path):
    ddl = get_schema_ddl(db_path, {"customers"})
    assert "customers" in ddl
    assert "secrets" not in ddl
