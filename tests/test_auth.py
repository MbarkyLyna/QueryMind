import hashlib
from pathlib import Path

import pytest

from querymind.auth import authenticate, load_config, parse_config
from querymind.config import settings


def sha(k):
    return hashlib.sha256(k.encode()).hexdigest()


CFG = {
    "roles": {"r": {"tables": {"customers": ["id", "name"], "orders": "*"}}},
    "users": {"u": {"api_key_sha256": sha("secret"), "role": "r"}},
}


def test_authenticate_hashed_key():
    user = authenticate("secret", parse_config(CFG))
    assert user.name == "u"
    assert user.spec["customers"] == frozenset({"id", "name"})
    assert user.spec["orders"] is None


def test_wrong_and_empty_key_rejected():
    cfg = parse_config(CFG)
    assert authenticate("nope", cfg) is None
    assert authenticate("", cfg) is None


def test_plaintext_keys_are_refused():
    bad = {"roles": CFG["roles"], "users": {"u": {"api_key": "secret", "role": "r"}}}
    with pytest.raises(ValueError, match="api_key_sha256"):
        parse_config(bad)


def test_shipped_config_has_no_plaintext_keys():
    text = Path(settings.access_config).read_text(encoding="utf-8")
    assert "demo-admin-key" not in text.replace("# demo-admin-key", "")


def test_config_is_loaded_once():
    assert load_config(settings.access_config) is load_config(settings.access_config)
