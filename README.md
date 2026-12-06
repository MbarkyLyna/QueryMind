# QueryMind

Ask your database questions in plain language. A **local, open-source LLM** (Ollama) writes the SQL, a **layered security model** decides what may run, and an **evaluation harness** measures whether the SQL is actually correct. Runs on **SQLite and PostgreSQL**.

- **Measured**: 95 gold questions on two schemas, execution accuracy (result sets compared, not SQL text), per model / prompt version / repair setting / difficulty, with 95% confidence intervals and paired significance tests.
- **Safe by construction**: SQL validator + column-level access + a read-only sandboxed connection. On PostgreSQL the database itself enforces column privileges. The LLM is never trusted.
- **Honest about silent errors**: a result-shape guard and optional self-consistency flag answers that are probably wrong.
- **Private**: nothing leaves your machine.

## Results

Demo database (60 customers, 300 orders; 51 questions). Chinook (a music store, 11 tables, 100 questions) is reported separately below.

<!-- RESULTS:demo:START -->
_Dataset: demo. Updated 20261206; 51 questions in the latest run; execution accuracy (result sets compared, not SQL text): correct only if the result matches on the real database and on 3 copies with 30% of each table's rows removed (foreign keys kept valid) and 1 with column values shuffled between rows; floats compared to 6 significant digits. 'Strict columns' also requires the columns in gold order; 'Original DB only' is the same answers checked on the real database alone. Latest result file per configuration. Raw per-question output: `eval_results/`._

| Model | Prompt | Repairs | Samples | Exec. accuracy (95% CI) | Strict columns | Original DB only | No-repair | Easy | Medium | Hard | Flagged | Acc. unflagged | s/question |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| qwen2.5-coder:1.5b | v1 | 0 | 1 | **63%** (32/51; 49%-75%) | 63% | 63% | 63% | 92% | 73% | 29% | 1 | 64% | 0.7 |
| qwen2.5-coder:1.5b | v1 | 2 | 1 | **78%** (40/51; 65%-88%) | 78% | 78% | 63% | 92% | 91% | 53% | 0 | 78% | 0.8 |
| qwen2.5-coder:1.5b | v2 | 0 | 1 | **75%** (38/51; 61%-84%) | 75% | 75% | 75% | 100% | 77% | 53% | 1 | 76% | 0.6 |
| qwen2.5-coder:1.5b | v2 | 2 | 1 | **76%** (39/51; 63%-86%) | 76% | 76% | 75% | 100% | 82% | 53% | 0 | 76% | 1.0 |
| qwen2.5-coder:7b | v1 | 0 | 1 | **92%** (47/51; 81%-97%) | 92% | 92% | 92% | 100% | 100% | 76% | 0 | 92% | 6.9 |
| qwen2.5-coder:7b | v1 | 2 | 1 | **92%** (47/51; 81%-97%) | 92% | 92% | 92% | 100% | 100% | 76% | 0 | 92% | 6.6 |
| qwen2.5-coder:7b | v2 | 0 | 1 | **90%** (46/51; 79%-96%) | 90% | 90% | 90% | 100% | 100% | 71% | 1 | 92% | 7.2 |
| qwen2.5-coder:7b | v2 | 2 | 1 | **94%** (48/51; 84%-98%) | 94% | 94% | 90% | 100% | 100% | 82% | 0 | 94% | 7.4 |
<!-- RESULTS:demo:END -->

Chinook on SQLite:

<!-- RESULTS:chinook:START -->
_Dataset: chinook. Updated 20261206; 100 questions in the latest run; execution accuracy (result sets compared, not SQL text): correct only if the result matches on the real database and on 3 copies with 30% of each table's rows removed (foreign keys kept valid) and 1 with column values shuffled between rows; floats compared to 6 significant digits. 'Strict columns' also requires the columns in gold order; 'Original DB only' is the same answers checked on the real database alone. Latest result file per configuration. Raw per-question output: `eval_results/`._

| Model | Prompt | Repairs | Samples | Exec. accuracy (95% CI) | Strict columns | Original DB only | No-repair | Easy | Medium | Hard | Flagged | Acc. unflagged | s/question |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| qwen2.5-coder:1.5b | v1 | 0 | 1 | **67%** (67/100; 57%-75%) | 67% | 69% | 67% | 95% | 72% | 39% | 3 | 69% | 0.8 |
| qwen2.5-coder:1.5b | v1 | 2 | 1 | **70%** (70/100; 60%-78%) | 70% | 72% | 67% | 95% | 79% | 39% | 3 | 72% | 1.4 |
| qwen2.5-coder:1.5b | v2 | 0 | 1 | **68%** (68/100; 58%-76%) | 68% | 71% | 68% | 91% | 77% | 39% | 2 | 69% | 0.9 |
| qwen2.5-coder:1.5b | v2 | 2 | 1 | **68%** (68/100; 58%-76%) | 68% | 71% | 68% | 91% | 77% | 39% | 2 | 69% | 1.7 |
| qwen2.5-coder:7b | v1 | 0 | 1 | **86%** (86/100; 78%-91%) | 86% | 86% | 86% | 100% | 96% | 61% | 1 | 87% | 8.0 |
| qwen2.5-coder:7b | v1 | 2 | 1 | **87%** (87/100; 79%-92%) | 87% | 87% | 86% | 100% | 96% | 65% | 0 | 87% | 9.7 |
| qwen2.5-coder:7b | v2 | 0 | 1 | **84%** (84/100; 76%-90%) | 84% | 85% | 84% | 95% | 91% | 65% | 1 | 85% | 8.7 |
| qwen2.5-coder:7b | v2 | 2 | 1 | **86%** (86/100; 78%-91%) | 86% | 87% | 84% | 95% | 94% | 68% | 0 | 86% | 10.9 |
<!-- RESULTS:chinook:END -->

Chinook on PostgreSQL:

<!-- RESULTS:chinook-pg:START -->
_Dataset: chinook-pg. Updated 20261206; 100 questions in the latest run; execution accuracy (result sets compared, not SQL text): correct only if the result matches on the real database and on 3 copies with 30% of each table's rows removed (foreign keys kept valid) and 1 with column values shuffled between rows; floats compared to 6 significant digits. 'Strict columns' also requires the columns in gold order; 'Original DB only' is the same answers checked on the real database alone. Latest result file per configuration. Raw per-question output: `eval_results/`._

| Model | Prompt | Repairs | Samples | Exec. accuracy (95% CI) | Strict columns | Original DB only | No-repair | Easy | Medium | Hard | Flagged | Acc. unflagged | s/question |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| qwen2.5-coder:1.5b | v1 | 0 | 1 | **69%** (69/100; 59%-77%) | 69% | 71% | 69% | 95% | 70% | 48% | 3 | 71% | 1.0 |
| qwen2.5-coder:1.5b | v1 | 2 | 1 | **74%** (74/100; 65%-82%) | 74% | 76% | 69% | 95% | 77% | 55% | 3 | 76% | 1.5 |
| qwen2.5-coder:1.5b | v2 | 0 | 1 | **67%** (67/100; 57%-75%) | 67% | 70% | 67% | 95% | 74% | 35% | 2 | 68% | 1.2 |
| qwen2.5-coder:1.5b | v2 | 2 | 1 | **68%** (68/100; 58%-76%) | 68% | 71% | 67% | 95% | 74% | 39% | 2 | 69% | 2.1 |
| qwen2.5-coder:7b | v1 | 0 | 1 | **89%** (89/100; 81%-94%) | 89% | 89% | 89% | 100% | 94% | 74% | 2 | 91% | 7.8 |
| qwen2.5-coder:7b | v1 | 2 | 1 | **92%** (92/100; 85%-96%) | 92% | 92% | 89% | 100% | 94% | 84% | 0 | 92% | 8.3 |
| qwen2.5-coder:7b | v2 | 0 | 1 | **87%** (87/100; 79%-92%) | 87% | 88% | 87% | 100% | 87% | 77% | 1 | 88% | 9.3 |
| qwen2.5-coder:7b | v2 | 2 | 1 | **89%** (89/100; 81%-94%) | 89% | 90% | 87% | 100% | 89% | 81% | 0 | 89% | 9.8 |
<!-- RESULTS:chinook-pg:END -->

### Findings (demo database)

Temperature 0, one local machine, identical questions across configurations, so comparisons are paired (exact sign test on the questions where two configurations disagree).

- **Model size dominates.** The best 7B configuration (94%) answered 8 questions that the best 1.5B configuration (78%) missed, and none the other way (p = 0.008), at roughly 10x the latency.
- **Self-repair recovers errors, not wrong answers.** On the 1.5B model with prompt v1 it raised accuracy from 63% to 78% (8 questions recovered, none lost, p = 0.008). On the 7B model it recovered 2 questions on v2 (90% to 94%, p = 0.5, not significant) and none on v1. The 7B model's remaining failures are valid queries that return wrong values, which the loop cannot see.
- **Prompt v2 vs v1.** On the 1.5B model v2 raised accuracy from 63% to 75% without repair (8 questions gained, 2 lost, p = 0.11, not significant); with repair the two end within one question of each other. On the 7B model v2 gave no reliable gain.
- **Persistent failures.** Three questions (q36, q37, q46) fail for the 7B model under every configuration, and all return a plausible wrong number without any error.
- **The result-shape guard works but is narrow.** Where repair is off, it flagged exactly one answer in each of three configurations, and all three flagged answers were wrong (precision 3/3). It flagged 3 of the 37 wrong answers in those runs, because most wrong answers have the right shape. With repair on, it triggered a fix of q45 in 2 of the 4 repair-enabled configurations.
- **Contamination guard.** An earlier v2 prompt had few-shot examples resembling gold questions and scored 94% on the 7B model without repair. It was discarded; `tests/test_prompts.py` now fails if any example resembles a gold question.

### Failure analysis

| Question | Failure | Pattern |
|---|---|---|
| q36 average order lines per order | averaged `quantity` instead of counting lines | misread aggregate |
| q37 average order value | averaged per order line instead of per order | average of per-group totals |
| q45 orders containing more than one distinct product | `GROUP BY order_id ... HAVING` without an outer count returns one row per order instead of one number | wrong granularity (the shape guard targets this) |
| q46 employees above their department's average | `employees.department` inside a subquery over `employees` binds to the inner table, so the comparison is vacuous | shadowed correlated reference |

### Validity

Gold questions were written by the author against these schemas, 51 and 100 questions respectively. Confidence intervals are roughly ±8 to ±13 points on the demo set and ±8 to ±10 on Chinook, so only the differences marked above are supported. The numbers describe this pipeline on these databases; they are not a general text-to-SQL benchmark result.

Harness self-check (no LLM involved): an oracle that returns the gold SQL scores 100% through the full validator and sandbox on both datasets and both engines, and every gold query returns the same result on SQLite and PostgreSQL, and the oracle also scores 100% on every altered copy of the database used for scoring. This runs in CI.

## Quick start

Requires [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com).

```bash
ollama pull qwen2.5-coder:7b          # weak laptop: qwen2.5-coder:1.5b or 3b
uv sync
cp .env.example .env                  # Windows: copy .env.example .env
uv run python scripts/create_demo_db.py
uv run uvicorn querymind.main:app --reload
```

Open http://127.0.0.1:8000 and enter an API key. No virtualenv activation is needed (`uv run` manages `.venv`).

Demo keys (public, for the demo only; replace before any real use):

| Key | Role | Can read (demo) |
|---|---|---|
| `demo-admin-key` | admin | everything |
| `demo-sales-key` | sales | customers, products, orders, order_items |
| `demo-support-key` | support | customers (**without email**), orders |

## Datasets

| Dataset | What | Questions | Setup |
|---|---|---|---|
| `demo` | generated fake shop (5 tables) | 51 | `scripts/create_demo_db.py` |
| `chinook` | music store (11 tables, CamelCase names, `NVARCHAR`, `DATETIME`, composite keys) | 100 | shipped in `datasets/chinook/` |

To run the app on Chinook instead of the demo, put this in `.env`:

```
DB_PATH=datasets/chinook/chinook.db
ACCESS_CONFIG=datasets/chinook/access.yaml
SCHEMA_NOTES=datasets/chinook/schema_notes.yaml
```

Chinook roles: `admin` (everything), `analyst` (catalogue and sales, no personal data), `support` (customers without contact details; invoice billing addresses are hidden too). Chinook is a public sample database, realistic in shape but not production data.

## PostgreSQL

```bash
uv sync --extra postgres
# 1. load data (here: Chinook) into a database you administer
uv run python scripts/sqlite_to_postgres.py datasets/chinook/chinook.db postgresql://admin:pw@localhost:5432/qm
# 2. create least-privilege roles from the access file (re-run after editing it)
uv run python scripts/pg_setup_roles.py postgresql://admin:pw@localhost:5432/qm datasets/chinook/access.yaml qm_app app_password
# 3. point the app at the restricted login role
DB_URL=postgresql://qm_app:app_password@localhost:5432/qm
```

How it is enforced: every QueryMind role becomes a `NOLOGIN` PostgreSQL role (`qm_<role>`) holding `GRANT SELECT (allowed columns)` and nothing else. The application connects as `qm_app`, a `NOINHERIT` login role with no privileges of its own, and each request runs `SET LOCAL ROLE qm_<role>` inside a read-only transaction with a statement timeout, using a server-side cursor so large results are streamed and cut at the row limit. So even if the validator had a bug, the database refuses restricted columns. The setup also gives `qm_app` ceilings it cannot raise itself (`temp_file_limit`, `statement_timeout`).

The validator additionally rejects PostgreSQL-specific attacks: `pg_sleep`, `set_config`, file and large-object functions, `dblink`, `query_to_xml`, `repeat`/`lpad`/`rpad` (gigabyte values), `SELECT ... INTO`, locking clauses, `COPY`, `DO`, `SET`.

Gold questions and few-shot examples are written once in SQLite and transpiled with sqlglot; a test checks that all 95 gold queries return identical results on both engines.

## Evaluation

```bash
# compare models x prompt versions x repair rounds; raw results go to eval_results/
uv run python -m querymind.evaluation \
    --models qwen2.5-coder:1.5b qwen2.5-coder:7b \
    --prompts v1 v2 --repairs 0 2 \
    --update-readme README.md

# the other dataset and engine
uv run python -m querymind.evaluation --dataset chinook --models qwen2.5-coder:7b --update-readme README.md
uv run python -m querymind.evaluation --dataset chinook --db postgresql://qm_app:pw@localhost/qm --update-readme README.md

# inspect gold vs predicted SQL
uv run python scripts/show_failures.py q36 q37 q46
```

- **Metric**: execution accuracy. Row order is ignored unless the gold query has `ORDER BY`; column order is ignored (a *strict columns* figure is reported beside it); floats are compared to 6 significant digits. An answer counts only if its result matches the gold result on the real database **and** on four altered copies of it, each a valid database (primary keys, foreign keys and unique columns hold). Three copies have about 30% of every table's rows removed at random (tables under 30 rows are kept whole; rows that pointed at a removed row are removed too, nullable references are set to NULL). One copy keeps every row but shuffles the values of each ordinary column among the rows of its table. A query that matches on the real data only by chance (a join that happens to drop nothing, a count that happens to coincide, `Customer.Country` used where `Invoice.BillingCountry` was meant) fails on a copy. If a copy makes the gold result depend on how ties are broken (`ORDER BY ... LIMIT` cutting through equal values) that copy is skipped for that question. *Original DB only* is the same answers scored on the real database alone, which is how earlier versions of this table were scored.
- **Outcome per question**: `correct`, `coincidental` (matched on the real database, differs on an altered copy), `wrong_result`, `empty_wrong` (returned nothing, should have), `rejected`, `execution_error`, `cannot_answer`, `llm_error`.
- **Also reported**: accuracy with zero repairs, answers flagged for review, accuracy of unflagged answers, seconds per question, 95% Wilson interval.
- `--variants N` (default 3) sets the copies with rows removed, `--variant-shuffled N` (default 1) the copies with shuffled values, `--variant-fraction` and `--variant-seed` their parameters; `--variants 0 --variant-shuffled 0` scores on the real database only. PostgreSQL needs `--variant-admin-dsn` (or `QUERYMIND_EVAL_PG_ADMIN_DSN`), a superuser DSN used to create and drop the copies, and no other session connected to the database. `--rescore` scores the saved predictions of the latest results again without calling the model. `--samples N` enables self-consistency. `--backend oracle` runs the harness without an LLM. `--empty-retry` enables the retry-on-empty step. `--difficulty` and `--limit` give quick runs. `--timeout` sets the per-call model timeout. `--update-readme` rewrites the table of that dataset and engine from the latest result file per configuration.
- **Retrieval check** (no model): `uv run python -m querymind.evaluation.retrieval_bench` builds a 311-table schema from Chinook plus generated tables, 60 of them named to look like the real ones, and reports for how many gold questions the retrieval step shows every table the answer needs, before and after the widening retry.

Prompt versions (`querymind/prompts.py`): `v1` bare DDL baseline; `v2` adds column descriptions, sample values, business rules, engine-specific SQL hints, few-shot examples and follow-up handling. Few-shot examples and rules live in each dataset's `schema_notes.yaml`. Both are shown to a role only if they refer to tables that role can see, and a test checks that no table or column hidden from a role appears anywhere in its prompt.

## How a question is answered

```
question + session history
  -> prompt (only the tables/columns the role may see)
  -> LLM (async, timeout)
  -> validator            rejected  -> error fed back to the LLM, retry (MAX_REPAIRS)
  -> sandboxed execution  failed    -> error fed back to the LLM, retry
  -> result-shape guard   wrong shape -> fed back to the LLM, retry; else returned with a warning
  -> optional self-consistency vote across N samples
  -> rows | empty result (optional one retry) | typed error
```

The API and the evaluation harness call the same `run_pipeline`, so the measured system is the served system.

## Guarding against silent errors

A valid query that returns a wrong answer cannot be proven wrong without ground truth, so no check is complete. QueryMind layers checks that each catch a different subset, and the evaluation measures them.

1. **Result-shape guard** (deterministic, always on). A plain single-number question ("How many ...?") must return one value. If the query returns a table, the error is fed back for repair; if repair fails, the answer is returned with a `warnings` entry. It never fires on any gold answer (tested on both datasets).
2. **Self-consistency** (opt-in, `CONSISTENCY_SAMPLES=N`). N answers are sampled, executed and grouped by result set; the majority result is returned with a `confidence` (share of agreeing samples). Confidence below `MIN_AGREEMENT` sets `low_confidence` and the UI asks the user to verify. Cost: N model calls per question.
3. **Visible SQL**. Every response includes the SQL that ran; flagged answers are marked in the UI and in the audit log.

`--samples 5` reports how many answers were flagged and the accuracy of the unflagged ones. A guard is only useful if unflagged answers are more accurate than flagged ones.

## Security model

1. **Prompt**: the model only sees tables and columns the role may read, including notes, rules, examples and value hints.
2. **Validator** (sqlglot): exactly one `SELECT`/`UNION`; no write or DDL node; allowed tables only; no table-valued functions; no schema-qualified names; no CTE that shadows a real table; blocked functions per engine. Queries are qualified against the role's visible schema: `SELECT *` expands to allowed columns only, and any restricted or unknown column is rejected.
3. **Database**. SQLite: file opened `mode=ro`, `query_only`, an authorizer allowing reads only on whitelisted table and column pairs, a timeout (which also stops runaway recursive CTEs), row cap, per-value size cap and total result-size cap. PostgreSQL: see above.
4. **Access**: API keys stored as SHA-256 hashes, config loaded once; per-user rate limit on `/ask` and throttling of failed key attempts per IP (HTTP 429 with `Retry-After`).
5. **Audit**: every request logged to `logs/audit.jsonl` (user, role, question, SQL, status, attempts).

The database layer is tested without the validator, so either layer alone refuses the attacks in the test suite.

### Access config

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

Business hints for the model live in `schema_notes.yaml` (table and column descriptions, `business_rules`, `few_shot`). A rule with `tables:` is shown only to roles that see all of them, and `dialect:` limits it to one engine.

## API

| Endpoint | Purpose |
|---|---|
| `POST /ask` `{question, session_id?}` | Header `X-API-Key`. Returns `sql, explanation, columns, rows, truncated, empty, attempts, warnings, row_filtered_tables, confidence, low_confidence, message` |
| `GET /me` | User, role, visible tables and columns, row-filtered tables |
| `GET /health` | `ok`, or `degraded` if the access file on disk is invalid |
| `DELETE /session/{id}` | Forget a conversation |

`session_id` (8-64 chars `[A-Za-z0-9_-]`) enables follow-ups ("now only France"); the last 3 turns are kept in memory per user.

| Status | Meaning |
|---|---|
| 200 | OK. `empty: true` means the query ran and matched no rows (not an error); `warnings` or `low_confidence` mean the answer should be verified |
| 400 | Query failed to execute after all repair attempts |
| 401 | Missing or invalid key |
| 403 | Query rejected by the validator after all repair attempts |
| 422 | Question cannot be answered with the role's tables, or invalid input |
| 429 | Rate limit exceeded, or too many failed key attempts |
| 502 | **Only** Ollama problems: unreachable, timed out, model not pulled |
| 500 | A genuine bug (logged with traceback; never reported as a model outage) |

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

Before exposing it: replace the demo keys (`uv run python scripts/hash_key.py`), use a database account that can only read, and keep `.env` and `logs/` out of version control. Set `QUERYMIND_ENV=production` and `TRUSTED_PROXIES=127.0.0.1/32`. Sessions and rate limits live in `STATE_DB`: a SQLite file is enough for several workers on one host; set it to a `postgresql://` DSN when several hosts serve the same users.

## Project layout

```
querymind/              app: main, pipeline, llm, prompts, validator, guards, db, schema, engines,
                        pgtools, dialects, auth, ratelimit, sessions, audit
querymind/evaluation/   demo gold questions, metrics, runner (python -m querymind.evaluation)
datasets/chinook/       Chinook database, notes, access config, 100 gold questions, license
config/                 demo access.yaml and schema_notes.yaml
scripts/                create_demo_db, hash_key, show_failures, sqlite_to_postgres, pg_setup_roles
tests/                  LLM mocked; PostgreSQL tests run when a server is available
eval_results/           raw per-question evaluation output
```

## Development

```bash
uv run pytest -q
uv run ruff check . && uv run ruff format --check .

# include the PostgreSQL integration tests (they create and drop their own databases)
QUERYMIND_TEST_PG_ADMIN_DSN=postgresql://postgres:secret@localhost:5432/postgres uv run pytest -q
```

Tests cover the validator for both dialects, the database layer independently (SQLite authorizer, PostgreSQL role privileges), auth, rate limits, session isolation, the full `/ask` flow (every status code, repair loop, empty results, follow-ups, column rules, DoS attempts), prompt leakage per role, contamination of few-shot examples, the guards, and the evaluation scoring.

## Troubleshooting

- **502 "language model is unavailable"**: Ollama is not running (check the tray icon or run `ollama serve`) or the model is not pulled (`ollama pull <model>`). Other failures return their own status, so a 502 means exactly this.
- **Slow first query**: the model loads into memory on first use; the 7B model needs about 5-6 GB RAM/VRAM. On a weak laptop set `OLLAMA_MODEL=qwen2.5-coder:1.5b` in `.env`.
- **Timeouts on slow hardware**: raise `LLM_TIMEOUT_SECONDS` (API) or pass `--timeout` (evaluation).
- **PostgreSQL "permission denied"**: re-run `scripts/pg_setup_roles.py` after changing the access file or loading new tables.

## Limits

Each earlier limitation, what was done, and what remains. Anything marked **not removable** is a property of the problem, not a missing feature.

| Limitation | Now | What remains |
|---|---|---|
| Whole schema in every prompt | `querymind/retrieval.py`: when the role's schema exceeds `SCHEMA_PROMPT_BUDGET_CHARS`, tables are ranked (BM25 over names split at snake/CamelCase, notes, value hints; a table named in full in the question outranks tables that only share a word with it), completed with FK parents and bridge tables, and always include tables used earlier in the conversation. If the model names something it was not shown, the retry sees more. Schemas under the budget (both shipped datasets) are rendered exactly as before. Measured without a model (`python -m querymind.evaluation.retrieval_bench`; Chinook plus 300 generated tables, 311 in all): every table a gold query needs is shown for 92% of the 100 questions on the first try and for 94% after the widening retry. | The distractor tables are synthetic, so this shows behaviour at this size and with this kind of confusion, not on a particular schema. The misses are vocabulary gaps (the question says "bought" or "spent" and never names `invoice` or `invoiceline`); business vocabulary in the notes file closes them. For your own schema, run the evaluation with `--dataset-dir` on questions you have labelled. |
| No row-level security | `where:` per role and table in `access.yaml`, with per-user `attrs`. SQLite: every reference to a filtered table is wrapped in its predicate. PostgreSQL: native policies created by `pg_setup_roles.py`. Value hints are suppressed on filtered tables so they cannot leak other rows. | Predicate columns are readable by the SQLite engine layer even when the role cannot select them (the validator still forbids naming them). On PostgreSQL the database enforces the policies; `tests/test_postgres.py` exercises them against a real server (CI starts `postgres:16`; locally set `QUERYMIND_TEST_PG_ADMIN_DSN`). |
| No check proves an answer correct | **Not removable.** Added: every answer now carries a plain-language reading of the SQL built from the syntax tree (`explanation`), shown in the UI, so people who do not read SQL can compare it with the question. | Wrong-but-valid queries still exist. The shape guard, self-consistency and the explanation reduce how many get through unnoticed; none eliminates them. |
| PostgreSQL has no per-value memory cap | Validator measures stacked string growth through CTEs and subqueries (`growth_bits`, limit `MAX_AMPLIFY_DEPTH`), blocks `format`, caps query length. `deploy/postgres/docker-compose.yml` puts a hard memory, CPU and process ceiling on the server; roles get `work_mem` and idle timeouts. | Still no cap inside PostgreSQL itself: the container limit is what guarantees it. Row explosion (cross joins) is bounded by timeouts, not prevented. |
| Sessions, rate limits in memory; no key rotation; public demo keys | `STATE_DB` is a file (default `data/state.db`: durable, shared by the worker processes of one host) or a `postgresql://` DSN (shared by every host behind a load balancer; timestamps come from the database server's clock, so hosts need not agree on the time; `tests/test_state_pg.py`). Keys: several per user with `not_before`, `expires`, `revoked`; the file hot-reloads and a broken edit keeps the last good config (`/health` shows it). `QUERYMIND_ENV=production` refuses to start with the demo keys. `scripts/new_key.py` makes keys. Behind a proxy the failed-key throttle now uses the real client address (`TRUSTED_PROXIES`); before, one attacker could lock out every user. | The PostgreSQL store opens a connection per operation; put a connection pooler such as PgBouncer in front for high request rates. The schema cache is derived data and rebuilds on demand. |
| Sample values reach the prompt | Value hints from personal-looking columns (email, phone, address...) are never read; any value that is long, contains control characters or reads like an instruction removes that whole column's hints; `no_samples:` in the notes file opts columns out. | **Not removable:** text in other columns can still reach the model, and a model can be steered by text. What bounds the damage is the validator and the database privileges, not the filter. |
| Chance matches on a small database | Answers must match on the real database and on four altered copies that are valid databases: three with about 30% of the rows removed and the foreign keys kept intact, one with the values of ordinary columns shuffled between rows (keys, references and unique columns stay). Copies where an `ORDER BY ... LIMIT` is cut through by ties are skipped. Float noise is 6 significant digits; *strict columns* and *original DB only* figures are reported beside the headline. | A question whose correct answer is empty stays empty on every copy. A shuffled copy can count a defensible reading as different when it rests on a value that happens to line up with a relationship (for example filtering employees on the job title `Sales Support Agent` instead of joining through `SupportRepId`); the *original DB only* column gives the score without these checks, and `--variant-shuffled 0` turns the shuffled copy off. |
| Gold sets author-written and small | Chinook has 100 questions (22 easy, 47 medium, 31 hard), each checked to return the same result on SQLite and PostgreSQL and to be free of ties, which puts 95% intervals at roughly ±8 to ±10 points. `python -m querymind.evaluation --import-benchmark` converts Spider/BIRD files, `--dataset-dir` runs any directory, and `scripts/harvest_gold.py` lists real questions from the audit log for a human to label. | **Not removable by code:** the questions are still written by the author, and accuracy measured on Chinook does not transfer to another schema. Before relying on it, label real questions from your own audit log and run the evaluation on them. |

New access-file syntax:

```yaml
roles:
  regional:
    tables:
      customers: {columns: [id, name], where: "country = :country"}
      orders: "*"
users:
  dave:
    role: regional
    attrs: {country: France}
    keys:
      - {sha256: "<old>", expires: "2027-02-01"}
      - {sha256: "<new>", label: "2027-01"}
```

## License and credits

MIT. Free to use, modify and distribute, **with credit to Lyna Mbarky** (keep the copyright notice in `LICENSE`).

The Chinook sample database (`datasets/chinook/chinook.db`) is by Luis Rocha and distributed under the MIT license, see `datasets/chinook/LICENSE-chinook.md`.
