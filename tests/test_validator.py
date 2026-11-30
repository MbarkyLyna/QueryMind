import pytest

from app.validator import ValidationError, validate_sql

ALLOWED = {"customers", "orders"}


def test_simple_select_is_accepted():
    assert validate_sql("SELECT * FROM customers", ALLOWED)


def test_join_between_allowed_tables():
    sql = "SELECT c.name, o.status FROM customers c JOIN orders o ON o.customer_id = c.id"
    assert validate_sql(sql, ALLOWED)


def test_cte_is_accepted():
    sql = "WITH recent AS (SELECT * FROM orders) SELECT * FROM recent"
    assert validate_sql(sql, ALLOWED)


def test_union_of_allowed_tables():
    assert validate_sql("SELECT id FROM customers UNION SELECT id FROM orders", ALLOWED)


def test_table_outside_whitelist_is_rejected():
    with pytest.raises(ValidationError):
        validate_sql("SELECT * FROM employees", ALLOWED)


def test_forbidden_table_hidden_in_subquery():
    with pytest.raises(ValidationError):
        validate_sql("SELECT * FROM customers WHERE id IN (SELECT id FROM employees)", ALLOWED)


def test_forbidden_table_in_union():
    with pytest.raises(ValidationError):
        validate_sql("SELECT id FROM customers UNION SELECT id FROM employees", ALLOWED)


@pytest.mark.parametrize("sql", [
    "INSERT INTO customers (name) VALUES ('x')",
    "UPDATE customers SET name = 'x'",
    "DELETE FROM customers",
    "DROP TABLE customers",
    "CREATE TABLE t (id INTEGER)",
    "ALTER TABLE customers ADD COLUMN x TEXT",
    "PRAGMA table_info(customers)",
    "ATTACH DATABASE 'other.db' AS other",
])
def test_write_and_admin_statements_are_rejected(sql):
    with pytest.raises(ValidationError):
        validate_sql(sql, ALLOWED)


def test_multiple_statements_are_rejected():
    with pytest.raises(ValidationError):
        validate_sql("SELECT * FROM customers; DROP TABLE customers", ALLOWED)


def test_sqlite_master_is_rejected():
    with pytest.raises(ValidationError):
        validate_sql("SELECT * FROM sqlite_master", ALLOWED)


def test_schema_qualified_name_is_rejected():
    with pytest.raises(ValidationError):
        validate_sql("SELECT * FROM main.customers", ALLOWED)


def test_table_valued_function_is_rejected():
    with pytest.raises(ValidationError):
        validate_sql("SELECT * FROM pragma_table_info('customers')", ALLOWED)


def test_dangerous_function_is_rejected():
    with pytest.raises(ValidationError):
        validate_sql("SELECT load_extension('evil')", ALLOWED)


def test_empty_query_is_rejected():
    with pytest.raises(ValidationError):
        validate_sql("   ", ALLOWED)


def test_table_names_are_case_insensitive():
    assert validate_sql("SELECT * FROM CUSTOMERS", ALLOWED)
