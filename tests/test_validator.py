import pytest

from querymind.validator import ValidationError, validate_sql


@pytest.fixture()
def sales(schema):
    from querymind.schema import resolve_access

    return resolve_access(
        {t: None for t in ("customers", "products", "orders", "order_items")}, schema
    )


def ok(sql, access, schema):
    return validate_sql(sql, access, schema)


def rejected(sql, access, schema):
    with pytest.raises(ValidationError):
        validate_sql(sql, access, schema)


def test_simple_select(sales, schema):
    assert ok("SELECT * FROM customers", sales, schema)


def test_join(sales, schema):
    ok(
        "SELECT c.name, o.status FROM customers c JOIN orders o ON o.customer_id = c.id",
        sales,
        schema,
    )


def test_cte_and_union(sales, schema):
    ok("WITH r AS (SELECT * FROM orders) SELECT * FROM r", sales, schema)
    ok("SELECT id FROM customers UNION SELECT id FROM orders", sales, schema)


def test_recursive_cte_is_accepted(sales, schema):
    ok(
        "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x < 5) SELECT x FROM n",
        sales,
        schema,
    )


def test_table_case_insensitive(sales, schema):
    ok("SELECT * FROM CUSTOMERS", sales, schema)


def test_table_outside_role(sales, schema):
    rejected("SELECT * FROM employees", sales, schema)
    rejected("SELECT * FROM customers WHERE id IN (SELECT id FROM employees)", sales, schema)
    rejected("SELECT id FROM customers UNION SELECT id FROM employees", sales, schema)


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO customers (name) VALUES ('x')",
        "UPDATE customers SET name = 'x'",
        "DELETE FROM customers",
        "DROP TABLE customers",
        "CREATE TABLE t (id INTEGER)",
        "ALTER TABLE customers ADD COLUMN x TEXT",
        "PRAGMA table_info(customers)",
        "ATTACH DATABASE 'other.db' AS other",
        "SELECT * FROM customers; DROP TABLE customers",
        "  ",
    ],
)
def test_writes_admin_multi_and_empty_rejected(sql, sales, schema):
    rejected(sql, sales, schema)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM sqlite_master",
        "SELECT * FROM main.customers",
        "SELECT * FROM pragma_table_info('customers')",
    ],
)
def test_system_and_special_tables(sql, sales, schema):
    rejected(sql, sales, schema)


@pytest.mark.parametrize(
    "fn",
    [
        "load_extension('evil')",
        "zeroblob(1000000000)",
        "randomblob(1000000000)",
        "hex(zeroblob(1000000000))",
        "ZEROBLOB(5)",
    ],
)
def test_dangerous_functions(fn, sales, schema):
    rejected(f"SELECT {fn}", sales, schema)


def test_cte_shadowing_a_forbidden_table_is_rejected(sales, schema):
    rejected("WITH employees AS (SELECT 1 AS salary) SELECT * FROM employees", sales, schema)


def test_cte_shadowing_an_allowed_table_is_rejected(sales, schema):
    rejected("WITH orders AS (SELECT * FROM customers) SELECT * FROM orders", sales, schema)


# ---- column-level access ----
def test_restricted_column_is_rejected(support, schema):
    rejected("SELECT email FROM customers", support, schema)
    rejected("SELECT c.email FROM customers c", support, schema)
    rejected("SELECT name FROM customers WHERE email LIKE '%@example.com'", support, schema)
    rejected("SELECT name FROM customers ORDER BY email", support, schema)
    rejected("SELECT rowid FROM customers", support, schema)


def test_restricted_column_hidden_in_subquery_or_cte(support, schema):
    rejected("SELECT x FROM (SELECT email AS x FROM customers)", support, schema)
    rejected("WITH t AS (SELECT email FROM customers) SELECT * FROM t", support, schema)


def test_select_star_is_expanded_to_allowed_columns(support, schema):
    sql = ok("SELECT * FROM customers", support, schema)
    assert "email" not in sql.lower()
    assert "country" in sql.lower()


def test_qualified_star_and_nested_star_are_expanded(support, schema):
    assert "email" not in ok("SELECT c.* FROM customers c", support, schema).lower()
    assert "email" not in ok("SELECT * FROM (SELECT * FROM customers)", support, schema).lower()


def test_count_star_is_left_alone(support, schema):
    sql = ok("SELECT COUNT(*) FROM customers", support, schema)
    assert "COUNT(*)" in sql


def test_query_without_star_is_returned_unchanged(admin, schema):
    assert ok("SELECT COUNT(*) FROM orders", admin, schema) == "SELECT COUNT(*) FROM orders"
