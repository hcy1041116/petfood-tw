"""Measure natural-language search: is the sentence understood, are the results right.

1. parse: `evals/nl_search_gold.jsonl` lists questions with the conditions a person
   expects (a draft, still to be confirmed). Strict
   fields must match exactly, and a field the gold answer leaves out must stay empty,
   so an added condition counts as wrong ("不要加使用者沒說的條件"). Free terms
   (include_terms / exclude_terms) are checked only when the gold answer lists them,
   and only that the listed words are there.
2. results: every product returned is checked again in Python against the parsed
   conditions (ingredient groups with `ingredients.matches`, nutrient limits with the
   stored per-100 g values). The SQL and the check are written separately, so a
   violation means one of them is wrong. 0 violations is the bar.
3. answers: the share that pass `check_answer` (grounded, no health claims).

Gold answers are not edited to make a run pass: a doubtful one is flagged for a person
to decide.
"""

from __future__ import annotations

import csv
import json
import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import psycopg

from petfood import catalog, ingredients, llm, nlsearch
from petfood.nlsearch import Conditions

GOLD_PATH = Path(__file__).resolve().parents[2] / "evals" / "nl_search_gold.jsonl"
STRICT = (
    "species", "item_types", "stage", "include_groups", "exclude_groups", "nutrients",
    "sort", "has_unsupported", "has_semantic",
)  # fmt: skip


def load_gold(path: Path = GOLD_PATH) -> list[dict]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    for r in rows:
        unknown = set(r["expected"]) - set(STRICT) - {"include_terms", "exclude_terms"}
        if unknown:
            raise ValueError(f"標準答案「{r['question']}」有不認得的欄位：{sorted(unknown)}")
    return rows


def _view(c: Conditions) -> dict:
    """The parsed conditions in the gold answer's shape, order-free."""
    return {
        "species": c.species,
        "item_types": sorted(c.item_types),
        "stage": c.stage,
        "include_groups": sorted(c.include_groups),
        "exclude_groups": sorted(c.exclude_groups),
        "nutrients": sorted((n.nutrient, n.op, round(n.value, 6), n.basis) for n in c.nutrients),
        "sort": (c.sort.nutrient, c.sort.direction) if c.sort else None,
        "has_unsupported": bool(c.unsupported),
        "has_semantic": bool(c.semantic.strip()),
        "include_terms": c.include_terms,
        "exclude_terms": c.exclude_terms,
    }


def _expected_view(e: dict) -> dict:
    return {
        "species": e.get("species"),
        "item_types": sorted(e.get("item_types", [])),
        "stage": e.get("stage"),
        "include_groups": sorted(e.get("include_groups", [])),
        "exclude_groups": sorted(e.get("exclude_groups", [])),
        "nutrients": sorted(
            (n["nutrient"], n["op"], round(float(n["value"]), 6), n.get("basis", "as_fed"))
            for n in e.get("nutrients", [])
        ),
        "sort": (e["sort"]["nutrient"], e["sort"]["direction"]) if e.get("sort") else None,
        "has_unsupported": bool(e.get("has_unsupported")),
        "has_semantic": bool(e.get("has_semantic")),
    }


def score_parse(c: Conditions, expected: dict) -> dict[str, bool]:
    """field -> right or wrong, for one question."""
    got, want = _view(c), _expected_view(expected)
    out = {f: got[f] == want[f] for f in STRICT}
    for f in ("include_terms", "exclude_terms"):
        if f in expected:
            have = {nlsearch.normalize_question(t) for t in got[f]}
            out[f] = all(nlsearch.normalize_question(t) in have for t in expected[f])
    return out


# ── results ──────────────────────────────────────────────────────────────


def violations(conn: psycopg.Connection, c: Conditions, row: dict) -> list[str]:
    """What is wrong with one returned product, checked without the search's SQL."""
    out = []
    if c.species and not re.search(
        catalog.SPECIES[c.species], row["suitable_for"] or "", re.IGNORECASE
    ):
        out.append("species")
    if c.item_types and row["item_type"] not in c.item_types:
        out.append("item_type")
    if c.stage and not re.search(
        nlsearch.STAGE_RE[c.stage],
        f"{row['suitable_for'] or ''} {row['name'] or ''}",
        re.IGNORECASE,
    ):
        out.append("stage")
    for t in c.include_terms:
        if t.lower() not in f"{row['name'] or ''}\n{row['ingredients'] or ''}".lower():
            out.append(f"include_term:{t}")
    for g in c.include_groups:
        if not ingredients.matches(g, row["ingredients"]):
            out.append(f"include:{g}")
    for g in c.exclude_groups:
        if not (row["ingredients"] or "").strip() or ingredients.matches(g, row["ingredients"]):
            out.append(f"exclude:{g}")
    for t in c.exclude_terms:
        if t.lower() in (row["ingredients"] or "").lower():
            out.append(f"exclude_term:{t}")
    amounts = dict(
        conn.execute(
            "SELECT nutrient, per_100g::float FROM core.product_nutrient WHERE food_id = %s",
            (row["food_id"],),
        ).fetchall()
    )
    for n in c.nutrients:
        v = amounts.get(n.nutrient)
        if v is not None and n.basis == "dry_matter":
            m = amounts.get("moisture")
            v = None if m is None or m >= 100 else v / (100 - m) * 100
        ok = v is not None and (v <= n.value + 1e-9 if n.op == "<=" else v >= n.value - 1e-9)
        if not ok:
            out.append(f"nutrient:{n.nutrient}")
    return out


# ── run ──────────────────────────────────────────────────────────────────


def run(
    conn: psycopg.Connection,
    limit: int,
    parse: Callable[[str, dict], Conditions] | None = None,
    answer: Callable[[str, list, dict], nlsearch.Answer] | None = None,
    on_question: Callable[[dict], None] | None = None,
) -> tuple[list[dict], dict]:
    """Parse, retrieve and answer the first `limit` gold questions. Returns rows and usage."""
    parse = parse or (lambda q, usage: nlsearch.parse(q, usage))
    answer = answer or (lambda q, rows, usage: nlsearch.answer(q, rows, usage))
    usage: dict = {}
    rows = []
    for g in load_gold()[:limit]:
        c = parse(g["question"], usage)
        fields = score_parse(c, g["expected"])
        found = nlsearch.retrieve(conn, c)
        bad = {r["food_id"]: v for r in found["rows"] if (v := violations(conn, c, r))}
        problems = None
        if found["rows"]:
            try:
                a = answer(g["question"], found["rows"], usage)
                problems = nlsearch.check_answer(a, found["rows"])
            except llm.LLMFormatError as exc:  # one bad reply is one wrong answer, not a dead run
                problems = [f"格式錯：{exc}"]
        row = {
            "question": g["question"],
            "parse_ok": all(fields.values()),
            "wrong_fields": [f for f, ok in fields.items() if not ok],
            "got": json.dumps(c.model_dump(exclude_defaults=True), ensure_ascii=False),
            "results": found["total"],
            "checked": len(found["rows"]),
            "violations": json.dumps(bad, ensure_ascii=False) if bad else "",
            "answer_ok": None if problems is None else not problems,
            "answer_problems": "；".join(problems or []),
        }
        rows.append(row)
        if on_question:
            on_question(row)
    return rows, usage


def summary(rows: list[dict]) -> dict:
    answered = [r for r in rows if r["answer_ok"] is not None]
    fields: dict[str, int] = {}
    for r in rows:
        for f in r["wrong_fields"]:
            fields[f] = fields.get(f, 0) + 1
    return {
        "questions": len(rows),
        "parse_exact": sum(r["parse_ok"] for r in rows),
        "wrong_by_field": fields,
        "results_checked": sum(r["checked"] for r in rows),
        "violations": sum(len(json.loads(r["violations"])) for r in rows if r["violations"]),
        "answers": len(answered),
        "answers_grounded": sum(r["answer_ok"] for r in answered),
    }


def render(s: dict) -> str:
    lines = [
        f"條件解析完全正確：{s['parse_exact']}/{s['questions']}",
        f"結果重新檢查：{s['results_checked']} 筆，違反條件 {s['violations']} 筆",
        f"回答通過檢查：{s['answers_grounded']}/{s['answers']}",
    ]
    if s["wrong_by_field"]:
        wrong = "、".join(f"{f} {n}" for f, n in sorted(s["wrong_by_field"].items()))
        lines.append(f"解析錯的欄位：{wrong}")
    return "\n".join(lines)


def save(rows: list[dict], root: Path) -> Path:
    out = root / "reports" / f"nl-search-eval-{datetime.now():%Y%m%d-%H%M%S}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return out
