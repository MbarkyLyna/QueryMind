"""API key authentication and role-based table access."""
import secrets
from dataclasses import dataclass

import yaml
from fastapi import Header, HTTPException

from app.config import settings


@dataclass(frozen=True)
class User:
    name: str
    role: str
    tables: frozenset


def _load_config() -> dict:
    with open(settings.access_config, encoding="utf-8") as f:
        return yaml.safe_load(f)


def get_current_user(x_api_key: str = Header(default="")) -> User:
    config = _load_config()
    for name, info in config["users"].items():
        if secrets.compare_digest(str(info["api_key"]), x_api_key):
            role = info["role"]
            tables = frozenset(t.lower() for t in config["roles"][role]["tables"])
            return User(name=name, role=role, tables=tables)
    raise HTTPException(status_code=401, detail="Invalid or missing API key.")
