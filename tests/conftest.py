import os
from pathlib import Path

os.environ["STATE_DB"] = ""  # tests use in-memory state; tests/test_state.py covers the durable one

import pytest
from fastapi.testclient import TestClient

from querymind.auth import auth_failures
from querymind.config import settings
from querymind.demo import create_demo_db
from querymind.main import app, ask_limiter, get_backend, sessions
from querymind.schema import load_schema, resolve_access

ROOT = Path(__file__).resolve().parents[1]


class ScriptedBackend:
    """Fake LLM: returns canned replies in order (an Exception instance is raised)."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls: list[list[dict]] = []

    async def chat(self, messages, temperature=0.0):
        self.calls.append(messages)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture(scope="session")
def demo_db(tmp_path_factory):
    return str(create_demo_db(tmp_path_factory.mktemp("db") / "demo.db"))


@pytest.fixture()
def schema(demo_db):
    return load_schema(demo_db)


@pytest.fixture()
def admin(schema):
    return resolve_access({t: None for t in schema.tables}, schema)


@pytest.fixture()
def support(schema):
    spec = {"customers": frozenset({"id", "name", "country", "created_at"}), "orders": None}
    return resolve_access(spec, schema)


@pytest.fixture(autouse=True)
def _settings(monkeypatch, demo_db, tmp_path):
    monkeypatch.setattr(settings, "db_path", demo_db)
    monkeypatch.setattr(settings, "access_config", str(ROOT / "config/access.yaml"))
    monkeypatch.setattr(settings, "schema_notes", str(ROOT / "config/schema_notes.yaml"))
    monkeypatch.setattr(settings, "audit_log", str(tmp_path / "audit.jsonl"))
    monkeypatch.setattr(settings, "retry_on_empty", False)
    sessions.clear_all()
    ask_limiter.clear()
    auth_failures.clear()


@pytest.fixture()
def client():
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture()
def use_backend(client):
    def _use(*replies):
        backend = ScriptedBackend(*replies)
        app.dependency_overrides[get_backend] = lambda: backend
        return backend

    return _use


ADMIN = {"X-API-Key": "demo-admin-key"}
SALES = {"X-API-Key": "demo-sales-key"}
SUPPORT = {"X-API-Key": "demo-support-key"}
