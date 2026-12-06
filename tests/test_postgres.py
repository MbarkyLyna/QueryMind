"""PostgreSQL integration tests against a real server.

Skipped unless QUERYMIND_TEST_PG_ADMIN_DSN points at a superuser connection, e.g.
    postgresql://postgres:secret@localhost:5432/postgres
The tests create and drop their own databases (qm_it_chinook, qm_it_demo) and roles.
"""

import os
from urllib.parse import urlsplit, urlunsplit

import pytest

from querymind.datasets import DATASETS
from querymind.db import ExecutionError, execute_readonly
from querymind.demo import create_demo_db
from querymind.evaluation.metrics import is_ordered, results_match
from querymind.evaluation.runner import OracleBackend, evaluate, load_questions, localize
from querymind.evaluation.variants import VariantSpec, variant_databases
from querymind.pgtools import connect, migrate_sqlite_to_postgres, setup_roles
from querymind.pipeline import PipelineConfig
from querymind.schema import load_schema, resolve_access
from tests.conftest import ROOT, SUPPORT

ADMIN_DSN = os.getenv("QUERYMIND_TEST_PG_ADMIN_DSN")
pytestmark = pytest.mark.skipif(not ADMIN_DSN, reason="QUERYMIND_TEST_PG_ADMIN_DSN not set")

APP_USER, APP_PASSWORD = "qm_app", "qm_app_pw"


def _dsn(dbname: str, user: str | None = None, password: str | None = None) -> str:
    parts = urlsplit(ADMIN_DSN)
    netloc = parts.netloc
    if user:
        host = parts.netloc.rsplit("@", 1)[-1]
        netloc = f"{user}:{password}@{host}"
    return urlunsplit((parts.scheme, netloc, "/" + dbname, "", ""))


def _recreate(dbname: str) -> None:
    with connect(ADMIN_DSN) as conn:
        conn.autocommit = True
        conn.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{dbname}"')


@pytest.fixture(scope="module")
def chinook():
    _recreate("qm_it_chinook")
    admin = _dsn("qm_it_chinook")
    migrate_sqlite_to_postgres(DATASETS["chinook"].db_path, admin)
    setup_roles(admin, DATASETS["chinook"].access_path, APP_USER, APP_PASSWORD)
    return _dsn("qm_it_chinook", APP_USER, APP_PASSWORD)


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    path = create_demo_db(tmp_path_factory.mktemp("pgdemo") / "demo.db")
    _recreate("qm_it_demo")
    admin = _dsn("qm_it_demo")
    migrate_sqlite_to_postgres(str(path), admin)
    setup_roles(admin, str(ROOT / "config/access.yaml"), APP_USER, APP_PASSWORD)
    return str(path), _dsn("qm_it_demo", APP_USER, APP_PASSWORD)


def run(dsn, sql, role="admin", **kw):
    return execute_readonly(sql, {}, dsn, role=role, **kw)


# ---------- correctness ----------
def test_schema_introspection_matches_sqlite(chinook):
    pg, lite = load_schema(chinook), load_schema(DATASETS["chinook"].db_path)
    assert pg.dialect == "postgres" and lite.dialect == "sqlite"
    assert set(pg.tables) == set(lite.tables)
    for t in lite.tables:
        assert [c.name for c in pg.tables[t]] == [c.name for c in lite.tables[t]], t
    assert any(c.fk for c in pg.tables["invoice"])  # foreign keys survive
    assert ("mediatype", "name") in pg.samples  # value hints work on VARCHAR


@pytest.mark.parametrize("name", ["chinook", "demo"])
def test_gold_answers_are_identical_on_sqlite_and_postgres(name, chinook, demo):
    """The transpiled gold queries must mean the same thing on both engines."""
    lite_db, pg_dsn = (DATASETS["chinook"].db_path, chinook) if name == "chinook" else demo
    questions = load_questions(DATASETS[name].questions_path)
    lite_schema = load_schema(lite_db)
    lite_access = resolve_access({t: None for t in lite_schema.tables}, lite_schema)
    for q in questions:
        pg_q = localize(q, "postgres")
        lite = execute_readonly(q["gold_sql"], lite_access, lite_db, max_rows=100000, timeout=30)
        pg = run(pg_dsn, pg_q["gold_sql"], max_rows=100000, timeout=30)
        assert results_match(lite["rows"], pg["rows"], is_ordered(q["gold_sql"])), (
            f"{q['id']}: {q['question']}\nsqlite: {lite['rows'][:3]}\npostgres: {pg['rows'][:3]}"
            f"\n{pg_q['gold_sql']}"
        )


@pytest.mark.parametrize("name", ["chinook", "demo"])
async def test_oracle_scores_100_percent_on_postgres(name, chinook, demo):
    dsn = chinook if name == "chinook" else demo[1]
    ds = DATASETS[name]
    oracle = OracleBackend()
    cfg = PipelineConfig(
        db_path=dsn, notes_path=ds.notes_path, max_repairs=0, retry_on_empty=False, max_rows=100000
    )  # fmt: skip
    run_ = await evaluate(
        {}, oracle, load_questions(ds.questions_path), cfg,
        set_current=lambda sql: setattr(oracle, "current", sql), progress=False,
    )  # fmt: skip
    assert run_["summary"]["accuracy"] == 1.0, [
        r["id"] for r in run_["records"] if not r["correct"]
    ]


# ---------- database-enforced security ----------
def test_support_role_is_blocked_from_restricted_columns_by_the_database(chinook):
    assert run(chinook, "SELECT firstname FROM customer LIMIT 1", role="support")["rows"]
    for sql in (
        "SELECT email FROM customer",
        "SELECT phone FROM customer",
        "SELECT * FROM customer",  # * includes columns the role was never granted
        "SELECT billingaddress FROM invoice",
        "SELECT * FROM employee",
    ):
        with pytest.raises(ExecutionError, match="permission denied"):
            run(chinook, sql, role="support")


def test_analyst_role_cannot_touch_personal_tables(chinook):
    assert run(chinook, "SELECT COUNT(*) FROM track", role="analyst")["rows"] == [[3503]]
    with pytest.raises(ExecutionError, match="permission denied"):
        run(chinook, "SELECT * FROM customer", role="analyst")


def test_application_login_role_has_no_privileges_of_its_own(chinook):
    with connect(chinook) as conn, pytest.raises(Exception, match="permission denied"):
        conn.execute("SELECT * FROM genre")


def test_session_is_read_only_even_for_the_admin_role(chinook):
    for sql in ("SELECT 1; DELETE FROM genre", "DELETE FROM genre", "CREATE TABLE x (a int)"):
        with pytest.raises(ExecutionError):
            run(chinook, sql)
    assert run(chinook, "SELECT COUNT(*) FROM genre")["rows"] == [[25]]


def test_a_query_cannot_escalate_its_role(chinook):
    sql = "SELECT set_config('role', 'qm_admin', true), email FROM customer"
    with pytest.raises(ExecutionError):
        run(chinook, sql, role="support")
    assert run(chinook, "SELECT current_user", role="support")["rows"] == [["qm_support"]]


def test_statement_timeout(chinook):
    with pytest.raises(ExecutionError, match="timed out"):
        run(chinook, "SELECT pg_sleep(10)", timeout=0.5)


def test_row_cap(chinook):
    res = run(chinook, "SELECT * FROM playlisttrack", max_rows=5)
    assert len(res["rows"]) == 5 and res["truncated"] is True


def test_runaway_query_is_stopped(chinook):
    with pytest.raises(ExecutionError, match="timed out"):
        run(chinook, "SELECT * FROM generate_series(1, 1000000000)", timeout=0.5)


def test_values_are_json_safe(chinook):
    res = run(chinook, "SELECT invoicedate, total FROM invoice ORDER BY invoiceid LIMIT 1")
    assert isinstance(res["rows"][0][0], str) and isinstance(res["rows"][0][1], float)


# ---------- the whole API on PostgreSQL ----------
def test_ask_endpoint_end_to_end_on_postgres(chinook, client, use_backend, monkeypatch):
    from querymind.config import settings

    ds = DATASETS["chinook"]
    monkeypatch.setattr(settings, "db_path", chinook)
    monkeypatch.setattr(settings, "access_config", ds.access_path)
    monkeypatch.setattr(settings, "schema_notes", ds.notes_path)
    use_backend("SELECT * FROM Customer")
    r = client.post("/ask", json={"question": "show customers"}, headers=SUPPORT)
    assert r.status_code == 200
    body = r.json()
    assert "email" not in body["columns"] and len(body["rows"]) == 59
    assert all("@" not in str(v) for row in body["rows"] for v in row)
    use_backend("SELECT Email FROM Customer")
    assert client.post("/ask", json={"question": "all emails"}, headers=SUPPORT).status_code == 403


# ---------- altered copies for scoring ----------
def test_variant_copies_are_valid_smaller_shuffled_and_dropped_afterwards(chinook):
    spec = VariantSpec(count=2, shuffled=1, admin_dsn=ADMIN_DSN)
    full = run(chinook, "SELECT COUNT(*) FROM invoice")["rows"][0][0]
    agree = (
        "SELECT COUNT(*) FROM invoice i JOIN customer c ON c.customerid = i.customerid "
        "WHERE i.billingcountry = c.country"
    )
    agree_full = run(chinook, agree)["rows"][0][0]
    with variant_databases(chinook, spec) as copies:
        assert len(copies) == 3
        for dsn in copies[:2]:  # rows removed; the application login works on a copy
            n = run(dsn, "SELECT COUNT(*) FROM invoice")["rows"][0][0]
            assert 0.3 * full < n < 0.8 * full
            orphans = run(
                dsn,
                "SELECT COUNT(*) FROM invoice WHERE customerid NOT IN (SELECT customerid FROM customer)",
            )["rows"][0][0]
            assert orphans == 0
            assert run(dsn, "SELECT COUNT(*) FROM genre")["rows"][0][0] == 25  # lookup kept whole
        a, b = (run(d, "SELECT invoiceid FROM invoice ORDER BY 1")["rows"] for d in copies[:2])
        assert a != b
        shuffled = copies[2]  # every row kept, ordinary values moved, keys and references intact
        assert run(shuffled, "SELECT COUNT(*) FROM invoice")["rows"][0][0] == full
        assert run(shuffled, agree)["rows"][0][0] < agree_full / 2
        assert (
            run(shuffled, "SELECT SUM(total) FROM invoice")["rows"]
            == run(chinook, "SELECT SUM(total) FROM invoice")["rows"]
        )
        assert (
            run(
                shuffled,
                "SELECT COUNT(*) FROM invoiceline il WHERE il.invoiceid NOT IN (SELECT invoiceid FROM invoice)",
            )["rows"][0][0]
            == 0
        )
    with connect(ADMIN_DSN) as conn:
        left = conn.execute(
            "SELECT datname FROM pg_database WHERE datname LIKE 'qm_it_chinook_qmvariant%'"
        ).fetchall()
    assert left == []
    assert run(chinook, "SELECT COUNT(*) FROM invoice")["rows"][0][0] == full


async def test_oracle_scores_100_percent_on_postgres_copies(chinook):
    ds = DATASETS["chinook"]
    oracle = OracleBackend()
    cfg = PipelineConfig(
        db_path=chinook, notes_path=ds.notes_path, max_repairs=0, retry_on_empty=False, max_rows=100000
    )  # fmt: skip
    with variant_databases(chinook, VariantSpec(admin_dsn=ADMIN_DSN)) as copies:
        run_ = await evaluate(
            {}, oracle, load_questions(ds.questions_path), cfg,
            set_current=lambda sql: setattr(oracle, "current", sql), progress=False,
            variants=copies,
        )  # fmt: skip
    s = run_["summary"]
    assert s["accuracy"] == s["accuracy_strict"] == 1.0, [
        r["id"] for r in run_["records"] if not r["correct"]
    ]
    assert all(r["variants_checked"] + r["variants_skipped"] == 4 for r in run_["records"])
