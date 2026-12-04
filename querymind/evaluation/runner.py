"""Run the full pipeline (prompt -> LLM -> repair -> validator -> sandboxed execution)
over the gold set and score by execution accuracy."""

import argparse
import asyncio
import json
import re
import time
from datetime import datetime
from pathlib import Path

from querymind.config import settings
from querymind.db import ExecutionError, execute_readonly
from querymind.evaluation.metrics import is_ordered, results_match, summarize
from querymind.llm import CannotAnswer, LLMUnavailable, OllamaBackend
from querymind.pipeline import PipelineConfig, PipelineError, run_pipeline
from querymind.prompts import VERSIONS
from querymind.schema import load_schema, resolve_access

QUESTIONS = Path(__file__).with_name("questions.jsonl")
BIG = 100_000
MARK_START, MARK_END = "<!-- RESULTS:START -->", "<!-- RESULTS:END -->"


def load_questions(path: Path = QUESTIONS) -> list[dict]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


class OracleBackend:
    """Returns the gold SQL. Only used to prove the harness scores a perfect model at 100%."""

    def __init__(self) -> None:
        self.current = ""

    async def chat(self, messages):
        return self.current


async def score_question(q: dict, backend, cfg: PipelineConfig, access, gold_rows) -> dict:
    history = [(h["question"], h["sql"]) for h in q.get("history", [])]
    rec = {
        "id": q["id"],
        "difficulty": q["difficulty"],
        "tags": q["tags"],
        "question": q["question"],
        "gold_sql": q["gold_sql"],
        "pred_sql": None,
        "correct": False,
        "outcome": "",
        "attempts": 0,
        "error": None,
        "seconds": 0.0,
    }
    start = time.perf_counter()
    try:
        res = await run_pipeline(q["question"], access, backend, cfg, history)
    except CannotAnswer:
        rec.update(outcome="cannot_answer", attempts=1)
    except PipelineError as exc:
        rec.update(
            outcome="rejected" if exc.kind == "rejected" else "execution_error",
            pred_sql=exc.sql,
            attempts=len(exc.attempts),
            error=str(exc),
        )
    except LLMUnavailable as exc:
        rec.update(outcome="llm_error", error=str(exc))
    else:
        ok = results_match(gold_rows, res.rows, is_ordered(q["gold_sql"]))
        outcome = "correct" if ok else ("empty_wrong" if res.empty else "wrong_result")
        rec.update(correct=ok, outcome=outcome, pred_sql=res.sql, attempts=len(res.attempts))
    rec["seconds"] = round(time.perf_counter() - start, 3)
    return rec


async def evaluate(label: dict, backend, questions, cfg, set_current=None, progress=True) -> dict:
    schema = load_schema(cfg.db_path)
    access = resolve_access({t: None for t in schema.tables}, schema)
    records = []
    for i, q in enumerate(questions, 1):
        try:
            gold = execute_readonly(q["gold_sql"], access, cfg.db_path, max_rows=BIG, timeout=30)
        except ExecutionError as exc:
            raise SystemExit(f"Gold SQL of {q['id']} is broken: {exc}") from exc
        if set_current:
            set_current(q["gold_sql"])
        rec = await score_question(q, backend, cfg, access, gold["rows"])
        records.append(rec)
        if progress:
            print(
                f"  [{i:>2}/{len(questions)}] {q['id']} {rec['outcome']:<15} {rec['seconds']:>6.1f}s",
                flush=True,
            )
    return {**label, "summary": summarize(records), "records": records}


def pct(x: float) -> str:
    return f"{100 * x:.0f}%"


def fmt_table(runs: list[dict]) -> str:
    head = (
        "| Model | Prompt | Repairs | Exec. accuracy (95% CI) | No-repair | Easy | Medium | Hard | s/question |\n"
        "|---|---|---|---|---|---|---|---|---|\n"
    )
    rows = []
    for r in runs:
        s = r["summary"]
        d = s["by_difficulty"]

        def by(k, d=d):
            return pct(d[k]["accuracy"]) if k in d else "-"

        lo, hi = s["ci95"]
        rows.append(
            f"| {r['model']} | {r['prompt']} | {r['max_repairs']} | "
            f"**{pct(s['accuracy'])}** ({s['correct']}/{s['n']}; {pct(lo)}-{pct(hi)}) | "
            f"{pct(s['accuracy_no_repair'])} | {by('easy')} | {by('medium')} | {by('hard')} | "
            f"{s['mean_seconds']:.1f} |"
        )
    return head + "\n".join(rows)


def update_readme(path: Path, table: str, meta: str) -> None:
    text = path.read_text(encoding="utf-8")
    block = f"{MARK_START}\n{meta}\n\n{table}\n{MARK_END}"
    new = re.sub(
        re.escape(MARK_START) + r".*?" + re.escape(MARK_END), lambda _: block, text, flags=re.S
    )
    path.write_text(new, encoding="utf-8")


async def main_async(args) -> None:
    questions = load_questions()
    if args.difficulty:
        questions = [q for q in questions if q["difficulty"] == args.difficulty]
    if args.limit:
        questions = questions[: args.limit]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

    runs = []
    models = ["oracle"] if args.backend == "oracle" else args.models
    for model in models:
        for prompt in args.prompts:
            for repairs in args.repairs:
                cfg = PipelineConfig(
                    db_path=args.db,
                    notes_path=settings.schema_notes,
                    prompt_version=prompt,
                    max_repairs=repairs,
                    retry_on_empty=args.empty_retry,
                    max_rows=BIG,
                )
                print(f"== model={model} prompt={prompt} repairs={repairs}")
                if args.backend == "oracle":
                    backend = OracleBackend()
                    set_current = lambda sql, b=backend: setattr(b, "current", sql)  # noqa: E731
                else:
                    backend, set_current = OllamaBackend(model=model, timeout=args.timeout), None
                label = {
                    "model": model,
                    "prompt": prompt,
                    "max_repairs": repairs,
                    "empty_retry": args.empty_retry,
                    "timestamp": stamp,
                }
                run = await evaluate(label, backend, questions, cfg, set_current)
                runs.append(run)
                safe = re.sub(r"[^A-Za-z0-9.]+", "-", model)
                (out / f"{stamp}_{safe}_{prompt}_r{repairs}.json").write_text(
                    json.dumps(run, indent=2, ensure_ascii=False), encoding="utf-8"
                )
    table = fmt_table(runs)
    print("\n" + table)
    if args.update_readme:
        meta = (
            f"_Measured {stamp[:8]} on {len(questions)} questions, execution accuracy "
            f"(result sets compared, not SQL text). Raw per-question output: `eval_results/`._"
        )
        update_readme(Path(args.update_readme), table, meta)
        print(f"\nREADME updated: {args.update_readme}")


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m querymind.evaluation", description=__doc__)
    p.add_argument("--backend", choices=["ollama", "oracle"], default="ollama")
    p.add_argument("--models", nargs="+", default=[settings.ollama_model])
    p.add_argument("--prompts", nargs="+", default=list(VERSIONS), choices=VERSIONS)
    p.add_argument("--repairs", nargs="+", type=int, default=[0, 2])
    p.add_argument(
        "--empty-retry", action="store_true", help="enable the retry-on-empty-result step"
    )
    p.add_argument("--difficulty", choices=["easy", "medium", "hard"])
    p.add_argument("--limit", type=int)
    p.add_argument("--db", default=settings.db_path)
    p.add_argument("--timeout", type=float, default=120)
    p.add_argument("--out", default="eval_results")
    p.add_argument("--update-readme", metavar="README.md")
    asyncio.run(main_async(p.parse_args()))
