# QueryMind

Ask your database questions in plain language. A **local, open-source LLM** (Ollama) writes the SQL, a **layered security model** decides what may run, and an **evaluation harness** measures whether the SQL is actually correct.

- **Measured**: 51 gold questions, execution accuracy (result sets compared, not SQL text), per model / prompt version / repair setting / difficulty, with 95% confidence intervals.
- **Safe by construction**: SQL validator + column-level access + read-only sandboxed SQLite connection. The LLM is never trusted.
- **Private**: nothing leaves your machine.

## Results

<!-- RESULTS:START -->
_Not measured yet. Run the evaluation below and it fills this table in:_

`uv run python -m querymind.evaluation --models qwen2.5-coder:3b qwen2.5-coder:7b --update-readme README.md`
<!-- RESULTS:END -->

Harness self-check (no LLM involved): an oracle that returns the gold SQL scores 100% through the full validator and sandbox, which proves the scoring is not broken and that the validator never changes a query's result. This runs in CI.

## Quick start

Requires [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com).

```bash
ollama pull qwen2.5-coder:7b          # weak laptop: qwen2.5-coder:3b
uv sync
cp .env.example .env                  # Windows: copy .env.example .env
uv run python scripts/create_demo_db.py
uv run uvicorn querymind.main:app --reload
```

Open http://127.0.0.1:8000 and enter an API key. No virtualenv activation is needed (`uv run` handles it), so PowerShell's `Activate.ps1` execution policy never comes up.

Demo keys (public, for the demo only; replace before any real use):

| Key | Role | Can read |
|---|---|---|
| `demo-admin-key` | admin | everything |
| `demo-sales-key` | sales | customers, products, orders, order_items |
| `demo-support-key` | support | customers (**without email**), orders |

## Evaluation

```bash
# compare models x prompt versions x repair rounds, write raw results to eval_results/
uv run python -m querymind.evaluation \
    --models qwen2.5-coder:3b qwen2.5-coder:7b \
    --prompts v1 v2 --repairs 0 2 \
    --update-readme README.md
```

- **Gold set**: `querymind/evaluation/questions.jsonl`. 12 easy, 22 medium, 17 hard; tags for joins, aggregates, date logic, subqueries, set operations, empty results and 5 multi-turn follow-ups.
- **Metric**: execution accuracy. Row order is ignored unless the gold query has `ORDER BY`; column order is ignored; floats compared to 4 decimals.
- **Outcome per question**: `correct`, `wrong_result`, `empty_wrong` (returned nothing, should have), `rejected`, `execution_error`, `cannot_answer`, `llm_error`.
- **Also reported**: accuracy with zero repairs, questions rescued by the repair loop, mean attempts, seconds/question, 95% Wilson interval. With ~50 questions the interval is wide (about +/-12 points); differences smaller than that are noise.
- `--backend oracle` runs the harness without an LLM. `--empty-retry` enables the retry-on-empty step. `--difficulty` / `--limit` for quick runs.

Prompt versions (`querymind/prompts.py`): `v1` bare DDL baseline; `v2` adds column descriptions, sample values, business rules (revenue = quantity x price), SQLite hints, few-shot examples and follow-up handling. Few-shot examples are shown to a role only if they validate against that role's visible schema, so they can never leak a hidden column.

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

## Security model

1. **Prompt**: the model only sees tables and columns the role may read.
2. **Validator** (sqlglot): exactly one `SELECT`/`UNION`; no write/DDL node anywhere; allowed tables only; no table-valued functions; no schema-qualified names; no CTE that shadows a real table; blocked functions (`load_extension`, `zeroblob`, `randomblob`, ...). Queries are qualified against the role's visible schema: `SELECT *` expands to allowed columns only, and any restricted or unknown column is rejected.
3. **Database**: file opened `mode=ro`, `query_only`, a SQLite **authorizer** allowing reads only on whitelisted table+column pairs and denying dangerous functions, a timeout (also stops runaway recursive CTEs), row cap, per-value size cap (`SQLITE_LIMIT_LENGTH`) and total result-size cap.
4. **Access**: API keys stored as SHA-256 hashes, config loaded once.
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
| `POST /ask` `{question, session_id?}` | Header `X-API-Key`. Returns `sql, columns, rows, truncated, empty, attempts, message` |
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
| 502 | **Only** Ollama problems: unreachable, timed out, model not pulled |
| 500 | A genuine bug (logged with traceback; never reported as a model outage) |

## Development

```bash
uv run pytest -q
uv run ruff check . && uv run ruff format --check .
```

Tests (LLM mocked) cover the validator, the database layer independently, auth, session isolation, the full `/ask` flow (every status code, repair loop, empty results, follow-ups, column rules, DoS attempts) and the evaluation scoring.

## Troubleshooting

- **502 "language model is unavailable"**: Ollama is not running (check the tray icon or run `ollama serve`) or the model is not pulled (`ollama pull <model>`). Other failures return their own status, so a 502 means exactly this.
- **Slow first query**: the 7B model needs about 5-6 GB RAM/VRAM and loads on first use. On a weak laptop set `OLLAMA_MODEL=qwen2.5-coder:3b` in `.env`.
- **Timeouts on slow hardware**: raise `LLM_TIMEOUT_SECONDS`.

## Known limitations

- SQLite only. A PostgreSQL port would use a read-only role plus the same validator and column rules.
- Session history is in memory (single process, lost on restart).
- The model can still produce a wrong but valid query; the evaluation quantifies this, it does not eliminate it.
- The 51-question gold set targets the demo schema; small-n confidence intervals are wide.

## License

MIT. Free to use, modify and distribute, **with credit to Lyna Mbarky** (keep the copyright notice in `LICENSE`).
