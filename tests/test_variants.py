"""Scoring against altered copies of the database: a coincidental match must not count."""

import sqlite3

import pytest

from querymind.datasets import DATASETS
from querymind.db import execute_readonly
from querymind.evaluation.runner import (
    OracleBackend,
    evaluate,
    fmt_table,
    load_questions,
    rescore_run,
)
from querymind.evaluation.variants import (
    VariantError,
    VariantSpec,
    judge,
    tie_effect,
    tie_probes,
    variant_databases,
)
from querymind.pipeline import PipelineConfig
from querymind.schema import load_schema, resolve_access
from tests.conftest import ROOT

CH = DATASETS["chinook"]


@pytest.fixture(scope="module")
def access():
    schema = load_schema(CH.db_path)
    return resolve_access({t: None for t in schema.tables}, schema)


def rows(sql, access, target=CH.db_path):
    return execute_readonly(sql, access, target, max_rows=100000)["rows"]


def count(target, table, access):
    return rows(f"SELECT COUNT(*) FROM {table}", access, target)[0][0]


# ------------------------------------------------------------------------- building the copies
def test_copies_are_smaller_valid_databases_and_leave_the_original_alone(access):
    tables = ("Track", "Invoice", "InvoiceLine", "Customer", "MediaType", "Genre")
    before = {t: count(CH.db_path, t, access) for t in tables}
    with variant_databases(CH.db_path, VariantSpec(count=3, shuffled=0, fraction=0.3)) as copies:
        assert len(copies) == 3 and len(set(copies)) == 3
        for path in copies:
            now = {t: count(path, t, access) for t in tables}
            for big in ("Track", "Invoice", "InvoiceLine", "Customer"):
                assert 0.1 * before[big] < now[big] < 0.8 * before[big], (big, now[big])
            assert now["MediaType"] == before["MediaType"]  # lookup tables stay whole
            assert now["Genre"] == before["Genre"]
            con = sqlite3.connect(path)
            assert con.execute("PRAGMA foreign_key_check").fetchall() == []  # no orphans
            con.close()
        ids = [{r[0] for r in rows("SELECT TrackId FROM Track", access, p)} for p in copies]
        assert ids[0] != ids[1] != ids[2]  # different seeds remove different rows
    assert {t: count(CH.db_path, t, access) for t in tables} == before


def test_nullable_references_are_cleared_and_required_ones_cascade(tmp_path):
    db = tmp_path / "fk.db"
    con = sqlite3.connect(db)
    con.executescript(
        "CREATE TABLE parent(id INTEGER PRIMARY KEY);"
        "CREATE TABLE must(id INTEGER PRIMARY KEY, p INTEGER NOT NULL REFERENCES parent(id));"
        "CREATE TABLE may(id INTEGER PRIMARY KEY, p INTEGER REFERENCES parent(id));"
    )
    for i in range(1, 101):
        con.execute("INSERT INTO parent VALUES (?)", (i,))
        con.execute("INSERT INTO must VALUES (?, ?)", (i, i))
        con.execute("INSERT INTO may VALUES (?, ?)", (i, i))
    con.commit()
    con.close()
    with variant_databases(str(db), VariantSpec(count=1, shuffled=0, fraction=0.5, min_rows=0)) as (
        copy,
    ):
        c = sqlite3.connect(copy)
        parents = c.execute("SELECT COUNT(*) FROM parent").fetchone()[0]
        assert parents == 50
        assert (
            c.execute("SELECT COUNT(*) FROM must WHERE p IN (SELECT id FROM parent)").fetchone()[0]
            == c.execute("SELECT COUNT(*) FROM must").fetchone()[0]
        )
        assert (
            c.execute("SELECT COUNT(*) FROM must").fetchone()[0] < 50
        )  # removed with their parents
        may_rows = c.execute("SELECT COUNT(*) FROM may").fetchone()[0]
        assert 0 < may_rows < 100
        assert c.execute("SELECT COUNT(*) FROM may WHERE p IS NULL").fetchone()[0] > 0  # cleared
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        c.close()


def test_copies_are_reproducible_and_temporary(access):
    spec = VariantSpec(count=2, shuffled=0, seed=7)
    with variant_databases(CH.db_path, spec) as first:
        a = rows("SELECT TrackId FROM Track ORDER BY 1", access, first[0])
    with variant_databases(CH.db_path, spec) as second:
        assert rows("SELECT TrackId FROM Track ORDER BY 1", access, second[0]) == a
        kept = second[0]
    with pytest.raises(sqlite3.OperationalError):
        sqlite3.connect(f"file:{kept}?mode=ro", uri=True).execute("SELECT 1 FROM Track")


def test_a_table_is_never_emptied(tmp_path):
    db = tmp_path / "tiny.db"
    con = sqlite3.connect(db)
    con.executescript(
        "CREATE TABLE one(a); INSERT INTO one VALUES (1);"
        "CREATE TABLE two(a); INSERT INTO two VALUES (1),(2);"
    )
    con.commit()
    con.close()
    with variant_databases(str(db), VariantSpec(count=1, shuffled=0, fraction=0.9, min_rows=0)) as (
        copy,
    ):
        c = sqlite3.connect(copy)
        assert c.execute("SELECT COUNT(*) FROM one").fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM two").fetchone()[0] == 1
        c.close()


def test_zero_variants_and_bad_specs():
    with variant_databases(CH.db_path, VariantSpec(count=0, shuffled=0)) as copies:
        assert copies == []
    for bad in (dict(fraction=0), dict(fraction=1), dict(count=-1), dict(shuffled=-1)):
        with pytest.raises(ValueError):
            VariantSpec(**bad)


def test_postgres_copies_need_an_admin_connection():
    with (
        pytest.raises(VariantError, match="superuser"),
        variant_databases("postgresql://u:p@localhost:5432/qm", VariantSpec()),
    ):
        pass


def test_shuffled_copy_keeps_keys_and_moves_ordinary_values(access):
    from collections import Counter

    with variant_databases(CH.db_path, VariantSpec(count=0, shuffled=1)) as (copy,):
        orig, dup = sqlite3.connect(CH.db_path), sqlite3.connect(copy)

        def column(con, table, col):
            return [r[0] for r in con.execute(f"SELECT {col} FROM {table} ORDER BY rowid")]

        assert dup.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert dup.execute("PRAGMA foreign_key_check").fetchall() == []
        for table, col in (
            ("Track", "TrackId"),
            ("Invoice", "CustomerId"),
            ("Invoice", "InvoiceId"),
        ):
            assert column(dup, table, col) == column(orig, table, col)  # keys do not move
        for table, col in (("Invoice", "BillingCountry"), ("Invoice", "Total"), ("Track", "Name")):
            a, b = column(orig, table, col), column(dup, table, col)
            assert Counter(a) == Counter(b) and a != b  # same values, other rows
        same = "SELECT COUNT(*) FROM Invoice i JOIN Customer c USING (CustomerId) WHERE i.BillingCountry = c.Country"
        assert orig.execute(same).fetchone()[0] == 412
        assert dup.execute(same).fetchone()[0] < 100  # the two columns no longer agree
        orig.close()
        dup.close()


# ------------------------------------------------------------------------------- judging answers
def test_a_coincidental_match_on_the_real_data_is_rejected(access):
    """Every track has an album today, so the join changes nothing on the real data. Track.AlbumId
    may be NULL, though, and the join silently drops such tracks: the query is not the gold one."""
    gold = "SELECT COUNT(*) FROM Track"
    pred = "SELECT COUNT(*) FROM Track t JOIN Album a ON a.AlbumId = t.AlbumId"
    assert rows(gold, access) == rows(pred, access)
    with variant_databases(CH.db_path, VariantSpec()) as copies:
        v = judge(
            gold, pred, rows(gold, access), rows(pred, access), False, "sqlite", access, copies
        )
    assert v.original and not v.lenient and not v.strict


def test_an_extra_join_on_a_required_key_is_equivalent_and_accepted(access):
    """Invoice.CustomerId is NOT NULL and a foreign key: on any valid database this join is a
    no-op, so it must not be punished (copies with orphaned invoices would wrongly do so)."""
    gold = "SELECT COUNT(*) FROM Invoice"
    pred = "SELECT COUNT(*) FROM Invoice i JOIN Customer c ON c.CustomerId = i.CustomerId"
    with variant_databases(CH.db_path, VariantSpec()) as copies:
        v = judge(
            gold, pred, rows(gold, access), rows(pred, access), False, "sqlite", access, copies
        )
    assert v.lenient and v.strict and v.checked == 4


def test_columns_that_agree_only_by_accident_are_told_apart(access):
    """Customer.Country equals Invoice.BillingCountry for every invoice today. They are different
    facts, and a shuffled copy shows it."""
    gold = "SELECT BillingCountry, SUM(Total) FROM Invoice GROUP BY BillingCountry"
    pred = ("SELECT c.Country, SUM(i.Total) FROM Invoice i JOIN Customer c "
            "ON c.CustomerId = i.CustomerId GROUP BY c.Country")  # fmt: skip
    assert sorted(rows(gold, access)) == sorted(rows(pred, access))
    with variant_databases(CH.db_path, VariantSpec(count=0, shuffled=1)) as copies:
        v = judge(
            gold, pred, rows(gold, access), rows(pred, access), False, "sqlite", access, copies
        )
    assert v.original and not v.lenient


def test_a_correct_rewrite_matches_on_every_copy(access):
    gold = "SELECT Country, COUNT(*) FROM Customer GROUP BY Country"
    pred = "SELECT COUNT(CustomerId), Country FROM Customer GROUP BY Country"
    with variant_databases(CH.db_path, VariantSpec()) as copies:
        v = judge(
            gold, pred, rows(gold, access), rows(pred, access), False, "sqlite", access, copies
        )
    assert (v.original, v.lenient, v.strict) == (True, True, False)  # columns swapped
    assert v.checked == 4 and v.skipped == 0


def make_db(path, ddl):
    con = sqlite3.connect(path)
    con.executescript(ddl)
    con.commit()
    con.close()
    schema = load_schema(str(path))
    return str(path), resolve_access({t: None for t in schema.tables}, schema)


def test_a_prediction_that_fails_on_a_copy_is_wrong(tmp_path):
    real, access = make_db(
        tmp_path / "real.db",
        "CREATE TABLE a(x); CREATE TABLE b(x);INSERT INTO a VALUES (1); INSERT INTO b VALUES (1);",
    )
    copy, _ = make_db(tmp_path / "copy.db", "CREATE TABLE a(x); INSERT INTO a VALUES (1);")
    gold, pred = "SELECT COUNT(*) FROM a", "SELECT COUNT(*) FROM b"
    run = lambda sql, db: execute_readonly(sql, access, db, max_rows=10)["rows"]  # noqa: E731
    v = judge(gold, pred, run(gold, real), run(pred, real), False, "sqlite", access, [copy])
    assert v.original and not v.lenient


def test_a_copy_where_the_gold_query_cannot_run_is_skipped(tmp_path):
    real, access = make_db(tmp_path / "real.db", "CREATE TABLE a(x); INSERT INTO a VALUES (1);")
    empty, _ = make_db(tmp_path / "empty.db", "CREATE TABLE other(x);")
    gold = "SELECT COUNT(*) FROM a"
    rows_ = execute_readonly(gold, access, real, max_rows=10)["rows"]
    v = judge(gold, gold, rows_, rows_, False, "sqlite", access, [empty])
    assert v.lenient and (v.checked, v.skipped) == (0, 1)


# ---------------------------------------------------------------------------------------- ties
TIED = "CREATE TABLE t(name, v); INSERT INTO t VALUES ('a', 5), ('b', 5), ('c', 3);"


def test_tie_probes(tmp_path):
    assert tie_probes("SELECT name FROM t", 1, "sqlite") is None
    assert tie_probes("SELECT name FROM t WHERE v > (SELECT AVG(v) FROM t)", 1, "sqlite") is None
    asc, desc, limited = tie_probes("SELECT name, v FROM t ORDER BY v DESC LIMIT 1", 2, "sqlite")
    assert limited and asc != desc
    assert tie_probes("SELECT name, v FROM t ORDER BY v", 2, "sqlite")[2] is False
    db, access = make_db(tmp_path / "t.db", TIED)

    def effect(sql):
        return tie_effect(sql, 2, "sqlite", access, db, None)

    assert effect("SELECT name, v FROM t ORDER BY v DESC LIMIT 1") == "set"  # a or b?
    assert effect("SELECT name, v FROM t ORDER BY v DESC LIMIT 3") == "order"  # all, in some order
    assert effect("SELECT name, v FROM t ORDER BY v DESC") == "order"
    assert effect("SELECT name, v FROM t ORDER BY name") == "none"
    assert effect("SELECT name, v FROM t ORDER BY v DESC LIMIT 2 OFFSET 2") == "none"  # only c
    assert effect("SELECT name, v FROM t") == "none"


def test_a_tie_on_a_copy_does_not_turn_a_correct_answer_into_a_wrong_one(tmp_path):
    """Two correct queries may pick different rows among tied ones: that copy is skipped."""
    db, access = make_db(tmp_path / "t.db", TIED)
    gold = "SELECT name, v FROM t ORDER BY v DESC LIMIT 1"
    pred = "SELECT name, v FROM t ORDER BY v DESC, name DESC LIMIT 1"  # 'b' where the gold says 'a'
    real = [("a", 5)]  # what both returned on the real data, where there was no tie
    v = judge(gold, pred, real, real, True, "sqlite", access, [db])
    assert v.lenient and (v.checked, v.skipped) == (0, 1)


def test_ordered_results_without_limit_ignore_the_order_of_tied_rows_only(tmp_path):
    db, access = make_db(tmp_path / "t.db", TIED)
    gold = "SELECT name, v FROM t ORDER BY v DESC"
    tied_order = "SELECT name, v FROM t ORDER BY v DESC, name DESC"  # b, a, c
    wrong_order = "SELECT name, v FROM t ORDER BY v ASC"  # c, a, b
    real = [("a", 5), ("b", 5), ("c", 3)]
    ok = judge(gold, tied_order, real, real, True, "sqlite", access, [db])
    assert ok.lenient and ok.checked == 1
    # on a copy without ties the order is part of the answer
    distinct, access2 = make_db(
        tmp_path / "d.db",
        "CREATE TABLE t(name, v);INSERT INTO t VALUES ('a', 5), ('b', 4), ('c', 3);",
    )
    bad = judge(gold, wrong_order, real, real, True, "sqlite", access2, [distinct])
    assert bad.original and not bad.lenient


# --------------------------------------------------------------------------- through the harness
def cfg_for(ds, repairs=0):
    return PipelineConfig(
        db_path=ds.db_path, notes_path=ds.notes_path or None, max_repairs=repairs,
        retry_on_empty=False, max_rows=100000,
    )  # fmt: skip


@pytest.mark.parametrize("name", ["chinook", "demo"])
async def test_oracle_scores_100_percent_on_every_copy(name, demo_db):
    ds = DATASETS[name]
    if name == "demo":
        ds = type(ds)(name, demo_db, str(ROOT / "config/schema_notes.yaml"), ds.questions_path, "")
    oracle = OracleBackend()
    with variant_databases(ds.db_path, VariantSpec()) as copies:
        run = await evaluate(
            {}, oracle, load_questions(ds.questions_path), cfg_for(ds),
            set_current=lambda sql: setattr(oracle, "current", sql), progress=False,
            variants=copies,
        )  # fmt: skip
    s = run["summary"]
    assert s["accuracy"] == s["accuracy_strict"] == s["accuracy_original"] == 1.0
    assert all(r["variants_checked"] + r["variants_skipped"] == 4 for r in run["records"])


class Scripted:
    def __init__(self, sql):
        self.sql = sql

    async def chat(self, messages, temperature=0.0):
        return self.sql


COINCIDENCE = {
    "id": "x1",
    "difficulty": "easy",
    "tags": ["count"],
    "question": "How many tracks are there?",
    "gold_sql": "SELECT COUNT(*) FROM Track",
}
JOIN_ANSWER = "SELECT COUNT(*) FROM Track t JOIN Album a ON a.AlbumId = t.AlbumId"


async def test_harness_reports_a_coincidental_match_and_all_three_accuracies():
    cfg = cfg_for(CH)
    right = {**COINCIDENCE, "id": "x2", "question": "How many customers are there?",
             "gold_sql": "SELECT COUNT(*) FROM Customer"}  # fmt: skip
    with variant_databases(CH.db_path, VariantSpec()) as copies:
        # the same scripted reply answers both questions: only x1 is a coincidence
        run = await evaluate({}, Scripted(JOIN_ANSWER), [COINCIDENCE], cfg, progress=False,
                             variants=copies)  # fmt: skip
        ok = await evaluate({}, Scripted("SELECT COUNT(*) FROM Customer"), [right], cfg,
                            progress=False, variants=copies)  # fmt: skip
    rec = run["records"][0]
    assert rec["outcome"] == "coincidental" and not rec["correct"] and rec["correct_original"]
    assert run["summary"]["accuracy"] == 0.0 and run["summary"]["accuracy_original"] == 1.0
    assert ok["records"][0]["outcome"] == "correct" and ok["summary"]["accuracy_strict"] == 1.0


async def test_rescoring_saved_predictions_applies_the_stricter_scoring():
    cfg = cfg_for(CH)
    old = await evaluate(
        {}, Scripted(JOIN_ANSWER), [COINCIDENCE], cfg, progress=False
    )  # real DB only
    assert old["records"][0]["outcome"] == "correct"  # the old, lenient verdict
    old["records"].append(
        {**old["records"][0], "id": "x9", "outcome": "rejected", "correct": False}
    )
    schema = load_schema(CH.db_path)
    access = resolve_access({t: None for t in schema.tables}, schema)
    with variant_databases(CH.db_path, VariantSpec()) as copies:
        new = rescore_run(old, {"x1": COINCIDENCE}, cfg, access, "sqlite", copies)
    first, second = new["records"]
    assert first["outcome"] == "coincidental" and first["correct_original"]
    assert second["outcome"] == "rejected"  # not executed originally: left alone
    assert (
        first["pred_sql"] == old["records"][0]["pred_sql"]
        and first["seconds"] == old["records"][0]["seconds"]
    )
    assert new["summary"]["accuracy"] == 0.0 and new["summary"]["accuracy_original"] == 0.5


def test_table_shows_strict_and_original_columns_and_dashes_for_old_runs():
    base = {"n": 2, "correct": 1, "accuracy": 0.5, "ci95": [0.1, 0.9], "accuracy_no_repair": 0.5,
            "by_difficulty": {}, "mean_seconds": 1.0}  # fmt: skip
    new = {"model": "m", "prompt": "v1", "max_repairs": 0, "summary": {**base,
           "accuracy_strict": 0.0, "accuracy_original": 1.0}}  # fmt: skip
    old = {"model": "m", "prompt": "v2", "max_repairs": 0, "summary": base}
    lines = fmt_table([new, old]).splitlines()
    assert "Strict columns" in lines[0] and "Original DB only" in lines[0]
    assert "| 0% | 100% |" in lines[2] and "| - | - |" in lines[3]
    assert lines[0].count("|") == lines[1].count("|") == lines[2].count("|")


# ------------------------------------------------------------------------------- the gold sets
@pytest.mark.parametrize("name", ["chinook", "demo"])
def test_no_gold_query_depends_on_how_ties_are_broken(name, demo_db):
    """A gold query that cuts through tied values would make a correct answer look wrong."""
    ds = DATASETS[name]
    target = demo_db if name == "demo" else ds.db_path
    schema = load_schema(target)
    full = resolve_access({t: None for t in schema.tables}, schema)
    for q in load_questions(ds.questions_path):
        width = len(execute_readonly(q["gold_sql"], full, target, max_rows=100000)["columns"])
        assert tie_effect(q["gold_sql"], width, "sqlite", full, target, None) == "none", q["id"]
