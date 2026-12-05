import logging
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from querymind.audit import log_event
from querymind.auth import User, config_problem, get_current_user, startup_checks
from querymind.config import settings
from querymind.explain import explain_sql
from querymind.llm import CannotAnswer, ChatBackend, LLMUnavailable, OllamaBackend
from querymind.pipeline import PipelineConfig, PipelineError, run_pipeline
from querymind.ratelimit import make_limiter
from querymind.schema import load_schema, resolve_access
from querymind.sessions import SESSION_ID, make_session_store

log = logging.getLogger("querymind")

app = FastAPI(title="QueryMind")
sessions = make_session_store(settings.session_turns)
ask_limiter = make_limiter("ask", settings.rate_limit_per_minute)
startup_checks()  # production refuses the public demo keys; development only warns

STATIC_DIR = Path(__file__).parent / "static"


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    session_id: str | None = Field(default=None, pattern=SESSION_ID.pattern)


def get_backend() -> ChatBackend:
    """Overridable in tests with app.dependency_overrides[get_backend]."""
    return OllamaBackend()


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
def health():
    problem = config_problem(settings.access_config)
    return {"status": "degraded" if problem else "ok", "access_config_error": problem}


@app.get("/me")
def me(user: User = Depends(get_current_user)):
    access = resolve_access(user.spec, load_schema(settings.db_path))
    return {
        "user": user.name,
        "role": user.role,
        "tables": sorted(access),
        "columns": {t: sorted(c) for t, c in sorted(access.items())},
        "row_filtered_tables": sorted(user.filters),
    }


@app.delete("/session/{session_id}")
def clear_session(session_id: str, user: User = Depends(get_current_user)):
    sessions.clear(user.name, session_id)
    return {"cleared": True}


@app.post("/ask")
async def ask(
    body: AskRequest,
    user: User = Depends(get_current_user),
    backend: ChatBackend = Depends(get_backend),
):
    if wait := ask_limiter.retry_after(user.name):
        raise HTTPException(
            status_code=429, detail="Rate limit exceeded.", headers={"Retry-After": str(wait)}
        )
    ask_limiter.record(user.name)
    sql = None
    attempts = 1
    try:
        access = resolve_access(user.spec, load_schema(settings.db_path))
        history = sessions.get(user.name, body.session_id)
        result = await run_pipeline(
            body.question,
            access,
            backend,
            PipelineConfig.from_settings(),
            history,
            user.role,
            user.policy,
        )
        sql, attempts = result.sql, len(result.attempts)

    except CannotAnswer as exc:
        log_event(user.name, user.role, body.question, sql, "cannot_answer", str(exc))
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PipelineError as exc:
        status = 403 if exc.kind == "rejected" else 400
        detail = f"Query rejected: {exc}" if status == 403 else str(exc)
        log_event(
            user.name, user.role, body.question, exc.sql, exc.kind, str(exc), len(exc.attempts)
        )
        raise HTTPException(status_code=status, detail=detail) from exc
    except LLMUnavailable as exc:
        log_event(user.name, user.role, body.question, sql, "llm_unavailable", str(exc))
        raise HTTPException(
            status_code=502,
            detail="The language model is unavailable. Is Ollama running and the model pulled?",
        ) from exc
    except Exception as exc:  # a real bug: never disguise it as a model outage
        log.exception("Unexpected error in /ask")
        log_event(user.name, user.role, body.question, sql, "internal_error", repr(exc))
        raise HTTPException(status_code=500, detail="Internal error.") from exc

    status = "empty" if result.empty else "ok"
    log_event(
        user.name, user.role, body.question, sql, status, f"{len(result.rows)} rows", attempts
    )
    sessions.add(user.name, body.session_id, body.question, result.sql)
    return {
        "sql": result.sql,
        "columns": result.columns,
        "rows": result.rows,
        "truncated": result.truncated,
        "empty": result.empty,
        "attempts": attempts,
        "warnings": result.warnings,
        "explanation": explain_sql(result.sql, load_schema(settings.db_path).dialect),
        "row_filtered_tables": result.filtered_tables,
        "confidence": result.confidence,
        "low_confidence": result.low_confidence,
        "message": "The query ran correctly but no rows matched." if result.empty else None,
    }
