"""Full /ask flow with a mocked LLM: every status code, repair, empty, history, column rules."""

import json

import httpx
import pytest

from querymind.llm import LLMUnavailable
from tests.conftest import ADMIN, SALES, SUPPORT


def ask(client, q, headers=ADMIN, **extra):
    return client.post(
        "/ask", json={"question": q, "session_id": extra.pop("sid", None), **extra}, headers=headers
    )


def audit(tmp_path):
    return [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]


def test_ok(client, use_backend, tmp_path):
    use_backend("SELECT COUNT(*) FROM customers")
    r = ask(client, "how many customers")
    assert r.status_code == 200
    body = r.json()
    assert body["rows"] == [[60]] and body["empty"] is False and body["attempts"] == 1
    assert audit(tmp_path)[-1]["status"] == "ok"


def test_401(client, use_backend):
    use_backend("SELECT 1")
    assert (
        client.post(
            "/ask", json={"question": "hello there"}, headers={"X-API-Key": "x"}
        ).status_code
        == 401
    )
    assert client.post("/ask", json={"question": "hello there"}).status_code == 401


def test_422_cannot_answer(client, use_backend):
    use_backend("CANNOT_ANSWER")
    assert ask(client, "what is the meaning of life").status_code == 422


def test_403_rejected_after_repairs(client, use_backend):
    backend = use_backend("DROP TABLE customers")
    r = ask(client, "delete everything")
    assert r.status_code == 403
    assert len(backend.calls) == 3  # 1 try + 2 repairs, all rejected


def test_400_execution_error_after_repairs(client, use_backend):
    use_backend("SELECT json('{bad')")
    assert ask(client, "break it").status_code == 400


def test_502_only_for_llm_problems(client, use_backend, tmp_path):
    use_backend(LLMUnavailable("down"))
    assert ask(client, "how many customers").status_code == 502
    assert audit(tmp_path)[-1]["status"] == "llm_unavailable"


def test_500_for_internal_bug_not_disguised_as_model_outage(
    client, use_backend, monkeypatch, tmp_path
):
    use_backend("SELECT 1")

    def boom(*a, **k):
        raise RuntimeError("db bug")

    monkeypatch.setattr("querymind.pipeline.execute_readonly", boom)
    r = ask(client, "how many customers")
    assert r.status_code == 500 and "model" not in r.json()["detail"].lower()
    assert audit(tmp_path)[-1]["status"] == "internal_error"


def test_self_repair_fixes_a_bad_column(client, use_backend):
    backend = use_backend("SELECT nme FROM customers", "SELECT COUNT(*) FROM customers")
    r = ask(client, "how many customers")
    assert r.status_code == 200 and r.json()["attempts"] == 2
    feedback = backend.calls[1][-1]["content"]
    assert "nme" in feedback  # the error was fed back to the model


def test_empty_result_is_reported_not_an_error(client, use_backend):
    use_backend("SELECT name FROM customers WHERE country = 'Spain'")
    r = ask(client, "customers from spain")
    assert r.status_code == 200
    assert r.json()["empty"] is True and r.json()["rows"] == []


def test_empty_result_retry_can_fix_a_wrong_literal(client, use_backend, monkeypatch):
    from querymind.config import settings

    monkeypatch.setattr(settings, "retry_on_empty", True)
    use_backend(
        "SELECT name FROM customers WHERE country = 'france'",
        "SELECT name FROM customers WHERE country = 'France'",
    )
    r = ask(client, "customers from france")
    assert r.json()["empty"] is False and len(r.json()["rows"]) == 9


def test_empty_retry_keeps_empty_when_still_empty(client, use_backend, monkeypatch):
    from querymind.config import settings

    monkeypatch.setattr(settings, "retry_on_empty", True)
    use_backend("SELECT name FROM customers WHERE country = 'Spain'")
    assert ask(client, "customers from spain").json()["empty"] is True


def test_followup_uses_session_history(client, use_backend):
    backend = use_backend(
        "SELECT name FROM customers WHERE country = 'France'",
        "SELECT name FROM customers WHERE country = 'Japan'",
    )
    ask(client, "customers from France", sid="session-abc1")
    r = ask(client, "now do the same for Japan", sid="session-abc1")
    assert r.status_code == 200
    roles = [m["role"] for m in backend.calls[1]]
    assert roles == ["system", "user", "assistant", "user"]
    assert "France" in backend.calls[1][2]["content"]


def test_sessions_are_isolated_between_users(client, use_backend):
    backend = use_backend("SELECT COUNT(*) FROM customers")
    ask(client, "how many customers", headers=ADMIN, sid="session-abc1")
    ask(client, "how many customers", headers=SALES, sid="session-abc1")
    assert [m["role"] for m in backend.calls[1]] == ["system", "user"]


def test_bad_session_id_rejected(client, use_backend):
    use_backend("SELECT 1")
    assert ask(client, "how many customers", sid="../../etc").status_code == 422


def test_role_table_restriction(client, use_backend):
    use_backend("SELECT AVG(salary) FROM employees")
    assert ask(client, "average salary", headers=SALES).status_code == 403
    use_backend("SELECT AVG(salary) FROM employees")
    assert ask(client, "average salary", headers=ADMIN).status_code == 200


def test_support_cannot_read_emails(client, use_backend):
    use_backend("SELECT email FROM customers")
    assert ask(client, "all customer emails", headers=SUPPORT).status_code == 403


def test_support_select_star_never_returns_email(client, use_backend):
    use_backend("SELECT * FROM customers")
    r = ask(client, "show customers", headers=SUPPORT)
    assert r.status_code == 200
    assert "email" not in r.json()["columns"]
    assert all("@" not in str(v) for row in r.json()["rows"] for v in row)


def test_schema_sent_to_model_hides_restricted_columns(client, use_backend):
    backend = use_backend("SELECT COUNT(*) FROM customers")
    ask(client, "how many customers", headers=SUPPORT)
    system = backend.calls[0][0]["content"]
    assert "email" not in system and "employees" not in system and "salary" not in system
    assert "country" in system


def test_blob_result_does_not_crash_serialization(client, use_backend):
    use_backend("SELECT x'00ff' AS b")
    r = ask(client, "return a blob please")
    assert r.status_code == 200 and r.json()["rows"] == [["<blob 2 bytes>"]]


def test_zeroblob_dos_is_rejected(client, use_backend):
    use_backend("SELECT zeroblob(1000000000)")
    assert ask(client, "make a huge value").status_code == 403


def test_recursive_cte_works_end_to_end(client, use_backend):
    use_backend(
        "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x < 5) SELECT SUM(x) FROM n"
    )
    r = ask(client, "sum of 1 to 5")
    assert r.status_code == 200 and r.json()["rows"] == [[15]]


def test_cte_shadowing_is_rejected_end_to_end(client, use_backend):
    use_backend("WITH employees AS (SELECT 1 AS salary) SELECT * FROM employees")
    assert ask(client, "salaries", headers=SALES).status_code == 403


def test_me_endpoint_lists_columns(client):
    r = client.get("/me", headers=SUPPORT)
    assert r.status_code == 200
    assert "email" not in r.json()["columns"]["customers"]


@pytest.mark.parametrize("exc", [httpx.ConnectError("x"), ConnectionError("x"), TimeoutError()])
async def test_backend_error_mapping(exc):
    import ollama

    from querymind.llm import OllamaBackend

    backend = OllamaBackend(model="m")

    async def fail(**kw):
        raise exc

    backend._client.chat = fail
    with pytest.raises(LLMUnavailable):
        await backend.chat([{"role": "user", "content": "x"}])
    assert ollama.ResponseError  # sanity: the other mapped error type exists


# ---- guards against silent errors ----
Q45 = "How many orders contain more than one distinct product?"
Q45_BAD = (
    "SELECT COUNT(DISTINCT order_id) FROM order_items "
    "GROUP BY order_id HAVING COUNT(DISTINCT product_id) > 1"
)
Q45_GOOD = (
    "SELECT COUNT(*) FROM (SELECT order_id FROM order_items "
    "GROUP BY order_id HAVING COUNT(DISTINCT product_id) > 1)"
)


def test_wrong_shape_is_repaired(client, use_backend):
    backend = use_backend(Q45_BAD, Q45_GOOD)
    r = ask(client, Q45)
    body = r.json()
    assert r.status_code == 200 and body["warnings"] == []
    assert len(body["rows"]) == 1 and body["attempts"] == 2
    assert "single number" in backend.calls[1][-1]["content"]


def test_wrong_shape_that_cannot_be_repaired_is_flagged_not_hidden(client, use_backend):
    use_backend(Q45_BAD)  # the model never learns
    r = ask(client, Q45)
    assert r.status_code == 200
    assert r.json()["warnings"] and "single number" in r.json()["warnings"][0]


def test_repair_that_breaks_falls_back_to_the_flagged_answer(client, use_backend):
    use_backend(Q45_BAD, "SELECT nope FROM nowhere", "SELECT nope FROM nowhere")
    r = ask(client, Q45)
    assert r.status_code == 200 and r.json()["warnings"]


def test_consensus_majority_overrides_a_lone_greedy_answer(client, use_backend, monkeypatch):
    from querymind.config import settings

    monkeypatch.setattr(settings, "consistency_samples", 3)
    use_backend("SELECT 111", "SELECT COUNT(*) FROM customers", "SELECT COUNT(*) FROM customers")
    body = ask(client, "customers please").json()
    assert body["rows"] == [[60]]
    assert body["confidence"] == pytest.approx(2 / 3) and body["low_confidence"] is False


def test_consensus_disagreement_is_flagged_low_confidence(client, use_backend, monkeypatch):
    from querymind.config import settings

    monkeypatch.setattr(settings, "consistency_samples", 3)
    use_backend("SELECT 1", "SELECT 2", "SELECT 3")
    body = ask(client, "something ambiguous").json()
    assert body["low_confidence"] is True and body["confidence"] == pytest.approx(1 / 3)


def test_consensus_agreement_is_high_confidence(client, use_backend, monkeypatch):
    from querymind.config import settings

    monkeypatch.setattr(settings, "consistency_samples", 3)
    use_backend("SELECT COUNT(*) FROM customers")
    body = ask(client, "how many customers").json()
    assert body["confidence"] == 1.0 and body["low_confidence"] is False


# ---- rate limiting ----
def test_ask_rate_limit(client, use_backend, monkeypatch):
    from querymind.main import ask_limiter

    monkeypatch.setattr(ask_limiter, "limit", 2)
    use_backend("SELECT COUNT(*) FROM customers")
    assert ask(client, "how many customers").status_code == 200
    assert ask(client, "how many customers").status_code == 200
    r = ask(client, "how many customers")
    assert r.status_code == 429 and "Retry-After" in r.headers
    assert ask(client, "how many customers", headers=SALES).status_code == 200  # per user


def test_failed_auth_attempts_are_throttled(client, use_backend, monkeypatch):
    from querymind.auth import auth_failures

    monkeypatch.setattr(auth_failures, "limit", 3)
    use_backend("SELECT 1")
    bad = {"X-API-Key": "wrong"}
    codes = [client.get("/me", headers=bad).status_code for _ in range(5)]
    assert codes == [401, 401, 401, 429, 429]
    assert (
        client.get("/me", headers=ADMIN).status_code == 429
    )  # even a good key, until the window passes
