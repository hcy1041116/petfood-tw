"""Measure how well the LLM reads nutrition text, against the registry's own tables.

The same gold answer as the parser's eval (`nutrition_eval.table_gold`): products
filed with the registry's table form have the numbers split out in source ③. For
each product the model gets the open-data text with the R2 prompt, and every
tracked nutrient becomes one case:

- value       the table has a number: the model must find it (per 100 g, 1 % tolerance)
- empty_cell  the table lists the nutrient with an empty cell: the model must not fill it
- absent      the table does not list it: the model must not invent it

`empty_cell` and `absent` use numeric_match with an empty expected answer, which means
"the text does not say": any number from the model is wrong. Nutrients the table lists
in a unit that cannot be turned into per 100 g are left out.

Gold answers come from the data and are never edited to make a run pass.
"""

from __future__ import annotations

import csv
import math
import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import psycopg

from petfood import llm, suggest
from petfood.nutrition import NUTRIENTS
from petfood.nutrition_eval import SKIP_IDS, _key, _num, table_gold

# thousands separators first, or 3,500 would read as 3
_NUMBER = re.compile(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?|-?\.\d+")


def numeric_match(rel_tol: float = 0.01, abs_tol: float = 1e-9) -> Callable[[str, str], bool]:
    """Compare the first number in the answer with the first in the gold answer.

    An empty gold answer means the source has no such value: the answer must not
    contain a number either. A non-empty gold answer without a number is a broken
    gold answer: ValueError, so the run stops instead of scoring it.
    """

    def is_correct(got: str, expected: str) -> bool:
        g = _NUMBER.search(str(got))
        if not str(expected).strip():
            return g is None
        e = _NUMBER.search(str(expected))
        if e is None:
            raise ValueError(
                f"標準答案「{expected}」裡沒有數字；要表示原文沒有這個值，請把 expected 寫成空字串"
            )
        return g is not None and math.isclose(
            _to_float(g.group()), _to_float(e.group()), rel_tol=rel_tol, abs_tol=abs_tol
        )

    return is_correct


def _to_float(number: str) -> float:
    return float(number.replace(",", ""))


def gold_cases(table: list[dict]) -> list[dict]:
    """One case per tracked nutrient: {nutrient, category, expected, bound}."""
    gold = table_gold(table)
    listed, filled = set(), set()
    for r in table:
        if r.get("NutrientID") in SKIP_IDS:
            continue
        key = _key(r.get("NutrientName") or "")
        if key is None:
            continue
        listed.add(key)
        if _num(r.get("NutrientQty")) is not None or _num(r.get("NutrientQty_100")) is not None:
            filled.add(key)
    cases = []
    for key in NUTRIENTS:
        if key in gold:
            value, bound = gold[key]
            cases.append({"nutrient": key, "category": "value", "expected": f"{value:g}",
                          "bound": bound})  # fmt: skip
        elif key in listed and key not in filled:
            cases.append({"nutrient": key, "category": "empty_cell", "expected": "", "bound": None})
        elif key not in listed:
            cases.append({"nutrient": key, "category": "absent", "expected": "", "bound": None})
    return cases


def products(conn: psycopg.Connection, limit: int) -> list[tuple]:
    """(food_id, item_type, text, table) for products filed with the table form.

    Ordered by a hash of the food id, so `--limit 5` is always the same five.
    """
    return conn.execute(
        """
        SELECT d.food_id, p.item_type, p.nutrition_text, d.nutrient_table
          FROM core.product_detail d JOIN core.product p USING (food_id)
         WHERE d.nutrient_type = '2' AND jsonb_array_length(d.nutrient_table) > 0
         ORDER BY md5(d.food_id)
         LIMIT %s
        """,
        (limit,),
    ).fetchall()


def run(
    conn: psycopg.Connection,
    limit: int,
    ask=suggest.ask,
    on_product: Callable[[str, int, int], None] | None = None,
) -> dict:
    """Ask the model about `limit` products and score every case.

    An LLM error (timeout, bad format) makes that product's cases wrong and the run
    goes on; missing settings and an exhausted budget stop it, or every case would
    count as wrong and look like a bad model.
    """
    is_correct = numeric_match(rel_tol=0.01)
    rows, usage = [], {}
    for food_id, item_type, text, table in products(conn, limit):
        try:
            s = ask(text or "", item_type, usage=usage)
            read = {k: n for k, n in suggest.chosen(s).items()} if s.kind == "extract" else {}
            error = None
        except (llm.LLMConfigError, llm.LLMBudgetError):
            raise
        except llm.LLMError as e:
            read, error = {}, str(e)
        wrong = 0
        for case in gold_cases(table):
            n = read.get(case["nutrient"])
            got = "" if n is None or n.per_100g is None else f"{n.per_100g:g}"
            if error:
                got, correct = f"［錯誤］{error}", False
            else:
                try:
                    correct = is_correct(got, case["expected"])
                except ValueError as e:
                    raise ValueError(f"food_id={food_id} {case['nutrient']}：{e}") from e
            bound_ok = None
            if case["category"] == "value" and correct:
                bound_ok = (n.bound if n else None) == case["bound"]
            rows.append({"food_id": food_id, **case, "got": got, "correct": correct,
                         "got_bound": n.bound if n else None, "bound_correct": bound_ok,
                         "got_quote": n.raw if n else ""})  # fmt: skip
            wrong += not correct
        if on_product:
            on_product(food_id, wrong, usage.get("calls", 0))
    return {"rows": rows, "usage": usage, "model": llm.model_name()}


def score(result: dict) -> dict:
    out = {}
    for cat in ("value", "empty_cell", "absent"):
        rs = [r for r in result["rows"] if r["category"] == cat]
        out[cat] = (sum(r["correct"] for r in rs), len(rs))
    bounds = [r for r in result["rows"] if r["bound_correct"] is not None]
    out["bound"] = (sum(r["bound_correct"] for r in bounds), len(bounds))
    return out


def render(result: dict) -> str:
    names = {
        "value": "讀到數值（每 100 公克，誤差 1% 內）",
        "empty_cell": "空白格不亂填",
        "absent": "沒列的營養素不亂填",
        "bound": "上下限（以上／以下）也對",
    }
    n_products = len({r["food_id"] for r in result["rows"]})
    lines = [f"模型：{result['model']}，商品 {n_products} 筆", ""]
    for key, (ok, n) in score(result).items():
        rate = f"{ok / n:.1%}" if n else "—（沒有案例）"
        lines.append(f"- {names[key]}：{ok}/{n}（{rate}）")
    u = result["usage"]
    lines.append(
        f"- token：輸入 {u.get('prompt_tokens', 0):,}、輸出 {u.get('completion_tokens', 0):,}"
        f"，呼叫 {u.get('calls', 0)} 次"
    )
    wrong = [r for r in result["rows"] if not r["correct"]]
    if wrong:
        lines += ["", "答錯的："]
        for r in wrong[:20]:
            lines.append(
                f"  ✗ {r['food_id']} {r['nutrient']}（{r['category']}）"
                f" 標準答案「{r['expected']}」 模型「{r['got']}」"
            )
    return "\n".join(lines)


def save(result: dict, folder: Path | str) -> Path:
    """One CSV per run (named by time), to compare prompts case by case."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"llm-eval-{datetime.now():%Y%m%d-%H%M%S}.csv"
    fields = ["food_id", "nutrient", "category", "expected", "got", "correct", "bound",
              "got_bound", "bound_correct", "got_quote"]  # fmt: skip
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(result["rows"])
    return path
