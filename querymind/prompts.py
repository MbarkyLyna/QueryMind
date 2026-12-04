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
        "How many orders does each customer have? Show the customer name and the count, highest first.",
        "SELECT c.name, COUNT(o.id) AS order_count FROM customers c "
        "JOIN orders o ON o.customer_id = c.id GROUP BY c.id, c.name ORDER BY order_count DESC",
    ),
    (
        "Total revenue per product category.",
        "SELECT p.category, SUM(oi.quantity * p.price) AS revenue FROM order_items oi "
        "JOIN products p ON p.id = oi.product_id GROUP BY p.category",
    ),
    (
        "Number of orders placed in March 2025.",
        "SELECT COUNT(*) FROM orders WHERE strftime('%Y-%m', order_date) = '2025-03'",
    ),
    (
        "Customers who have never placed an order.",
        "SELECT name FROM customers WHERE id NOT IN (SELECT customer_id FROM orders)",
    ),
)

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
