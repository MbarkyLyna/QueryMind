"""Guards against test-set contamination: few-shot examples must not resemble gold questions."""

import re

import pytest

from querymind.datasets import DATASETS
from querymind.db import execute_readonly
from querymind.evaluation.runner import load_questions
from querymind.schema import load_notes, load_schema, resolve_access
from querymind.validator import ValidationError, validate_sql


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _norm_sql(sql: str) -> str:
    return re.sub(r"\s+", " ", sql.lower()).strip().rstrip(";")


def _examples():
    for ds in DATASETS.values():
        for e in load_notes(ds.notes_path).get("few_shot", []):
            yield pytest.param(
                ds.name, e["question"], e["sql"], id=f"{ds.name}:{e['question'][:30]}"
            )


def test_every_dataset_has_few_shot_examples():
    for ds in DATASETS.values():
        assert len(load_notes(ds.notes_path).get("few_shot", [])) >= 4, ds.name


@pytest.mark.parametrize(("name", "question", "sql"), _examples())
def test_few_shot_is_not_a_gold_question(name, question, sql):
    for gold in load_questions(DATASETS[name].questions_path):
        a, b = _tokens(question), _tokens(gold["question"])
        assert len(a & b) / len(a | b) < 0.4, f"{question!r} too close to {gold['id']}"
        assert _norm_sql(sql) != _norm_sql(gold["gold_sql"]), f"same SQL as {gold['id']}"


@pytest.mark.parametrize(("name", "question", "sql"), _examples())
def test_few_shot_examples_are_valid_and_run(name, question, sql, demo_db):
    db = demo_db if name == "demo" else DATASETS[name].db_path
    schema = load_schema(db)
    access = resolve_access({t: None for t in schema.tables}, schema)
    safe = validate_sql(sql, access, schema)
    assert execute_readonly(safe, access, db)["rows"]


def _roles():
    import yaml

    from querymind.auth import parse_config

    for ds in DATASETS.values():
        cfg = parse_config(yaml.safe_load(open(ds.access_path, encoding="utf-8")))  # noqa: SIM115
        seen = set()
        for _, _, _, user in cfg.users:
            if user.role not in seen:
                seen.add(user.role)
                yield pytest.param(ds.name, user, id=f"{ds.name}:{user.role}")


@pytest.mark.parametrize(("name", "user"), _roles())
@pytest.mark.parametrize("version", ["v1", "v2"])
def test_prompt_never_mentions_a_table_or_column_the_role_cannot_see(name, user, version, demo_db):
    """For every role, nothing outside its visible schema appears in the prompt text."""
    from querymind.prompts import build_context

    ds = DATASETS[name]
    db = demo_db if name == "demo" else ds.db_path
    schema = load_schema(db)
    access = resolve_access(user.spec, schema)

    def example_ok(sql):  # the same filter the pipeline applies
        try:
            validate_sql(sql, access, schema)
            return True
        except ValidationError:
            return False

    ctx = build_context(version, schema, access, ds.notes_path, example_ok)
    # Schema section (tables, columns, notes, rules) plus the SQL of the examples shown. The
    # English wording of an example question may use a word such as "customer" that merely
    # equals a hidden table name; its SQL is validator-checked and cannot reference one.
    sql_lines = [ln for ln in ctx.examples_text.splitlines() if ln.startswith("SQL:")]
    text = (ctx.schema_text + "\n" + "\n".join(sql_lines)).lower()

    hidden_tables = set(schema.tables) - set(access)
    hidden_columns = {c.name for t, cols in schema.tables.items() if t in access for c in cols} - {
        c for cs in access.values() for c in cs
    }
    for word in sorted(hidden_tables | hidden_columns):
        assert not re.search(rf"\b{re.escape(word)}\b", text), (
            f"{version}/{user.role} leaks {word!r}"
        )
