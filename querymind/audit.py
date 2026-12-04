"""Append-only audit log, one JSON object per line."""

import json
from datetime import UTC, datetime
from pathlib import Path

from querymind.config import settings


def log_event(
    user: str,
    role: str,
    question: str,
    sql: str | None,
    status: str,
    detail: str = "",
    attempts: int = 1,
) -> None:
    path = Path(settings.audit_log)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "ts": datetime.now(UTC).isoformat(timespec="seconds"),
        "user": user,
        "role": role,
        "question": question,
        "sql": sql,
        "status": status,
        "detail": detail,
        "attempts": attempts,
    }
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
