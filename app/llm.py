"""Natural language to SQL using a local model served by Ollama."""
import re

import ollama

from app.config import settings

SYSTEM_PROMPT = """You are a SQL generator for a SQLite database.

Database schema (the only tables you may use):

{schema}

Rules:
- Output exactly one SQLite SELECT statement and nothing else.
- Use only the tables and columns shown above.
- Never write INSERT, UPDATE, DELETE, DROP, ALTER, CREATE, PRAGMA or ATTACH.
- Do not add explanations or comments.
- If the question cannot be answered with the given schema, output exactly: CANNOT_ANSWER
"""


class CannotAnswer(Exception):
    pass


def _extract_sql(text: str) -> str:
    text = text.strip()
    match = re.search(r"```(?:sql)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if match:
        text = match.group(1).strip()
    return text.rstrip(";").strip()


def question_to_sql(question: str, schema_ddl: str) -> str:
    client = ollama.Client(host=settings.ollama_host)
    response = client.chat(
        model=settings.ollama_model,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT.format(schema=schema_ddl)},
            {"role": "user", "content": question},
        ],
        options={"temperature": 0},
    )
    sql = _extract_sql(response["message"]["content"])
    if sql.upper().startswith("CANNOT_ANSWER"):
        raise CannotAnswer("The question cannot be answered with the tables available to your role.")
    return sql
