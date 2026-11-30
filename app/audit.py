"""Append-only audit log, one JSON object per line."""
import json
from datetime import datetime, timezone
from pathlib import Path

from app.config import settings


def log_event(user: str, role: str, question: str, sql: str | None, status: str, detail: str = "") -> None:
    path = Path(settings.audit_log)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "user": user,
        "role": role,
        "question": question,
        "sql": sql,
        "status": status,
        "detail": detail,
    }
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
