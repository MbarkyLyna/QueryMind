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
from querymind.datasets import DATASETS, from_dir
from querymind.db import ExecutionError, execute_readonly
from querymind.dialects import to_dialect
from querymind.engines import is_postgres
from querymind.evaluation.metrics import is_ordered, results_match, summarize
from querymind.llm import CannotAnswer, LLMUnavailable, OllamaBackend
from querymind.pipeline import PipelineConfig, PipelineError, run_pipeline
from querymind.prompts import VERSIONS
from querymind.schema import load_schema, resolve_access

QUESTIONS = Path(__file__).with_name("questions.jsonl")
BIG = 100_000


def marks(dataset: str) -> tuple[str, str]:
    return f"<!-- RESULTS:{dataset}:START -->", f"<!-- RESULTS:{dataset}:END -->"


def load_questions(path: Path | str = QUESTIONS) -> list[dict]:
    return [
        json.loads(line)
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


class OracleBackend:
    """Returns the gold SQL. Only used to prove the harness scores a perfect model at 100%."""

    def __init__(self) -> None:
        self.current = ""

    async def chat(self, messages, temperature=0.0):
        return self.current


EVAL_ROLE = "admin"  # PostgreSQL: the role that holds the whole dataset


def localize(q: dict, dialect: str) -> dict:
    """Gold queries are written in SQLite; translate them (and follow-up history) per engine."""
    if dialect == "sqlite":
        return q
    out = dict(q)
    out["gold_sql"] = q.get("gold_sql_" + dialect) or to_dialect(q["gold_sql"], dialect)
    out["history"] = [{**h, "sql": to_dialect(h["sql"], dialect)} for h in q.get("history", [])]
    return out


async def score_question(
    q: dict, backend, cfg: PipelineConfig, access, gold_rows, dialect: str = "sqlite"
) -> dict:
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
        res = await run_pipeline(q["question"], access, backend, cfg, history, EVAL_ROLE)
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
        ok = results_match(gold_rows, res.rows, is_ordered(q["gold_sql"], dialect))
        outcome = "correct" if ok else ("empty_wrong" if res.empty else "wrong_result")
        rec.update(
            correct=ok,
            outcome=outcome,
            pred_sql=res.sql,
            attempts=len(res.attempts),
            flagged=res.flagged,
            confidence=res.confidence,
            warnings=res.warnings,
        )
    rec["seconds"] = round(time.perf_counter() - start, 3)
    return rec


async def evaluate(label: dict, backend, questions, cfg, set_current=None, progress=True) -> dict:
    schema = load_schema(cfg.db_path)
    access = resolve_access({t: None for t in schema.tables}, schema)
    records = []
    for i, q in enumerate(questions, 1):
        q = localize(q, schema.dialect)
        try:
            gold = execute_readonly(
                q["gold_sql"], access, cfg.db_path, max_rows=BIG, timeout=30, role=EVAL_ROLE
            )
        except ExecutionError as exc:
            raise SystemExit(f"Gold SQL of {q['id']} is broken: {exc}") from exc
        if set_current:
            set_current(q["gold_sql"])
        rec = await score_question(q, backend, cfg, access, gold["rows"], schema.dialect)
        records.append(rec)
        if progress:
            print(
                f"  [{i:>2}/{len(questions)}] {q['id']} {rec['outcome']:<15} {rec['seconds']:>6.1f}s",
                flush=True,
            )
    return {**label, "summary": summarize(records), "records": records}


def pct(x: float | None) -> str:
    return "-" if x is None else f"{100 * x:.0f}%"


def collect_runs(out: Path, dataset: str = "demo") -> list[dict]:
    """Latest result file per (model, prompt, repairs, samples) of one dataset; no oracle."""
    latest: dict[tuple, dict] = {}
    for f in sorted(out.glob("*.json")):  # file names start with a timestamp
        run = json.loads(f.read_text(encoding="utf-8"))
        if run.get("model") == "oracle" or run.get("dataset", "demo") != dataset:
            continue
        latest[(run["model"], run["prompt"], run["max_repairs"], run.get("samples", 1))] = run
    return sorted(
        latest.values(),
        key=lambda r: (
            r["model"],
            r["prompt"],
            r.get("samples", 1),
            r["max_repairs"],
        ),
    )


def fmt_table(runs: list[dict]) -> str:
    head = (
        "| Model | Prompt | Repairs | Samples | Exec. accuracy (95% CI) | No-repair | Easy | Medium | Hard "
        "| Flagged | Acc. unflagged | s/question |\n"
        "|---|---|---|---|---|---|---|---|---|---|---|---|\n"
    )
    rows = []
    for r in runs:
        s = r["summary"]
        d = s["by_difficulty"]

        def by(k, d=d):
            return pct(d[k]["accuracy"]) if k in d else "-"

        lo, hi = s["ci95"]
        rows.append(
            f"| {r['model']} | {r['prompt']} | {r['max_repairs']} | {r.get('samples', 1)} | "
            f"**{pct(s['accuracy'])}** ({s['correct']}/{s['n']}; {pct(lo)}-{pct(hi)}) | "
            f"{pct(s['accuracy_no_repair'])} | {by('easy')} | {by('medium')} | {by('hard')} | "
            f"{s.get('flagged', 0)} | {pct(s.get('accuracy_unflagged', s['accuracy']))} | {s['mean_seconds']:.1f} |"
        )
    return head + "\n".join(rows)


def update_readme(path: Path, table: str, meta: str, dataset: str = "demo") -> bool:
    text = path.read_text(encoding="utf-8")
    start, end = marks(dataset)
    if start not in text:
        return False
    block = f"{start}\n{meta}\n\n{table}\n{end}"
    new = re.sub(re.escape(start) + r".*?" + re.escape(end), lambda _: block, text, flags=re.S)
    path.write_text(new, encoding="utf-8")
    return True


async def main_async(args) -> None:
    ds = from_dir(args.dataset_dir) if args.dataset_dir else DATASETS[args.dataset]
    db_path = args.db or ds.db_path
    label_name = ds.name + ("-pg" if is_postgres(db_path) else "")
    questions = load_questions(ds.questions_path)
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
                    db_path=db_path,
                    notes_path=ds.notes_path or None,
                    prompt_version=prompt,
                    max_repairs=repairs,
                    retry_on_empty=args.empty_retry,
                    max_rows=BIG,
                    samples=args.samples,
                )
                print(
                    f"== {label_name}: model={model} prompt={prompt} repairs={repairs} samples={args.samples}"
                )
                if args.backend == "oracle":
                    backend = OracleBackend()
                    set_current = lambda sql, b=backend: setattr(b, "current", sql)  # noqa: E731
                else:
                    backend, set_current = OllamaBackend(model=model, timeout=args.timeout), None
                label = {
                    "dataset": label_name,
                    "model": model,
                    "prompt": prompt,
                    "max_repairs": repairs,
                    "empty_retry": args.empty_retry,
                    "samples": args.samples,
                    "timestamp": stamp,
                }
                run = await evaluate(label, backend, questions, cfg, set_current)
                runs.append(run)
                safe = re.sub(r"[^A-Za-z0-9.]+", "-", model)
                (
                    out / f"{stamp}_{label_name}_{safe}_{prompt}_r{repairs}_s{args.samples}.json"
                ).write_text(json.dumps(run, indent=2, ensure_ascii=False), encoding="utf-8")
    print("\n" + fmt_table(runs))
    if args.update_readme:
        merged = collect_runs(out, label_name)
        meta = (
            f"_Dataset: {label_name}. Updated {stamp[:8]}; {len(questions)} questions in the latest run; "
            "execution accuracy (result sets compared, not SQL text). Latest result file per "
            "configuration. Raw per-question output: `eval_results/`._"
        )
        if update_readme(Path(args.update_readme), fmt_table(merged), meta, label_name):
            print(f"\nREADME updated: {args.update_readme} ({len(merged)} configurations)")
        else:
            print(f"\nNo {marks(label_name)[0]} marker in {args.update_readme}; table not written.")


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m querymind.evaluation", description=__doc__)
    p.add_argument("--backend", choices=["ollama", "oracle"], default="ollama")
    p.add_argument("--models", nargs="+", default=[settings.ollama_model])
    p.add_argument("--prompts", nargs="+", default=list(VERSIONS), choices=VERSIONS)
    p.add_argument("--repairs", nargs="+", type=int, default=[0, 2])
    p.add_argument(
        "--samples", type=int, default=1, help="self-consistency samples per question (1 = off)"
    )
    p.add_argument(
        "--empty-retry", action="store_true", help="enable the retry-on-empty-result step"
    )
    p.add_argument("--difficulty", choices=["easy", "medium", "hard"])
    p.add_argument("--limit", type=int)
    p.add_argument("--dataset", choices=sorted(DATASETS), default="demo")
    p.add_argument(
        "--dataset-dir", help="run a dataset directory (see querymind.datasets.from_dir)"
    )
    p.add_argument(
        "--import-benchmark", metavar="JSON", help="convert a Spider/BIRD file, then exit"
    )
    p.add_argument("--benchmark-db", help="its SQLite database (with --import-benchmark)")
    p.add_argument("--into", help="output directory (with --import-benchmark)")
    p.add_argument("--db", default=None, help="override the dataset database file")
    p.add_argument("--timeout", type=float, default=120)
    p.add_argument("--out", default="eval_results")
    p.add_argument("--update-readme", metavar="README.md")
    args = p.parse_args()
    if args.import_benchmark:
        if not (args.benchmark_db and args.into):
            raise SystemExit("--import-benchmark needs --benchmark-db and --into")
        from querymind.evaluation.external import import_benchmark

        n = import_benchmark(args.import_benchmark, args.benchmark_db, args.into, limit=args.limit)
        raise SystemExit(f"Imported {n} questions into {args.into}")
    asyncio.run(main_async(args))
