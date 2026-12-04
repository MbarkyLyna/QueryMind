# QueryMind

Ask your database questions in plain language. A **local, open-source LLM** (Ollama) writes the SQL, a **layered security model** decides what may run, and an **evaluation harness** measures whether the SQL is actually correct.

- **Measured**: 51 gold questions, execution accuracy (result sets compared, not SQL text), per model / prompt version / repair setting / difficulty, with 95% confidence intervals.
- **Safe by construction**: SQL validator + column-level access + read-only sandboxed SQLite connection. The LLM is never trusted.
- **Private**: nothing leaves your machine.

## Results

<!-- RESULTS:START -->
_Measured 20261204 on 51 questions, execution accuracy (result sets compared, not SQL text). Raw per-question output: `eval_results/`._

| Model | Prompt | Repairs | Exec. accuracy (95% CI) | No-repair | Easy | Medium | Hard | s/question |
|---|---|---|---|---|---|---|---|---|
| qwen2.5-coder:1.5b | v1 | 0 | **63%** (32/51; 49%-75%) | 63% | 92% | 73% | 29% | 0.8 |
| qwen2.5-coder:1.5b | v1 | 2 | **76%** (39/51; 63%-86%) | 63% | 92% | 91% | 47% | 0.8 |
| qwen2.5-coder:1.5b | v2 | 0 | **75%** (38/51; 61%-84%) | 75% | 100% | 77% | 53% | 0.6 |
| qwen2.5-coder:1.5b | v2 | 2 | **76%** (39/51; 63%-86%) | 75% | 100% | 82% | 53% | 1.0 |
| qwen2.5-coder:7b | v1 | 0 | **92%** (47/51; 81%-97%) | 92% | 100% | 100% | 76% | 8.1 |
| qwen2.5-coder:7b | v1 | 2 | **92%** (47/51; 81%-97%) | 92% | 100% | 100% | 76% | 7.6 |
| qwen2.5-coder:7b | v2 | 0 | **90%** (46/51; 79%-96%) | 90% | 100% | 100% | 71% | 8.3 |
| qwen2.5-coder:7b | v2 | 2 | **92%** (47/51; 81%-97%) | 90% | 100% | 100% | 76% | 8.4 |
<!-- RESULTS:END -->

### Findings

Temperature 0, one local machine, identical questions across configurations (paired comparisons).

- **Model size dominates.** qwen2.5-coder:7b (92%) answered 8 questions that the best 1.5B configuration (76%) missed, and none the other way (exact sign test p = 0.008), at roughly 10x the latency.
- **Self-repair recovers errors, not wrong answers.** On the 1.5B model with prompt v1 it raised accuracy from 63% to 76% (7 questions recovered, none lost, p = 0.016). On the 7B model it changed nothing on v1 and recovered one question on v2: the model's remaining failures are valid, executing queries that return wrong results, which the loop never sees.
- **Prompt v2 vs v1.** On the 1.5B model v2 raised accuracy from 63% to 75% without repair (8 questions gained, 2 lost, p = 0.11, not significant); with repair both reach 76%, so richer prompt context and repair address the same failure class on small models. On the 7B model v2 gave no gain (90% vs 92% without repair, both 92% with it).
- **Ceiling.** Four questions (q36, q37, q45, q46) fail for the 7B model under every prompt and repair setting, and every one returns a wrong result without raising an error.
- **Contamination guard.** An earlier v2 prompt contained few-shot examples that resembled gold questions and scored 94% on the 7B model. It was discarded. `tests/test_prompts.py` now fails if any example resembles a gold question.

### Failure analysis

| Question | Failure | Pattern |
|---|---|---|
| q36 average order lines per order | averaged `quantity` instead of counting lines | misread aggregate |
| q37 average order value | averaged per order line instead of per order | average of per-group totals |
| q45 orders containing more than one distinct product | `GROUP BY order_id ... HAVING` without an outer count returns one row per order instead of one number | wrong granularity (caught by the result-shape guard) |
| q46 employees above their department's average | `employees.department` inside a subquery over `employees` binds to the inner table, so the comparison is vacuous | shadowed correlated reference |

### Validity

51 questions on one demo schema, written by the author. Confidence intervals are about 12 points wide, so only the differences marked above are supported; the rest is within noise. The results describe this pipeline on this database, not accuracy on other schemas.

Harness self-check (no LLM involved): an oracle that returns the gold SQL scores 100% through the full validator and sandbox, which shows the scoring is sound and that the validator never changes a query's result. This runs in CI.

## Quick start

Requires [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com).

```bash
ollama pull qwen2.5-coder:7b          # weak laptop: qwen2.5-coder:1.5b or 3b
uv sync
cp .env.example .env                  # Windows: copy .env.example .env
uv run python scripts/create_demo_db.py
uv run uvicorn querymind.main:app --reload
```

Open http://127.0.0.1:8000 and enter an API key. No virtualenv activation is needed (`uv run` manages `.venv`), so PowerShell's `Activate.ps1` execution policy never comes up.

Demo keys (public, for the demo only; replace before any real use):

| Key | Role | Can read |
|---|---|---|
| `demo-admin-key` | admin | everything |
| `demo-sales-key` | sales | customers, products, orders, order_items |
| `demo-support-key` | support | customers (**without email**), orders |

## Evaluation

```bash
# compare models x prompt versions x repair rounds; raw results go to eval_results/
uv run python -m querymind.evaluation \
    --models qwen2.5-coder:1.5b qwen2.5-coder:7b \
    --prompts v1 v2 --repairs 0 2 \
    --update-readme README.md

# inspect gold vs predicted SQL for chosen questions
uv run python scripts/show_failures.py q36 q37 q46
```

- **Gold set**: `querymind/evaluation/questions.jsonl`. 12 easy, 22 medium, 17 hard; tags for joins, aggregates, date logic, subqueries, set operations, empty results and 5 multi-turn follow-ups.
- **Metric**: execution accuracy. Row order is ignored unless the gold query has `ORDER BY`; column order is ignored; floats are compared to 4 decimals.
- **Outcome per question**: `correct`, `wrong_result`, `empty_wrong` (returned nothing, should have), `rejected`, `execution_error`, `cannot_answer`, `llm_error`.
- **Also reported**: accuracy with zero repairs, answers flagged for review, accuracy of unflagged answers, questions rescued by the repair loop, mean attempts, seconds per question, 95% Wilson interval.
- `--samples N` enables self-consistency. `--backend oracle` runs the harness without an LLM. `--empty-retry` enables the retry-on-empty step. `--difficulty` and `--limit` give quick runs. `--timeout` sets the per-call model timeout.

Prompt versions (`querymind/prompts.py`): `v1` bare DDL baseline; `v2` adds column descriptions, sample values, business rules (revenue = quantity x price), SQLite hints, few-shot examples and follow-up handling. Few-shot examples are shown to a role only if they validate against that role's visible schema, so they cannot leak a hidden column.

## How a question is answered

```
question + session history
  -> prompt (only the tables/columns the role may see)
  -> LLM (async, timeout)
  -> validator            rejected  -> error fed back to the LLM, retry (MAX_REPAIRS)
  -> sandboxed execution  failed    -> error fed back to the LLM, retry
  -> rows | empty result (optional one retry) | typed error
```

The API and the evaluation harness call the same `run_pipeline`, so the measured system is the served system.

## Guarding against silent errors

A valid query that returns a wrong answer cannot be proven wrong without ground truth, so no check is complete. QueryMind layers three checks that each catch a different subset, and the evaluation measures them instead of assuming they work.

1. **Result-shape guard** (deterministic, always on). A plain single-number question ("How many ...?") must return one value. If the query returns a table, the error is fed back to the model for repair; if repair fails, the answer is returned with a `warnings` entry. It is conservative: it never fires on any of the 51 gold answers (tested). It catches q45, where the 7B model returned one row per order instead of a count.
2. **Self-consistency** (opt-in, `CONSISTENCY_SAMPLES=N`). N answers are sampled, executed and grouped by result set; the majority result is returned together with a `confidence` (share of agreeing samples). Confidence below `MIN_AGREEMENT` sets `low_confidence` and the UI asks the user to verify. Cost: N model calls per question.
3. **Human verification**. Every response includes the SQL that ran; flagged answers are marked in the UI and the audit log.

`python -m querymind.evaluation --samples 5` reports, per configuration, how many answers were flagged and the accuracy of the unflagged ones. A guard is only useful if unflagged answers are more accurate than flagged ones, so that number is the one to read.

## Security model

1. **Prompt**: the model only sees tables and columns the role may read.
2. **Validator** (sqlglot): exactly one `SELECT`/`UNION`; no write or DDL node anywhere; allowed tables only; no table-valued functions; no schema-qualified names; no CTE that shadows a real table; blocked functions (`load_extension`, `zeroblob`, `randomblob`, ...). Queries are qualified against the role's visible schema: `SELECT *` expands to allowed columns only, and any restricted or unknown column is rejected.
3. **Database**: file opened `mode=ro`, `query_only`, a SQLite **authorizer** allowing reads only on whitelisted table and column pairs and denying dangerous functions, a timeout (which also stops runaway recursive CTEs), a row cap, a per-value size cap (`SQLITE_LIMIT_LENGTH`) and a total result-size cap.
4. **Access**: API keys stored as SHA-256 hashes, config loaded once; per-user rate limit on `/ask` and throttling of failed key attempts per IP (HTTP 429 with `Retry-After`).
5. **Audit**: every request logged to `logs/audit.jsonl` (user, role, question, SQL, status, attempts).

The database layer is tested without the validator, so either layer alone refuses the attacks in the test suite.

### Access config (`config/access.yaml`)

```yaml
roles:
  support:
    tables:
      customers: [id, name, country, created_at]   # allow-list; email is invisible
      orders: "*"
users:
  carol:
    api_key_sha256: "<output of: uv run python scripts/hash_key.py>"
    role: support
```

Business hints for the model live in `config/schema_notes.yaml`.

## API

| Endpoint | Purpose |
|---|---|
| `POST /ask` `{question, session_id?}` | Header `X-API-Key`. Returns `sql, columns, rows, truncated, empty, attempts, warnings, confidence, low_confidence, message` |
| `GET /me` | User, role, visible tables and columns |
| `DELETE /session/{id}` | Forget a conversation |

`session_id` (8-64 chars `[A-Za-z0-9_-]`) enables follow-ups ("now only France"); the last 3 turns are kept in memory per user.

| Status | Meaning |
|---|---|
| 200 | OK. `empty: true` means the query ran and matched no rows (not an error) |
| 400 | Query failed to execute after all repair attempts |
| 401 | Missing or invalid key |
| 403 | Query rejected by the validator after all repair attempts |
| 422 | Question cannot be answered with the role's tables, or invalid input |
| 429 | Rate limit exceeded, or too many failed key attempts |
| 502 | **Only** Ollama problems: unreachable, timed out, model not pulled |
| 500 | A genuine bug (logged with traceback; never reported as a model outage) |

## Project layout

```
querymind/        app: main, pipeline, llm, prompts, validator, guards, db, schema, auth, ratelimit, sessions, audit
querymind/evaluation/   gold questions, metrics, runner (python -m querymind.evaluation)
config/           access.yaml (roles, users), schema_notes.yaml (model hints)
scripts/          create_demo_db.py, hash_key.py, show_failures.py
tests/            134 tests, LLM mocked
eval_results/     raw per-question evaluation output
```

## Deployment

The app speaks plain HTTP and should not face the internet directly. Bind it to localhost and put a TLS-terminating reverse proxy in front, for example Caddy (automatic certificates):

```
querymind.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

```bash
uv run uvicorn querymind.main:app --host 127.0.0.1 --port 8000
```

Before exposing it: replace the demo keys (`uv run python scripts/hash_key.py`), point `DB_PATH` at a database file the process can only read, and keep `.env` and `logs/` out of version control.

## Development

```bash
uv run pytest -q
uv run ruff check . && uv run ruff format --check .
```

Tests (LLM mocked) cover the validator, the database layer independently, auth, session isolation, the full `/ask` flow (every status code, repair loop, empty results, follow-ups, column rules, DoS attempts), prompt contamination and the evaluation scoring.

## Troubleshooting

- **502 "language model is unavailable"**: Ollama is not running (check the tray icon or run `ollama serve`) or the model is not pulled (`ollama pull <model>`). Other failures return their own status, so a 502 means exactly this.
- **Slow first query**: the model loads into memory on first use; the 7B model needs about 5-6 GB RAM/VRAM. On a weak laptop set `OLLAMA_MODEL=qwen2.5-coder:1.5b` in `.env`.
- **Timeouts on slow hardware**: raise `LLM_TIMEOUT_SECONDS` (API) or pass `--timeout` (evaluation).

## Known limitations

- SQLite only. A PostgreSQL port would use a read-only role plus the same validator and column rules.
- Session history is in memory (single process, lost on restart).
- No check can prove an answer correct. The shape guard and self-consistency catch a subset of wrong-but-valid queries; the rest are only visible through the SQL shown with each answer.
- Rate limits are in-memory (single process). No key rotation. The demo keys are public.
- The gold set targets the demo schema only.

## License

MIT. Free to use, modify and distribute, **with credit to Lyna Mbarky** (keep the copyright notice in `LICENSE`).
