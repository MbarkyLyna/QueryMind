"""Measure schema retrieval on a large schema, without a model.

Retrieval decides which tables the prompt shows once the schema no longer fits the budget. If a
table the answer needs is not shown, the model cannot use it, so recall is the number that
matters: for how many questions does the shown part contain every table the gold query uses?

The large schema is the real Chinook database plus generated distractor tables. Some are plain
(`hr_leave_requests`), some deliberately share words with the real tables (`invoice_archive`,
`customer_feedback`, `track_listening_history`), which is what makes lexical ranking hard. The
distractors are synthetic, so the figure shows how retrieval behaves on a schema of this size and
this kind of confusion, not on any particular company schema; measure that one with
`--dataset-dir` once its gold questions exist.

    uv run python -m querymind.evaluation.retrieval_bench
"""

import argparse
import random
import shutil
import sqlite3
import tempfile
from pathlib import Path

import sqlglot
from sqlglot import exp

from querymind.config import settings
from querymind.datasets import DATASETS
from querymind.evaluation.runner import load_questions
from querymind.retrieval import select_access
from querymind.schema import load_schema, render_schema, resolve_access

AREAS = ["hr", "logistics", "finance", "crm", "inventory", "support", "marketing", "web", "legal"]
THINGS = [
    "orders", "shipments", "returns", "tickets", "campaigns", "leads", "contracts", "budgets",
    "vendors", "warehouses", "schedules", "payments", "refunds", "reviews", "sessions", "events",
    "audits", "assets", "projects", "tasks", "invoices_due", "quotes", "stores", "regions",
    "devices", "licenses", "surveys", "coupons", "documents", "approvals",
]  # fmt: skip
SHARED_COLUMNS = ["name", "total", "country", "title", "price", "quantity", "created_at", "status"]
CONFUSERS = [  # tables that borrow the vocabulary of the real ones
    "invoice_archive", "invoice_disputes", "invoice_reminders", "customer_feedback",
    "customer_segments", "customer_notes", "customer_addresses", "track_listening_history",
    "track_licenses", "track_ratings", "album_reviews", "album_releases", "album_artwork",
    "artist_contracts", "artist_tours", "artist_social_links", "playlist_followers",
    "playlist_shares", "playlist_history", "genre_trends", "genre_mappings", "employee_leave",
    "employee_reviews", "employee_training", "mediatype_codecs", "invoiceline_adjustments",
    "support_agent_schedule", "billing_country_taxes", "country_regions", "sales_targets",
    "sales_reports", "revenue_forecasts", "revenue_by_month", "customer_orders_legacy",
    "track_downloads", "track_skips", "album_sales_weekly", "artist_royalties",
    "playlist_tracks_cache", "genre_charts", "employee_expenses", "customer_loyalty_points",
    "invoice_payments", "invoice_taxes", "customer_support_tickets", "track_lyrics",
    "album_tracklists_draft", "artist_aliases", "playlist_curators", "employee_managers_history",
    "billing_addresses_history", "unit_prices_history", "country_currency", "customer_devices",
    "track_playcounts", "album_pressings", "artist_agents", "genre_preferences",
    "customer_subscriptions", "invoice_exports",
]  # fmt: skip


def build_large_database(dest: Path, distractors: int = 300, seed: int = 7) -> int:
    """Copy Chinook to `dest` and add distractor tables; returns the table count."""
    shutil.copy(DATASETS["chinook"].db_path, dest)
    rng = random.Random(seed)
    con = sqlite3.connect(dest)
    names = list(CONFUSERS)
    while len(names) < distractors:
        name = f"{rng.choice(AREAS)}_{rng.choice(THINGS)}"
        if name not in names:
            names.append(name)
    names = names[:distractors]
    for i, name in enumerate(names):
        cols = ["id INTEGER PRIMARY KEY"]
        cols += [f"{c} TEXT" for c in rng.sample(SHARED_COLUMNS, rng.randint(2, 5))]
        cols += [f"{t}_ref INTEGER" for t in rng.sample(THINGS, rng.randint(0, 2))]
        fk = ""
        if i > 0 and rng.random() < 0.5:
            parent = names[rng.randrange(i)]
            cols.append("parent_id INTEGER")
            fk = f', FOREIGN KEY (parent_id) REFERENCES "{parent}"(id)'
        con.execute(f'CREATE TABLE "{name}" ({", ".join(cols)}{fk})')
    con.commit()
    con.close()
    return 11 + len(names)


def needed_tables(sql: str, known: set[str]) -> set[str]:
    tree = sqlglot.parse_one(sql, read="sqlite")
    return {t.name.lower() for t in tree.find_all(exp.Table)} & known


def measure(distractors: int = 300, seed: int = 7, top: int | None = None) -> dict:
    top = top or settings.retrieval_top_tables
    budget = settings.schema_prompt_budget
    ds = DATASETS["chinook"]
    with tempfile.TemporaryDirectory(prefix="querymind_retrieval_") as tmp:
        db = Path(tmp) / "large.db"
        n_tables = build_large_database(db, distractors, seed)
        schema = load_schema(str(db))
        access = resolve_access({t: None for t in schema.tables}, schema)
        whole = len(render_schema(schema, access, ds.notes_path, True, frozenset()))
        known = set(access)
        rows = []
        for q in load_questions(ds.questions_path):
            history = [(h["question"], h["sql"]) for h in q.get("history", [])]
            need = needed_tables(q["gold_sql"], known)
            first = select_access(
                q["question"], history, schema, access, ds.notes_path, budget, top
            )
            wide = select_access(
                q["question"], history, schema, access, ds.notes_path, budget, top, widen=2
            )
            shown = {t for t in first}
            rows.append(
                {
                    "id": q["id"],
                    "need": sorted(need),
                    "missing": sorted(need - shown),
                    "missing_after_retry": sorted(need - set(wide)),
                    "shown": len(shown),
                    "chars": len(render_schema(schema, first, ds.notes_path, True, frozenset())),
                    "followup": bool(history),
                }
            )
    n = len(rows)
    complete = sum(not r["missing"] for r in rows)
    retried = sum(not r["missing_after_retry"] for r in rows)
    return {
        "tables": n_tables,
        "whole_schema_chars": whole,
        "budget": budget,
        "top": top,
        "questions": n,
        "all_needed_tables_shown": complete / n,
        "after_retry": retried / n,
        "table_recall": sum((len(r["need"]) - len(r["missing"])) / len(r["need"]) for r in rows)
        / n,
        "mean_tables_shown": sum(r["shown"] for r in rows) / n,
        "mean_prompt_chars": sum(r["chars"] for r in rows) / n,
        "failures": [r for r in rows if r["missing"]],
    }


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m querymind.evaluation.retrieval_bench")
    p.add_argument("--distractors", type=int, default=300)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--top", type=int)
    a = p.parse_args()
    r = measure(a.distractors, a.seed, a.top)
    print(
        f"{r['tables']} tables ({r['whole_schema_chars']:,} characters rendered; the prompt budget "
        f"is {r['budget']:,}), top {r['top']} tables per question, {r['questions']} questions"
    )
    print(f"  every needed table shown:        {r['all_needed_tables_shown']:.0%}")
    print(f"  ... after the widening retry:    {r['after_retry']:.0%}")
    print(f"  share of needed tables shown:    {r['table_recall']:.0%}")
    print(f"  tables shown per question:       {r['mean_tables_shown']:.1f}")
    print(f"  prompt schema size (characters): {r['mean_prompt_chars']:,.0f}")
    for f in r["failures"]:
        print(f"  miss {f['id']}: needs {f['need']}, missing {f['missing']}")


if __name__ == "__main__":
    main()
