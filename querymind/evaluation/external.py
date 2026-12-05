"""Measure on gold sets you did not write.

The shipped gold sets are author-written and small, so their numbers say little about your schema.
This module removes that dependence:

  * `import_benchmark` converts Spider- or BIRD-style files (question + gold SQL per database)
    into a dataset directory this harness can run, with a difficulty derived from the gold SQL.
  * `candidates_from_audit` turns the audit log of real questions into a review file, so a
    gold set for *your* schema can be grown from what people actually ask (a human supplies or
    confirms the SQL; nothing is labelled automatically).

    python -m querymind.evaluation --import-benchmark dev.json --benchmark-db database/concert_singer/concert_singer.sqlite --into datasets/concert_singer
    python -m querymind.evaluation --dataset-dir datasets/concert_singer --models qwen2.5-coder:7b
"""

import json
import shutil
from pathlib import Path

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError


def difficulty_of(gold_sql: str) -> str:
    """easy / medium / hard from the structure of the gold query (same scale for every dataset)."""
    try:
        tree = sqlglot.parse_one(gold_sql, read="sqlite")
    except SqlglotError:
        return "medium"
    score = len(list(tree.find_all(exp.Join))) + len(list(tree.find_all(exp.Group)))
    score += 2 * len(list(tree.find_all(exp.Subquery))) + len(list(tree.find_all(exp.Union)))
    score += len(list(tree.find_all(exp.Having))) + len(list(tree.find_all(exp.Window)))
    return "easy" if score == 0 else "medium" if score <= 2 else "hard"


def import_benchmark(
    questions_file: str | Path,
    db_file: str | Path,
    into: str | Path,
    db_id: str | None = None,
    limit: int | None = None,
) -> int:
    """Write `into/` (database, questions.jsonl) from a Spider/BIRD JSON file. Returns count."""
    rows = json.loads(Path(questions_file).read_text(encoding="utf-8"))
    db_id = db_id or Path(db_file).stem
    out = Path(into)
    out.mkdir(parents=True, exist_ok=True)
    shutil.copy(db_file, out / "database.db")
    n = 0
    lines = []
    for r in rows:
        if r.get("db_id", db_id) != db_id:
            continue
        gold = r.get("query") or r.get("SQL")
        question = r.get("question")
        if not gold or not question:
            continue
        if r.get("evidence"):  # BIRD ships a hint with every question
            question = f"{question} (Hint: {r['evidence']})"
        n += 1
        lines.append(
            json.dumps(
                {
                    "id": f"x{n:04d}",
                    "difficulty": difficulty_of(gold),
                    "tags": ["external"],
                    "question": question,
                    "gold_sql": gold,
                },
                ensure_ascii=False,
            )
        )
        if limit and n >= limit:
            break
    (out / "questions.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return n


def candidates_from_audit(audit_log: str | Path, out_file: str | Path) -> int:
    """Distinct answered questions from the audit log, for a human to label with correct SQL."""
    seen, out = set(), []
    for line in Path(audit_log).read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        q = rec["question"].strip()
        if rec["status"] != "ok" or q.lower() in seen:
            continue
        seen.add(q.lower())
        out.append(
            json.dumps(
                {"question": q, "model_sql": rec["sql"], "gold_sql": None, "reviewed": False},
                ensure_ascii=False,
            )
        )
    Path(out_file).write_text("\n".join(out) + "\n", encoding="utf-8")
    return len(out)
