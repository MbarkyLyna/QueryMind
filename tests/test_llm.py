import pytest

from querymind.llm import CannotAnswer, extract_sql, generate_sql
from tests.conftest import ScriptedBackend


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("SELECT 1;", "SELECT 1"),
        ("```sql\nSELECT 1;\n```", "SELECT 1"),
        ("Here is the query:\nSELECT a FROM t;", "SELECT a FROM t"),
        ("```\nWITH x AS (SELECT 1) SELECT * FROM x\n```", "WITH x AS (SELECT 1) SELECT * FROM x"),
        ("cannot_answer", "CANNOT_ANSWER"),
    ],
)
def test_extract_sql(raw, expected):
    assert extract_sql(raw) == expected


async def test_cannot_answer_raises():
    with pytest.raises(CannotAnswer):
        await generate_sql(ScriptedBackend("CANNOT_ANSWER"), [])
