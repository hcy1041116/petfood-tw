"""Evaluate the nutrition parser against the registry's own nutrient tables.

When a filer used the registry's table form (NutrientType 2), the detail API
(source ③) returns the numbers already split into rows: that is a gold answer
for the free text the open data (source ①) shows for the same product.

Caveat: for these products the open-data text is a flattened copy of the same
table, so this measures the tab-separated layout; free-text styles are covered
by the hand-labelled cases in tests/test_nutrition.py.
"""

import math

from petfood.nutrition import _GROUP_NAME, _NAME_TO_KEY, NAME_RE, _bound, best, normalize, parse

MASS_UNITS = {"公克(g)": 1.0, "毫克(mg)": 1e-3, "%": None, "％": None}
SKIP_IDS = {"R001N001", "R001N002"}  # serving size, servings per pack


def _num(text: str) -> float | None:
    try:
        return float(str(text).strip())
    except ValueError:
        return None


def _key(name: str) -> str | None:
    m = NAME_RE.search(normalize(name))
    return _NAME_TO_KEY[_GROUP_NAME[m.lastgroup]] if m else None


def table_gold(rows: list[dict]) -> dict[str, tuple[float, str | None]]:
    """nutrient -> (value per 100 g, bound) from a registry nutrient table."""
    serving = next(
        (_num(r["NutrientQty"]) for r in rows if r.get("NutrientID") == "R001N001"), None
    )
    gold = {}
    for r in rows:
        if r.get("NutrientID") in SKIP_IDS:
            continue
        key = _key(r.get("NutrientName") or "")
        if key is None or key in gold:
            continue
        unit = (r.get("NutrientUnit") or "").strip()
        per100, qty = _num(r.get("NutrientQty_100")), _num(r.get("NutrientQty"))
        if unit in ("%", "％"):
            value = qty
        elif key == "energy" and "kcal" in unit:
            value = (
                per100
                if per100 is not None
                else (qty / serving * 100 if qty is not None and serving else None)
            )
        elif unit in MASS_UNITS:
            scale = MASS_UNITS[unit]
            if per100 is not None:
                value = per100 * scale
            elif qty is not None and serving:
                value = qty * scale / serving * 100
            else:
                value = None
        else:
            value = None
        if value is not None:
            gold[key] = (value, _bound(normalize(r.get("NutrientName") or "")))
    return gold


def compare(gold: dict, parsed: dict) -> dict[str, str]:
    """Per gold nutrient: match, wrong (value or bound differs), or missed."""
    out = {}
    for key, (value, bound) in gold.items():
        if key not in parsed or parsed[key][0] is None:
            out[key] = "missed"
        elif (
            math.isclose(parsed[key][0], value, rel_tol=0.01, abs_tol=1e-4)
            and parsed[key][1] == bound
        ):
            out[key] = "match"
        else:
            out[key] = "wrong"
    return out


def evaluate(conn) -> dict:
    rows = conn.execute(
        """
        SELECT d.food_id, d.nutrient_table, p.nutrition_text
          FROM core.product_detail d JOIN core.product p USING (food_id)
         WHERE d.nutrient_type = '2' AND jsonb_array_length(d.nutrient_table) > 0
        """
    ).fetchall()
    per_key: dict[str, dict[str, int]] = {}
    wrong_examples = []
    for food_id, table, text in rows:
        gold = table_gold(table)
        parsed = {k: (n.per_100g, n.bound) for k, n in best(parse(text)).items()}
        for key, outcome in compare(gold, parsed).items():
            per_key.setdefault(key, {"match": 0, "wrong": 0, "missed": 0})[outcome] += 1
            if outcome != "match" and len(wrong_examples) < 15:
                wrong_examples.append((food_id, key, outcome, gold[key], parsed.get(key)))
    return {"products": len(rows), "per_nutrient": per_key, "examples": wrong_examples}
