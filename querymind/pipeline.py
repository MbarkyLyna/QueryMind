"""Question -> validated SQL -> rows. Shared by the API and the evaluation harness,
so the thing that is measured is exactly the thing that is served."""

import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

from querymind.compare import signature
from querymind.config import settings
from querymind.db import ExecutionError, execute_readonly
from querymind.guards import shape_problem
from querymind.llm import CannotAnswer, ChatBackend, generate_sql
from querymind.prompts import ENGINES, build_context, system_prompt
from querymind.retrieval import select_access
from querymind.rowsecurity import RowPolicy, apply_row_filters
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
    samples: int = 1
    min_agreement: float = 0.6
    sample_temperature: float = 0.7
    schema_budget: int = 24000  # chars of schema shown before retrieval trims it
    retrieval_top: int = 8

    @classmethod
    def from_settings(cls) -> "PipelineConfig":
        return cls(
            db_path=settings.db_path,
            notes_path=settings.schema_notes,
            prompt_version=settings.prompt_version,
            max_repairs=settings.max_repairs,
            retry_on_empty=settings.retry_on_empty,
            max_rows=settings.max_rows,
            samples=settings.consistency_samples,
            min_agreement=settings.min_agreement,
            sample_temperature=settings.sample_temperature,
            schema_budget=settings.schema_prompt_budget,
            retrieval_top=settings.retrieval_top_tables,
        )


@dataclass
class Attempt:
    sql: str
    error: str | None = None  # None = produced rows
    kind: str = "ok"  # ok | rejected | execution_error | empty | suspect


@dataclass
class PipelineResult:
    sql: str
    columns: list[str]
    rows: list[list]
    truncated: bool
    empty: bool
    attempts: list[Attempt] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    confidence: float | None = None  # share of sampled answers agreeing (None = not sampled)
    low_confidence: bool = False
    selected_by: str = "greedy"  # greedy | majority
    filtered_tables: list[str] = field(default_factory=list)  # tables a row filter limited

    @property
    def repaired(self) -> bool:
        return any(a.kind in ("rejected", "execution_error", "suspect") for a in self.attempts)

    @property
    def flagged(self) -> bool:
        """True when the answer should be verified by a human."""
        return bool(self.warnings) or self.low_confidence


class PipelineError(Exception):
    """Final failure after all repair attempts. `kind` maps to an HTTP status."""

    def __init__(self, kind: str, message: str, sql: str | None, attempts: list[Attempt]):
        super().__init__(message)
        self.kind, self.sql, self.attempts = kind, sql, attempts


def _engine(dialect: str) -> str:
    return ENGINES[dialect][0]


def _repair_message(error: str, dialect: str = "sqlite") -> str:
    return (
        f"That query failed: {error}\n"
        "Write a corrected query. Use only the tables and columns in the schema. "
        f"Output only one {_engine(dialect)} SELECT statement."
    )


def _empty_message(dialect: str = "sqlite") -> str:
    return (
        "That query ran but returned no rows. Check the filter values against the 'values' lists "
        "(exact spelling and case) and the join and date logic. If an empty result is truly "
        f"correct, output the same query. Output only one {_engine(dialect)} SELECT statement."
    )


# Errors that mean "the model used a table or column it was not shown".
_UNKNOWN_NAME = re.compile(
    r"not allowed for your role|unknown or restricted column|no such (table|column)"
    r"|does not exist|undefined (table|column)",
    re.IGNORECASE,
)


def _merge_access(access: Access, extra: dict[str, frozenset[str]]) -> dict:
    """Columns a row filter reads must be readable by the engine even if the role cannot select
    them. The validator has already refused any query that names such a column."""
    return {t: frozenset(cols | extra.get(t, frozenset())) for t, cols in access.items()}


def _touched(sql: str, tables, dialect: str) -> list[str]:
    try:
        used = {t.name.lower() for t in sqlglot.parse_one(sql, read=dialect).find_all(exp.Table)}
    except Exception:
        return []
    return sorted(used & set(tables))


async def run_pipeline(
    question: str,
    access: Access,
    backend: ChatBackend,
    cfg: PipelineConfig,
    history: Sequence[tuple[str, str]] = (),
    role: str | None = None,
    policy: RowPolicy | None = None,
) -> PipelineResult:
    schema = load_schema(cfg.db_path)
    policy = policy or RowPolicy()
    row_filtered = frozenset(policy.filters)
    shown: dict = dict(access)

    def make_system(widen: int) -> str:
        nonlocal shown
        # The whole schema if it fits the budget (the usual case), else the relevant part of it.
        shown = select_access(
            question, history, schema, access, cfg.notes_path, cfg.schema_budget * widen,
            cfg.retrieval_top, widen, row_filtered,
        )  # fmt: skip

        def example_ok(sql: str) -> bool:
            try:
                validate_sql(sql, shown, schema)
                return True
            except ValidationError:
                return False

        ctx = build_context(
            cfg.prompt_version, schema, shown, cfg.notes_path, example_ok, row_filtered
        )
        return system_prompt(cfg.prompt_version, ctx)

    widen = 1
    messages: list[dict[str, str]] = [{"role": "system", "content": make_system(widen)}]
    for past_q, past_sql in history:
        messages += [
            {"role": "user", "content": past_q},
            {"role": "assistant", "content": past_sql},
        ]
    messages.append({"role": "user", "content": question})

    base_messages = list(messages)
    attempts: list[Attempt] = []
    last_kind, last_error, last_sql = "", "", None
    suspect: tuple[dict, str] | None = None  # executed fine, but the shape looks wrong
    result: dict | None = None

    async def run_once(raw_sql: str) -> dict:
        safe_sql = validate_sql(raw_sql, access, schema)
        run_sql, run_access = safe_sql, access
        if policy and schema.dialect == "sqlite":
            # PostgreSQL enforces row filters natively (policies); SQLite has none, so every
            # reference to a filtered table is wrapped in its predicate.
            run_sql = apply_row_filters(safe_sql, policy, access, schema.dialect)
            run_access = _merge_access(access, policy.filter_columns())
        out = await asyncio.to_thread(
            execute_readonly,
            run_sql,
            run_access,
            cfg.db_path,
            cfg.max_rows,
            role=role,
            attrs=policy.settings if policy else None,
        )
        out["sql"] = safe_sql
        return out

    def widen_if_unseen(error: str) -> None:
        """The model reached for a table or column the retrieval did not show: show more."""
        nonlocal widen
        if len(shown) < len(access) and _UNKNOWN_NAME.search(error):
            widen *= 2
            messages[0] = {"role": "system", "content": make_system(widen)}
            base_messages[0] = messages[0]

    for round_no in range(cfg.max_repairs + 1):
        try:
            raw_sql = await generate_sql(backend, messages)
        except CannotAnswer:
            if round_no == 0:
                raise
            break  # a repair round gave up: fall back to what we already have
        last_sql = raw_sql
        try:
            candidate = await run_once(raw_sql)
        except ValidationError as exc:
            last_kind, last_error = "rejected", str(exc)
            attempts.append(Attempt(raw_sql, last_error, "rejected"))
            feedback = _repair_message(last_error, schema.dialect)
            widen_if_unseen(last_error)
        except ExecutionError as exc:
            last_kind, last_error = "execution_error", str(exc)
            attempts.append(Attempt(raw_sql, last_error, "execution_error"))
            feedback = _repair_message(last_error, schema.dialect)
            widen_if_unseen(last_error)
        else:
            problem = shape_problem(question, candidate["columns"], candidate["rows"])
            if problem is None:
                result = candidate
                break
            suspect = (candidate, problem)
            attempts.append(Attempt(candidate["sql"], problem, "suspect"))
            feedback = (
                f"That query ran, but: {problem}\n"
                f"Output only one corrected {_engine(schema.dialect)} SELECT statement."
            )
        messages += [
            {"role": "assistant", "content": raw_sql},
            {"role": "user", "content": feedback},
        ]

    warnings: list[str] = []
    if result is None and suspect is not None:
        result, problem = suspect  # best effort, flagged for human review
        warnings.append(problem)
    if result is None:
        raise PipelineError(last_kind, last_error, last_sql, attempts)

    attempts.append(Attempt(result["sql"], None, "ok" if result["rows"] else "empty"))

    # An empty result is not an error, but it is often a wrong literal. Retry once.
    if not result["rows"] and cfg.retry_on_empty and not warnings:
        retry_messages = [
            *messages,
            {"role": "assistant", "content": result["sql"]},
            {"role": "user", "content": _empty_message(schema.dialect)},
        ]
        try:
            retry_sql = await generate_sql(backend, retry_messages)
            retry = await run_once(retry_sql)
        except (CannotAnswer, ValidationError, ExecutionError):
            retry = None
        if retry and retry["rows"]:
            attempts.append(Attempt(retry["sql"], None, "ok"))
            result = retry

    confidence, low_confidence, selected_by = None, False, "greedy"
    if cfg.samples > 1:
        result, confidence, selected_by = await _consensus(
            result, base_messages, backend, run_once, cfg
        )
        low_confidence = confidence < cfg.min_agreement

    return PipelineResult(
        sql=result["sql"],
        columns=result["columns"],
        rows=result["rows"],
        truncated=result["truncated"],
        empty=not result["rows"],
        attempts=attempts,
        warnings=warnings,
        confidence=confidence,
        low_confidence=low_confidence,
        selected_by=selected_by,
        filtered_tables=_touched(result["sql"], policy.filters, schema.dialect) if policy else [],
    )


async def _consensus(primary: dict, base_messages, backend, run_once, cfg: PipelineConfig):
    """Self-consistency: sample extra answers, group them by result set, return the majority.

    Disagreement between independent samples is evidence the model is guessing. Samples
    that fail validation or execution count against agreement.
    """

    async def sample() -> dict | None:
        try:
            return await run_once(
                await generate_sql(backend, base_messages, temperature=cfg.sample_temperature)
            )
        except (CannotAnswer, ValidationError, ExecutionError):
            return None

    extra = await asyncio.gather(*(sample() for _ in range(cfg.samples - 1)))
    groups: dict[tuple, list[dict]] = {signature(primary["rows"]): [primary]}
    for r in extra:
        if r is not None:
            groups.setdefault(signature(r["rows"]), []).append(r)
    primary_sig = signature(primary["rows"])
    best_sig = max(groups, key=lambda k: (len(groups[k]), k == primary_sig))
    confidence = len(groups[best_sig]) / cfg.samples
    if best_sig == primary_sig:
        return primary, confidence, "greedy"
    return groups[best_sig][0], confidence, "majority"
