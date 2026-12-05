"""API key authentication (hashed keys, hot-reloaded config), key rotation and role access.

A user may hold several keys at once, each with an optional validity window, so a key can be
rotated without downtime and without a restart:

    users:
      alice:
        role: admin
        keys:
          - {sha256: "<old>", label: "2026-06", expires: "2027-01-15"}   # still works until then
          - {sha256: "<new>", label: "2027-01", not_before: "2027-01-01"}
          - {sha256: "<lost>", revoked: true}
        attrs: {region: EU}          # values for :name in the role's row filters

The legacy single `api_key_sha256: "<hash>"` form still works. The file is re-read when it
changes on disk; if a new version is broken the last good one stays in force and `/health`
reports it, so a typo cannot lock everybody out.
"""

import hashlib
import hmac
import ipaddress
import logging
import pathlib
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from typing import Any

import yaml
from fastapi import Header, HTTPException, Request

from querymind.config import settings
from querymind.ratelimit import make_limiter
from querymind.rowsecurity import RowPolicy, attr_settings, bind_params, check_predicate

log = logging.getLogger("querymind.auth")

auth_failures = make_limiter("auth", settings.auth_fail_limit)

# The keys printed in the README. They are public, so a production deployment must refuse them.
DEMO_KEY_HASHES = frozenset(
    hashlib.sha256(k.encode()).hexdigest()
    for k in ("demo-admin-key", "demo-sales-key", "demo-support-key")
)


@dataclass(frozen=True)
class User:
    name: str
    role: str
    spec: dict[str, frozenset[str] | None]  # table -> allowed columns (None = all)
    filters: dict[str, str] = field(default_factory=dict)  # table -> bound row predicate
    attrs: dict[str, Any] = field(default_factory=dict)

    @property
    def tables(self) -> frozenset[str]:
        return frozenset(self.spec)

    @property
    def policy(self) -> RowPolicy:
        return RowPolicy(dict(self.filters), attr_settings(self.attrs) if self.filters else {})


@dataclass(frozen=True)
class KeyInfo:
    label: str = ""
    not_before: datetime | None = None
    expires: datetime | None = None
    revoked: bool = False

    def valid_at(self, now: datetime) -> bool:
        if self.revoked:
            return False
        if self.not_before and now < self.not_before:
            return False
        return not (self.expires and now >= self.expires)


@dataclass(frozen=True)
class AccessConfig:
    users: tuple[tuple[str, bytes, KeyInfo, User], ...]  # (name, key hash, key info, user)
    where: dict[str, dict[str, str]] = field(default_factory=dict)  # role -> table -> template


def _moment(raw: Any) -> datetime | None:
    if raw in (None, ""):
        return None
    if isinstance(raw, datetime):
        dt = raw
    elif isinstance(raw, date):
        dt = datetime(raw.year, raw.month, raw.day)
    else:
        dt = datetime.fromisoformat(str(raw))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _parse_tables(raw: Any) -> tuple[dict[str, frozenset[str] | None], dict[str, str]]:
    """-> (table -> columns, table -> row-filter template)."""
    if isinstance(raw, list):  # legacy format: plain list of tables
        return {str(t).lower(): None for t in raw}, {}
    spec: dict[str, frozenset[str] | None] = {}
    where: dict[str, str] = {}
    for table, rule in raw.items():
        name = str(table).lower()
        cols = rule
        if isinstance(rule, dict):
            unknown = set(rule) - {"columns", "where"}
            if unknown:
                raise ValueError(f"Unknown keys {sorted(unknown)} in rule for table '{table}'.")
            cols = rule.get("columns", "*")
            if rule.get("where"):
                where[name] = str(rule["where"]).strip()
                check_predicate(where[name], name)
        if cols in ("*", None):
            spec[name] = None
        elif isinstance(cols, list):
            spec[name] = frozenset(str(c).lower() for c in cols)
        else:
            raise ValueError(f"Invalid column rule for table '{table}': {cols!r}")
    return spec, where


def _parse_keys(name: str, info: dict) -> list[tuple[bytes, KeyInfo]]:
    entries = []
    if "api_key_sha256" in info:
        entries.append({"sha256": info["api_key_sha256"]})
    entries += info.get("keys") or []
    if not entries:
        raise ValueError(f"User '{name}' needs api_key_sha256 (see scripts/hash_key.py).")
    out = []
    for e in entries:
        if not isinstance(e, dict) or "sha256" not in e:
            raise ValueError(f"User '{name}': every key needs a 'sha256' field.")
        digest = bytes.fromhex(str(e["sha256"]))
        if len(digest) != 32:
            raise ValueError(f"User '{name}': sha256 must be 64 hex characters.")
        out.append(
            (
                digest,
                KeyInfo(
                    str(e.get("label", "")),
                    _moment(e.get("not_before")),
                    _moment(e.get("expires")),
                    bool(e.get("revoked", False)),
                ),
            )
        )
    return out


def parse_config(data: dict) -> AccessConfig:
    role_specs, role_where = {}, {}
    for role, body in data["roles"].items():
        role_specs[role], role_where[role] = _parse_tables(body["tables"])
    users = []
    for name, info in data["users"].items():
        role = info["role"]
        attrs = dict(info.get("attrs") or {})
        filters = {t: bind_params(tpl, attrs) for t, tpl in role_where[role].items()}
        attr_settings(attrs)  # validates attribute names and value types
        user = User(name, role, role_specs[role], filters, attrs)
        users += [(name, digest, key, user) for digest, key in _parse_keys(name, info)]
    return AccessConfig(tuple(users), role_where)


RECHECK_SECONDS = 1.0  # how often the file's content is re-read
_cache: dict[str, tuple[bytes, float, AccessConfig]] = {}  # path -> (content hash, checked, cfg)
_stale: dict[str, str] = {}
_lock = threading.Lock()


def load_config(path: str) -> AccessConfig:
    """Parsed access file, reloaded when its content changes (checked at most once a second).
    A broken edit keeps the last good config. Content is hashed, not timestamped: file times
    are coarse on some systems and an edit that keeps the file size would be missed."""
    now = time.monotonic()
    with _lock:
        cached = _cache.get(path)
        if cached and now - cached[1] < RECHECK_SECONDS:
            return cached[2]
        raw = pathlib.Path(path).read_bytes()
        digest = hashlib.sha256(raw).digest()
        if cached and cached[0] == digest:
            _cache[path] = (digest, now, cached[2])
            return cached[2]
        try:
            cfg = parse_config(yaml.safe_load(raw.decode("utf-8")))
        except Exception as exc:
            if cached:
                _stale[path] = f"{type(exc).__name__}: {exc}"
                log.error("Access config %s is invalid, keeping the previous one: %s", path, exc)
                _cache[path] = (digest, now, cached[2])  # do not re-parse (and re-log) each time
                return cached[2]
            raise
        _stale.pop(path, None)
        _cache[path] = (digest, now, cfg)
        return cfg


def config_problem(path: str) -> str | None:
    """None if the running config is the one on disk, else why the on-disk one was refused."""
    return _stale.get(path)


def authenticate(api_key: str, config: AccessConfig, now: datetime | None = None) -> User | None:
    now = now or datetime.now(UTC)
    digest = hashlib.sha256(api_key.encode()).digest()
    found = None
    for _, key_hash, key, user in config.users:  # no early exit: constant work per request
        if hmac.compare_digest(key_hash, digest) and key.valid_at(now):
            found = user
    return found


def expiring_keys(config: AccessConfig, within_days: int = 14, now: datetime | None = None):
    """(user, label, expires) for keys that will stop working soon: log these at startup."""
    now = now or datetime.now(UTC)
    limit = now + timedelta(days=within_days)
    return [
        (name, key.label, key.expires)
        for name, _, key, _ in config.users
        if key.expires and not key.revoked and now <= key.expires <= limit
    ]


def demo_keys_in_use(config: AccessConfig) -> list[str]:
    return sorted(
        {n for n, h, key, _ in config.users if h.hex() in DEMO_KEY_HASHES and not key.revoked}
    )


def startup_checks(path: str | None = None) -> None:
    """Refuse to run production with the public demo keys; warn about keys about to expire."""
    cfg = load_config(path or settings.access_config)
    if names := demo_keys_in_use(cfg):
        msg = f"The public demo API keys are active for: {', '.join(names)}."
        if settings.env == "production":
            raise RuntimeError(
                msg + " Generate keys with `python scripts/new_key.py` and replace them."
            )
        log.warning("%s Fine for a demo, never for real data.", msg)
    for name, label, expires in expiring_keys(cfg):
        log.warning("API key '%s' of %s expires %s.", label or "(unlabelled)", name, expires)


@lru_cache(maxsize=8)
def _networks(spec: str):
    return tuple(
        ipaddress.ip_network(p.strip(), strict=False) for p in spec.split(",") if p.strip()
    )


def _trusted(addr: str, nets) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return any(ip in n for n in nets)


def client_ip(request: Request) -> str:
    """The caller's address. X-Forwarded-For is honoured only when the direct peer is a trusted
    proxy (TRUSTED_PROXIES); otherwise any client could pick its own address. Behind a proxy
    without this, every request would share the proxy's address and ten wrong keys from one
    attacker would lock out everybody."""
    peer = request.client.host if request.client else "unknown"
    nets = _networks(settings.trusted_proxies)
    if not nets or not _trusted(peer, nets):
        return peer
    hops = [h.strip() for h in request.headers.get("x-forwarded-for", "").split(",") if h.strip()]
    for hop in reversed(hops):  # the right-most address not added by a trusted proxy
        if not _trusted(hop, nets):
            return hop
    return hops[0] if hops else peer


def get_current_user(request: Request, x_api_key: str = Header(default="")) -> User:
    ip = client_ip(request)
    if wait := auth_failures.retry_after(ip):
        raise HTTPException(
            status_code=429, detail="Too many failed attempts.", headers={"Retry-After": str(wait)}
        )
    user = authenticate(x_api_key, load_config(settings.access_config))
    if user is None:
        auth_failures.record(ip)
        raise HTTPException(status_code=401, detail="Invalid or missing API key.")
    return user
