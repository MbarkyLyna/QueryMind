"""Which database engine a target string refers to."""

import re

_PG = re.compile(r"^postgres(ql)?://", re.IGNORECASE)


def is_postgres(target: str) -> bool:
    return bool(_PG.match(target or ""))


def dialect_of(target: str) -> str:
    return "postgres" if is_postgres(target) else "sqlite"


def pg_role_name(role: str) -> str:
    """Database role that carries a QueryMind role's privileges, e.g. support -> qm_support."""
    return "qm_" + re.sub(r"[^a-z0-9_]", "_", role.lower())
