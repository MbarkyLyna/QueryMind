"""API key authentication (hashed keys, config loaded once) and role access."""

import hashlib
import hmac
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import yaml
from fastapi import Header, HTTPException, Request

from querymind.config import settings
from querymind.ratelimit import RateLimiter

auth_failures = RateLimiter(settings.auth_fail_limit)


@dataclass(frozen=True)
class User:
    name: str
    role: str
    spec: dict[str, frozenset[str] | None]  # table -> allowed columns (None = all)

    @property
    def tables(self) -> frozenset[str]:
        return frozenset(self.spec)


@dataclass(frozen=True)
class AccessConfig:
    users: tuple[tuple[str, bytes, User], ...]  # (name, key hash, user)


def _parse_tables(raw: Any) -> dict[str, frozenset[str] | None]:
    if isinstance(raw, list):  # legacy format: plain list of tables
        return {str(t).lower(): None for t in raw}
    spec: dict[str, frozenset[str] | None] = {}
    for table, cols in raw.items():
        if cols in ("*", None):
            spec[str(table).lower()] = None
        elif isinstance(cols, list):
            spec[str(table).lower()] = frozenset(str(c).lower() for c in cols)
        else:
            raise ValueError(f"Invalid column rule for table '{table}': {cols!r}")
    return spec


def parse_config(data: dict) -> AccessConfig:
    users = []
    for name, info in data["users"].items():
        if "api_key_sha256" not in info:
            raise ValueError(f"User '{name}' needs api_key_sha256 (see scripts/hash_key.py).")
        role = info["role"]
        user = User(name, role, _parse_tables(data["roles"][role]["tables"]))
        users.append((name, bytes.fromhex(str(info["api_key_sha256"])), user))
    return AccessConfig(tuple(users))


@lru_cache(maxsize=4)
def load_config(path: str) -> AccessConfig:
    with open(path, encoding="utf-8") as f:
        return parse_config(yaml.safe_load(f))


def authenticate(api_key: str, config: AccessConfig) -> User | None:
    digest = hashlib.sha256(api_key.encode()).digest()
    found = None
    for _, key_hash, user in config.users:  # no early exit: constant work per request
        if hmac.compare_digest(key_hash, digest):
            found = user
    return found


def get_current_user(request: Request, x_api_key: str = Header(default="")) -> User:
    ip = request.client.host if request.client else "unknown"
    if wait := auth_failures.retry_after(ip):
        raise HTTPException(
            status_code=429, detail="Too many failed attempts.", headers={"Retry-After": str(wait)}
        )
    user = authenticate(x_api_key, load_config(settings.access_config))
    if user is None:
        auth_failures.record(ip)
        raise HTTPException(status_code=401, detail="Invalid or missing API key.")
    return user
