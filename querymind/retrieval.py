"""Schema retrieval: when the role's visible schema does not fit the prompt, show the relevant part.

Small schemas (the demo database, Chinook) are shown whole, exactly as before, so nothing that was
measured changes. When the rendered schema would exceed `SCHEMA_PROMPT_BUDGET_CHARS`, the tables
are ranked against the question and its conversation (BM25 over table and column names split at
snake_case and CamelCase, notes, and value hints), then completed so that joins stay possible:

  - tables a chosen table points to through a foreign key (its parents)
  - bridge tables that point to two chosen tables (PlaylistTrack between Playlist and Track)
  - every table the conversation's earlier queries already used (follow-ups: "now only France")

Retrieval only trims what the *prompt* shows. The validator and the database still check against
the role's full access, so a table the model asks for but was not shown is judged on the rules,
and the pipeline widens the selection and retries when the model asks for one.
"""

import math
import re
from collections import Counter
from collections.abc import Sequence

from querymind.schema import Access, DbSchema, _lower_keys, load_notes, render_schema

_STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "how",
        "in",
        "is",
        "it",
        "many",
        "me",
        "of",
        "on",
        "or",
        "per",
        "show",
        "than",
        "that",
        "the",
        "their",
        "there",
        "these",
        "this",
        "to",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "whose",
        "with",
        "list",
        "give",
        "get",
        "all",
        "each",
        "every",
        "any",
        "number",
        "total",
    ]
)
_CAMEL = re.compile(r"([a-z0-9])([A-Z])")
_WORD = re.compile(r"[a-z0-9]+")
K1, B = 1.5, 0.75
NAME_BONUS = 3.0  # added, scaled by the share of the table's name words found in the question


def tokens(text: str) -> list[str]:
    """Lower-case word stems; `OrderItems` and `order_items` both give [order, item]."""
    out = []
    for w in _WORD.findall(_CAMEL.sub(r"\1 \2", str(text)).lower()):
        if w in _STOP or len(w) < 2:
            continue
        if w.endswith("ies") and len(w) > 4:
            w = w[:-3] + "y"
        elif w.endswith("s") and not w.endswith("ss") and len(w) > 3:
            w = w[:-1]
        out.append(w)
    return out


def _documents(schema: DbSchema, access: Access, notes_path: str | None) -> dict[str, Counter]:
    notes = _lower_keys(load_notes(notes_path)) if notes_path else {}
    docs: dict[str, Counter] = {}
    for table, allowed in access.items():
        bag: Counter = Counter()
        for tok in tokens(table):
            bag[tok] += 4
        for tok in tokens((notes.get("tables") or {}).get(table, "")):
            bag[tok] += 1
        col_notes = (notes.get("columns") or {}).get(table) or {}
        for col in schema.tables[table]:
            if col.name not in allowed:
                continue
            for tok in tokens(col.name):
                bag[tok] += 2
            for tok in tokens(col_notes.get(col.name, "")):
                bag[tok] += 1
            for value in schema.samples.get((table, col.name), ()):
                for tok in tokens(value):
                    bag[tok] += 1
            if col.fk:
                for tok in tokens(col.fk.split(".")[0]):
                    bag[tok] += 1
        docs[table] = bag
    return docs


def rank_tables(
    question: str,
    history: Sequence[tuple[str, str]],
    schema: DbSchema,
    access: Access,
    notes_path: str | None,
) -> list[tuple[str, float]]:
    """Tables ordered by relevance to the question (and, at half weight, the earlier ones)."""
    docs = _documents(schema, access, notes_path)
    n = len(docs)
    avg = sum(sum(d.values()) for d in docs.values()) / max(n, 1)
    df: Counter = Counter()
    for bag in docs.values():
        df.update(bag.keys())
    query: Counter = Counter()
    for tok in tokens(question):
        query[tok] += 1.0
    for past_q, _ in history:
        for tok in tokens(past_q):
            query[tok] += 0.5
    scores = {}
    asked = set(query)
    for table, bag in docs.items():
        length = sum(bag.values())
        s = 0.0
        for tok, qw in query.items():
            tf = bag.get(tok, 0)
            if not tf:
                continue
            idf = math.log(1 + (n - df[tok] + 0.5) / (df[tok] + 0.5))
            s += qw * idf * tf * (K1 + 1) / (tf + K1 * (1 - B + B * length / max(avg, 1)))
        # A table named in full ("invoice") must outrank tables that only share a word with the
        # question ("invoice_archive"); BM25 alone favours the short, sparse ones.
        name = set(tokens(table))
        if name:
            s += NAME_BONUS * (len(name & asked) / len(name)) ** 2
        scores[table] = s
    return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))


def _fk_targets(schema: DbSchema, table: str, access: Access) -> set[str]:
    return {
        c.fk.split(".")[0].lower()
        for c in schema.tables[table]
        if c.fk and c.fk.split(".")[0].lower() in access
    }


def _complete(chosen: list[str], schema: DbSchema, access: Access, cap: int) -> list[str]:
    """Add parents and bridge tables so the chosen tables can still be joined."""
    out = list(chosen)
    for table in list(out):  # parents
        for parent in sorted(_fk_targets(schema, table, access)):
            if parent not in out and len(out) < cap:
                out.append(parent)
    for table in sorted(access):  # bridges
        if table in out or len(out) >= cap:
            continue
        if len(_fk_targets(schema, table, access) & set(out)) >= 2:
            out.append(table)
    return out


def _mentioned(history: Sequence[tuple[str, str]], access: Access) -> list[str]:
    text = " ".join(sql for _, sql in history).lower()
    return [t for t in sorted(access) if re.search(rf"\b{re.escape(t)}\b", text)]


def select_access(
    question: str,
    history: Sequence[tuple[str, str]],
    schema: DbSchema,
    access: Access,
    notes_path: str | None,
    budget: int,
    top: int,
    widen: int = 1,
    row_filtered: frozenset[str] = frozenset(),
) -> Access:
    """The part of `access` to show the model. The whole of it if it already fits `budget`."""

    def fits(a: Access) -> bool:
        return len(render_schema(schema, a, notes_path, True, row_filtered)) <= budget

    if fits(access):
        return access
    scored = rank_tables(question, history, schema, access, notes_path)
    ranked = [t for t, _ in scored]
    positive = [t for t, score in scored if score > 0]
    k = max(1, top * widen)
    chosen = _mentioned(history, access)
    for t in positive or sorted(access, key=lambda t: -len(_fk_targets(schema, t, access))):
        if t not in chosen and len(chosen) < k:
            chosen.append(t)
    if widen > 1:  # a retry: also show tables that merely rank next, relevant or not
        for t in ranked:
            if t not in chosen and len(chosen) < k:
                chosen.append(t)
    chosen = _complete(chosen, schema, access, cap=2 * k)
    # Still too long (very wide tables): drop the least relevant tables, never the history's.
    keep_first = set(_mentioned(history, access))
    order = {t: i for i, t in enumerate(ranked)}
    while len(chosen) > 1 and not fits({t: access[t] for t in chosen}):
        droppable = [t for t in chosen if t not in keep_first] or chosen[1:]
        chosen.remove(max(droppable, key=lambda t: order[t]))
    return {t: access[t] for t in sorted(chosen)}
