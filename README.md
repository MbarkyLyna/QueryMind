# Secure Text-to-SQL Assistant

Ask questions about a database in plain language. A local LLM turns each question into a SQL query, and the query only runs if it passes strict security checks: read-only, table whitelist, and per-role access.

The project is small on purpose. Everything runs locally, with free and open source components, and no data leaves your machine.

## What it does

1. A user sends a question with an API key.
2. The API identifies the user and their role.
3. The LLM receives only the schema of the tables that role may access.
4. The generated SQL is parsed and validated before anything touches the database.
5. The query runs on a read-only connection with a second layer of protection.
6. The result is returned and the whole exchange is written to an audit log.

```
Question --> Auth (API key -> role) --> LLM (sees allowed schema only)
                                              |
                                              v
Result <-- Read-only execution <-- SQL validator (parse, whitelist)
   |
   v
Audit log
```

## Stack

| Component | Role |
|-----------|------|
| Python 3.10+ | Language |
| FastAPI | HTTP API |
| Ollama | Runs the LLM locally (default model: `qwen2.5-coder:7b`, any Ollama model works) |
| sqlglot | SQL parsing and validation |
| SQLite | Demo database |
| Plain HTML and JavaScript | Minimal web interface, no build step |
| pytest | Tests |

## Security design

The LLM output is treated as untrusted input. Protection does not rely on the prompt.

| Layer | What it enforces |
|-------|------------------|
| Role-based schema | The model only sees the tables the user's role may access |
| SQL validator | Exactly one statement, SELECT only (UNION allowed), no write or DDL node anywhere in the query, every table in the role's whitelist, no schema-qualified names, no table-valued functions, no dangerous functions |
| Read-only connection | SQLite file opened in `mode=ro` with `query_only` enabled |
| SQLite authorizer | A second whitelist enforced by the database engine itself: reads allowed only on permitted tables, everything else denied |
| Limits | Maximum rows returned and a query timeout |
| Audit log | Every request is recorded with user, role, question, SQL and outcome |

If the validator ever has a bug, the read-only connection and the authorizer still block the query.

## Quick start

### 1. Install Ollama and pull a model

Install Ollama from https://ollama.com, then:

```
ollama pull qwen2.5-coder:7b
```

### 2. Set up the project

```
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python scripts/create_demo_db.py
```

Optional: copy `.env.example` to `.env` to change the model, database path or limits.

### 3. Run

```
uvicorn app.main:app --reload
```

Open http://localhost:8000, enter an API key and ask a question.

## Roles and users

Access is defined in `config/access.yaml`.

| User | API key | Role | Tables |
|------|---------|------|--------|
| alice | `demo-admin-key` | admin | customers, products, orders, order_items, employees |
| bob | `demo-sales-key` | sales | customers, products, orders, order_items |
| carol | `demo-support-key` | support | customers, orders |

Try the same question with different keys. For example, "What is the average salary per department?" works for alice, and is refused or not answerable for bob and carol, because the `employees` table is invisible to their roles.

Change the demo keys before any real use.

## API

All endpoints except `/` require the header `X-API-Key`.

| Method | Path | Description |
|--------|------|-------------|
| GET | `/me` | Current user, role and allowed tables |
| POST | `/ask` | Body: `{"question": "..."}`. Returns the SQL, columns, rows and a `truncated` flag |

Example:

```
curl -X POST http://localhost:8000/ask \
  -H "X-API-Key: demo-sales-key" \
  -H "Content-Type: application/json" \
  -d '{"question": "Top 5 customers by total spending"}'
```

Status codes: `401` invalid key, `403` query rejected by the validator, `422` question cannot be answered with the allowed tables, `400` SQL execution error, `502` the model is unreachable.

## Tests

```
pytest
```

The tests cover the validator (allowed queries, forbidden tables, writes, multiple statements, system tables, dangerous functions) and the execution layer (read-only enforcement, authorizer, row limit). The execution tests bypass the validator on purpose to prove the database layer blocks unsafe queries by itself.

## Project structure

```
secure-text-to-sql/
  app/
    main.py          API endpoints and request flow
    auth.py          API key authentication, role lookup
    llm.py           Question to SQL through Ollama
    validator.py     SQL validation (core security layer)
    db.py            Read-only execution, authorizer, limits
    audit.py         JSON lines audit log
    config.py        Settings from environment variables
    static/
      index.html     Minimal web interface
  config/
    access.yaml      Roles, tables and users
  scripts/
    create_demo_db.py  Generates the demo database
  tests/
    test_validator.py
    test_db.py
  requirements.txt
  .env.example
  LICENSE
```

## Known limits

- The model can still generate a wrong query. Security guarantees what a query can access, not that the answer is correct.
- Access control is at table level. Column-level or row-level rules (for example, hiding a salary column) are not implemented.
- API keys are stored in plain text in a config file. This is acceptable for a demo only.
- SQLite is used for simplicity. For PostgreSQL or MySQL, the same design applies, but the authorizer layer must be replaced by a database role with SELECT grants on the allowed tables.

## Possible extensions

- Column-level permissions in `access.yaml`
- PostgreSQL support with a dedicated read-only database role
- Per-user rate limiting
- A small evaluation set of questions with expected SQL to compare models

## License

Copyright (c) 2026 [YOUR FULL NAME]. All rights reserved. See the `LICENSE` file. No use, copy or redistribution without written permission.
