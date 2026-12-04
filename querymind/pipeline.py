"""Question -> validated SQL -> rows. Shared by the API and the evaluation harness,
so the thing that is measured is exactly the thing that is served."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field

from querymind.config import settings
from querymind.db import ExecutionError, execute_readonly
from querymind.llm import CannotAnswer, ChatBackend, generate_sql
from querymind.prompts import build_context, system_prompt
from querymind.schema import Access, load_schema
from querymind.validator import ValidationError, validate_sql


@dataclass(frozen=True)
class PipelineConfig:
    db_path: str
    notes_path: str | None
    prompt_version: str = "v2"
    max_repairs: int = 2
    retry_on_empty: bool = True
    max_rows: int = 200

    @classmethod
    def from_settings(cls) -> "PipelineConfig":
        return cls(
            db_path=settings.db_path,
            notes_path=settings.schema_notes,
            prompt_version=settings.prompt_version,
            max_repairs=settings.max_repairs,
            retry_on_empty=settings.retry_on_empty,
            max_rows=settings.max_rows,
        )


@dataclass
class Attempt:
    sql: str
    error: str | None = None  # None = produced rows
    kind: str = "ok"  # ok | rejected | execution_error | empty


@dataclass
class PipelineResult:
    sql: str
    columns: list[str]
    rows: list[list]
    truncated: bool
    empty: bool
    attempts: list[Attempt] = field(default_factory=list)

    @property
    def repaired(self) -> bool:
        return any(a.kind in ("rejected", "execution_error") for a in self.attempts)


class PipelineError(Exception):
    """Final failure after all repair attempts. `kind` maps to an HTTP status."""

    def __init__(self, kind: str, message: str, sql: str | None, attempts: list[Attempt]):
        super().__init__(message)
        self.kind, self.sql, self.attempts = kind, sql, attempts


def _repair_message(error: str) -> str:
    return (
        f"That query failed: {error}\n"
        "Write a corrected query. Use only the tables and columns in the schema. "
        "Output only one SQLite SELECT statement."
    )


_EMPTY_MESSAGE = (
    "That query ran but returned no rows. Check the filter values against the 'values' lists "
    "(exact spelling and case) and the join and date logic. If an empty result is truly "
    "correct, output the same query. Output only one SQLite SELECT statement."
)


async def run_pipeline(
    question: str,
    access: Access,
    backend: ChatBackend,
    cfg: PipelineConfig,
    history: Sequence[tuple[str, str]] = (),
) -> PipelineResult:
    schema = load_schema(cfg.db_path)

    def example_ok(sql: str) -> bool:
        try:
            validate_sql(sql, access, schema)
            return True
        except ValidationError:
            return False

    ctx = build_context(cfg.prompt_version, schema, access, cfg.notes_path, example_ok)
    messages: list[dict[str, str]] = [
        {"role": "system", "content": system_prompt(cfg.prompt_version, ctx)}
    ]
    for past_q, past_sql in history:
        messages += [
            {"role": "user", "content": past_q},
            {"role": "assistant", "content": past_sql},
        ]
    messages.append({"role": "user", "content": question})

    attempts: list[Attempt] = []
    last_kind, last_error, last_sql = "", "", None

    async def run_once(raw_sql: str) -> dict:
        safe_sql = validate_sql(raw_sql, access, schema)
        result = await asyncio.to_thread(
            execute_readonly, safe_sql, access, cfg.db_path, cfg.max_rows
        )
        result["sql"] = safe_sql
        return result

    for round_no in range(cfg.max_repairs + 1):
        try:
            raw_sql = await generate_sql(backend, messages)
        except CannotAnswer:
            if round_no == 0:
                raise
            break  # a repair round gave up: report the previous failure
        last_sql = raw_sql
        try:
            result = await run_once(raw_sql)
        except ValidationError as exc:
            last_kind, last_error = "rejected", str(exc)
            attempts.append(Attempt(raw_sql, str(exc), "rejected"))
        except ExecutionError as exc:
            last_kind, last_error = "execution_error", str(exc)
            attempts.append(Attempt(raw_sql, str(exc), "execution_error"))
        else:
            break
        messages += [
            {"role": "assistant", "content": raw_sql},
            {"role": "user", "content": _repair_message(last_error)},
        ]
    else:
        result = None

    if result is None:
        raise PipelineError(last_kind, last_error, last_sql, attempts)

    attempts.append(Attempt(result["sql"], None, "ok" if result["rows"] else "empty"))

    # An empty result is not an error, but it is often a wrong literal. Retry once.
    if not result["rows"] and cfg.retry_on_empty:
        retry_messages = [
            *messages,
            {"role": "assistant", "content": result["sql"]},
            {"role": "user", "content": _EMPTY_MESSAGE},
        ]
        try:
            retry_sql = await generate_sql(backend, retry_messages)
            retry = await run_once(retry_sql)
        except (CannotAnswer, ValidationError, ExecutionError):
            retry = None
        if retry and retry["rows"]:
            attempts.append(Attempt(retry["sql"], None, "ok"))
            result = retry

    return PipelineResult(
        sql=result["sql"],
        columns=result["columns"],
        rows=result["rows"],
        truncated=result["truncated"],
        empty=not result["rows"],
        attempts=attempts,
    )
