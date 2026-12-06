"""Schema retrieval on a large schema (no model involved)."""

import tempfile
from pathlib import Path

from querymind.config import settings
from querymind.datasets import DATASETS
from querymind.evaluation.retrieval_bench import build_large_database, measure
from querymind.retrieval import rank_tables
from querymind.schema import load_schema, resolve_access


def test_a_table_named_in_full_outranks_tables_that_share_a_word():
    ds = DATASETS["chinook"]
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "large.db"
        build_large_database(db, distractors=150)
        schema = load_schema(str(db))
        access = resolve_access({t: None for t in schema.tables}, schema)
        for question, expected in [
            ("How many invoices were issued per year?", "invoice"),
            ("List the first and last names of the customers from Germany.", "customer"),
            ("Which employee was hired first?", "employee"),
            ("How many albums does the artist Queen have?", "album"),
        ]:
            top = [t for t, _ in rank_tables(question, [], schema, access, ds.notes_path)[:3]]
            assert expected in top, (question, top)


def test_recall_on_a_311_table_schema():
    r = measure(distractors=300, seed=7, top=settings.retrieval_top_tables)
    assert r["tables"] == 311
    assert r["whole_schema_chars"] > r["budget"]  # retrieval really is in play
    assert r["all_needed_tables_shown"] >= 0.88
    assert r["after_retry"] >= 0.92
    assert r["table_recall"] >= 0.94
    assert r["mean_prompt_chars"] < r["budget"]
