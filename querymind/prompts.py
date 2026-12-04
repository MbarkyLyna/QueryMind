"""Prompt versions. Each version is a named, comparable experiment.

v1  baseline: bare DDL + rules (the original QueryMind prompt)
v2  column descriptions, sample values, business rules, SQLite hints, few-shot examples,
    and follow-up handling
"""

from dataclasses import dataclass

from querymind.schema import Access, DbSchema, render_schema

V1_SYSTEM = """You are a SQL generator for a SQLite database.

Database schema (the only tables you may use):

{schema}

Rules:
- Output exactly one SQLite SELECT statement and nothing else.
- Use only the tables and columns shown above.
- Never write INSERT, UPDATE, DELETE, DROP, ALTER, CREATE, PRAGMA or ATTACH.
- Do not add explanations or comments.
- If the question cannot be answered with the given schema, output exactly: CANNOT_ANSWER
"""

V2_SYSTEM = """You are an expert SQLite analyst. Translate the user's question into ONE SQLite SELECT query.

{schema}

Rules:
- Output exactly one SQLite SELECT statement and nothing else: no markdown, no comments, no explanation.
- Use only the tables and columns listed above. Never invent columns.
- Join through the foreign keys shown (-> table.column). Qualify columns with table aliases when joining.
- Match text literals exactly as shown in the values lists (spelling and case).
- SQLite specifics: integer / integer is integer division, so multiply by 1.0 for ratios;
  dates are TEXT 'YYYY-MM-DD'; use strftime for year/month; use LIMIT for "top N".
- When the question asks for a count, sum or average, return only the columns requested.
- Count distinct entities (COUNT(DISTINCT ...)) when joins can duplicate rows.
- If the conversation has earlier questions and the new one refers to them ("that", "those",
  "now only", "same but"), modify the previous query accordingly.
- If the question cannot be answered with the tables and columns above, output exactly: CANNOT_ANSWER
{examples}"""

# (question, sql). Each example is shown to a role only if it validates against that role's
# visible schema, so examples can never leak a table or column the role may not see.
FEW_SHOT: tuple[tuple[str, str], ...] = (
    (
        "Average price of the products in each category.",
        "SELECT category, AVG(price) AS avg_price FROM products GROUP BY category",
    ),
    (
        "Names of the two customers who signed up earliest.",
        "SELECT name FROM customers ORDER BY created_at ASC LIMIT 2",
    ),
    (
        "How many different customers have placed an order, per order status?",
        "SELECT status, COUNT(DISTINCT customer_id) AS customers FROM orders GROUP BY status",
    ),
    (
        "Customers who signed up in December 2024.",
        "SELECT name FROM customers WHERE strftime('%Y-%m', created_at) = '2024-12'",
    ),
    (
        "Average quantity per order line for each product category.",
        "SELECT p.category, AVG(oi.quantity) AS avg_quantity FROM order_items oi "
        "JOIN products p ON p.id = oi.product_id GROUP BY p.category",
    ),
)

# Rule: no example may resemble a question in querymind/evaluation/questions.jsonl,
# otherwise v2 is graded on questions it was shown (enforced by tests/test_prompts.py).

VERSIONS = ("v1", "v2")


@dataclass(frozen=True)
class PromptContext:
    schema_text: str
    examples_text: str


def build_context(
    version: str,
    schema: DbSchema,
    access: Access,
    notes_path: str | None,
    example_ok,  # callable(sql) -> bool, validates an example against the role
) -> PromptContext:
    if version not in VERSIONS:
        raise ValueError(f"Unknown prompt version '{version}'. Choose from {VERSIONS}.")
    if version == "v1":
        return PromptContext(render_schema(schema, access, None, detailed=False), "")
    shots = [(q, s) for q, s in FEW_SHOT if example_ok(s)]
    examples = ""
    if shots:
        examples = "\nExamples:\n" + "\n".join(f"Q: {q}\nSQL: {s}\n" for q, s in shots)
    return PromptContext(render_schema(schema, access, notes_path, detailed=True), examples)


def system_prompt(version: str, ctx: PromptContext) -> str:
    template = V1_SYSTEM if version == "v1" else V2_SYSTEM
    if version == "v1":
        return template.format(schema=ctx.schema_text)
    return template.format(schema=ctx.schema_text, examples=ctx.examples_text)
