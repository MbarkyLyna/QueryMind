"""Prompt versions. Each version is a named, comparable experiment.

v1  baseline: bare DDL + rules (the original QueryMind prompt)
v2  column descriptions, sample values, business rules, SQLite hints, few-shot examples,
    and follow-up handling
"""

from dataclasses import dataclass

from querymind.dialects import to_dialect
from querymind.schema import Access, DbSchema, load_notes, render_schema

V1_SYSTEM = """You are a SQL generator for a {engine} database.

Database schema (the only tables you may use):

{schema}

Rules:
- Output exactly one {engine} SELECT statement and nothing else.
- Use only the tables and columns shown above.
- Never write INSERT, UPDATE, DELETE, DROP, ALTER, CREATE, PRAGMA or ATTACH.
- Do not add explanations or comments.
- If the question cannot be answered with the given schema, output exactly: CANNOT_ANSWER
"""

V2_SYSTEM = """You are an expert {engine} analyst. Translate the user's question into ONE {engine} SELECT query.

{schema}

Rules:
- Output exactly one {engine} SELECT statement and nothing else: no markdown, no comments, no explanation.
- Use only the tables and columns listed above. Never invent columns.
- Join through the foreign keys shown (-> table.column). Qualify columns with table aliases when joining.
- Match text literals exactly as shown in the values lists (spelling and case).
- {engine} specifics: {specifics}
- When the question asks for a count, sum or average, return only the columns requested.
- Count distinct entities (COUNT(DISTINCT ...)) when joins can duplicate rows.
- If the conversation has earlier questions and the new one refers to them ("that", "those",
  "now only", "same but"), modify the previous query accordingly.
- If the question cannot be answered with the tables and columns above, output exactly: CANNOT_ANSWER
{examples}"""

ENGINES = {
    "sqlite": (
        "SQLite",
        "integer / integer is integer division, so multiply by 1.0 for ratios; "
        'dates are TEXT, use strftime for year/month; use LIMIT for "top N".',
    ),
    "postgres": (
        "PostgreSQL",
        "integer / integer is integer division, so multiply by 1.0 for ratios; use "
        "EXTRACT(YEAR FROM col) or TO_CHAR(col, 'YYYY-MM') for date parts (cast text dates with "
        "::date); every non-aggregated selected column must be in GROUP BY; identifiers are "
        'lower-case; use LIMIT for "top N".',
    ),
}

VERSIONS = ("v1", "v2")


@dataclass(frozen=True)
class PromptContext:
    schema_text: str
    examples_text: str
    dialect: str = "sqlite"


def build_context(
    version: str,
    schema: DbSchema,
    access: Access,
    notes_path: str | None,
    example_ok,  # callable(sql) -> bool
    row_filtered: frozenset[str] = frozenset(),
) -> PromptContext:
    if version not in VERSIONS:
        raise ValueError(f"Unknown prompt version '{version}'. Choose from {VERSIONS}.")
    if version == "v1":
        return PromptContext(
            render_schema(schema, access, None, detailed=False), "", schema.dialect
        )
    # Examples live in the dataset's schema_notes.yaml (`few_shot:`). Each is shown to a role only
    # if it validates against that role's visible schema, so examples cannot leak hidden columns.
    notes = load_notes(notes_path) if notes_path else {}
    shots = [
        (e["question"], to_dialect(e["sql"], schema.dialect))
        for e in notes.get("few_shot", [])
        if example_ok(to_dialect(e["sql"], schema.dialect))
    ]
    examples = ""
    if shots:
        examples = "\nExamples:\n" + "\n".join(f"Q: {q}\nSQL: {s}\n" for q, s in shots)
    return PromptContext(
        render_schema(schema, access, notes_path, detailed=True, row_filtered=row_filtered),
        examples,
        schema.dialect,
    )


def system_prompt(version: str, ctx: PromptContext) -> str:
    engine, specifics = ENGINES[ctx.dialect]
    if version == "v1":
        return V1_SYSTEM.format(schema=ctx.schema_text, engine=engine)
    return V2_SYSTEM.format(
        schema=ctx.schema_text, examples=ctx.examples_text, engine=engine, specifics=specifics
    )
