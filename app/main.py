from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.audit import log_event
from app.auth import User, get_current_user
from app.config import settings
from app.db import ExecutionError, execute_readonly, get_schema_ddl
from app.llm import CannotAnswer, question_to_sql
from app.validator import ValidationError, validate_sql

app = FastAPI(title="Secure Text-to-SQL Assistant")

STATIC_DIR = Path(__file__).parent / "static"


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500)


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/me")
def me(user: User = Depends(get_current_user)):
    return {"user": user.name, "role": user.role, "tables": sorted(user.tables)}


@app.post("/ask")
def ask(body: AskRequest, user: User = Depends(get_current_user)):
    sql = None
    try:
        # 1. The model only sees the schema of the tables this role may query.
        schema = get_schema_ddl(settings.db_path, set(user.tables))
        sql = question_to_sql(body.question, schema)

        # 2. The generated SQL is validated before anything touches the database.
        sql = validate_sql(sql, set(user.tables))

        # 3. Execution on a read-only, authorizer-guarded connection.
        result = execute_readonly(sql, set(user.tables))

    except CannotAnswer as exc:
        log_event(user.name, user.role, body.question, sql, "cannot_answer", str(exc))
        raise HTTPException(status_code=422, detail=str(exc))
    except ValidationError as exc:
        log_event(user.name, user.role, body.question, sql, "rejected", str(exc))
        raise HTTPException(status_code=403, detail=f"Query rejected: {exc}")
    except ExecutionError as exc:
        log_event(user.name, user.role, body.question, sql, "execution_error", str(exc))
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        log_event(user.name, user.role, body.question, sql, "error", str(exc))
        raise HTTPException(status_code=502, detail="The language model is unavailable. Is Ollama running?")

    log_event(user.name, user.role, body.question, sql, "ok", f"{len(result['rows'])} rows")
    return {"sql": sql, **result}
