"""Rules that find problems in the product data, and the review queue they feed.

Rules decide *whether* something is wrong; they never fix it. Each finding is
one row in `review.issue` keyed by (food_id, rule_id, field):

| rule | severity | checks |
|---|---|---|
| R1 | error | a required field is empty or only whitespace |
| R2 | warn  | the nutrition text has no number the parser can read (and no approved reading) |
| R3 | error | an amount over 100 g per 100 g, or lower bounds that add up to more than 100 % |
| R4 | warn  | moisture against the registry's own category definition (半溼性 = 20-35 %) |
| R5 | warn  | the suitable-for text names neither dogs nor cats |
| R6 | warn  | sources ① and ② disagree: a product in only one of them, or a different name |

The MOA labelling guidance says nutrition labels have no mandatory items
(「目前無統一格式或強制標示項目」), so there is no rule for missing nutrients.
"""

import json
from datetime import UTC, datetime

import psycopg
from psycopg.types.json import Jsonb

from petfood.load_list import normalize_name
from petfood.nutrition import normalize, species

REQUIRED = {
    "name": "品名",
    "item_type": "食品種類",
    "ingredients": "原料",
    "nutrition_text": "營養成分",
    "suitable_for": "適用寵物",
}
MASS_FOR_SUM = ("protein", "fat", "fiber", "ash", "moisture", "carbohydrate")
SEMI_MOIST = "半溼性"
SEMI_RANGE = (20.0, 35.0)
SUM_TOLERANCE = 102.0  # stated amounts are rounded; 100.7 % is rounding, not an error


def _blank(v) -> bool:
    return v is None or normalize(str(v)).strip() == ""


def _issue(food_id, rule, field, severity, message, evidence) -> dict:
    return {
        "food_id": food_id,
        "rule_id": rule,
        "field": field,
        "severity": severity,
        "message": message,
        "evidence": evidence,
    }


def check_nutrients(nut: dict[str, tuple], item_type: str | None) -> list[tuple]:
    """R3 and R4 on one product's nutrients: {key: (per_100g, bound, raw)} ->
    [(rule, field, severity, message, evidence)].

    Pure, so the daily rules and the check on an LLM suggestion are the same code.
    """
    found: list[tuple] = []
    for key, (per100, _bound, raw) in nut.items():
        if key != "energy" and per100 is not None and per100 > 100:
            found.append(
                (
                    "R3",
                    key,
                    "error",
                    f"換算後每 100 公克超過 100 公克（{per100:g} 公克）",
                    {"per_100g": per100, "raw": raw},
                )
            )
    # amounts the label guarantees at least (min) or states; one already over 100
    # is reported above and left out here
    lower = {
        k: nut[k][0]
        for k in MASS_FOR_SUM
        if k in nut
        and nut[k][0] is not None
        and nut[k][0] <= 100
        and nut[k][1] in (None, "approx", "min")
    }
    if sum(lower.values()) > SUM_TOLERANCE:
        found.append(
            (
                "R3",
                "nutrition_sum",
                "error",
                f"蛋白質、脂肪、纖維、灰分、水分等成分的標示值合計超過 100%（{sum(lower.values()):g}%）",
                {"values": lower},
            )
        )

    if "moisture" in nut and nut["moisture"][0] is not None and item_type:
        m, bound, raw = nut["moisture"]
        low, high = SEMI_RANGE
        # the stated number is a floor (min), a ceiling (max), or the amount itself;
        # flag only what the label makes certain
        surely_low = m < low and bound != "min"
        surely_high = m > high and bound != "max"
        if SEMI_MOIST in item_type and (surely_low or surely_high):
            found.append(
                (
                    "R4",
                    "moisture",
                    "warn",
                    f"半溼性飼糧的水分應為 20～35%，申報為「{raw}」",
                    {"moisture": m, "bound": bound, "item_type": item_type},
                )
            )
        elif item_type == "乾飼糧" and m >= low and bound != "max":
            found.append(
                (
                    "R4",
                    "moisture",
                    "warn",
                    f"乾飼糧的水分達 20% 以上，依申報網分類應屬半溼性飼糧（申報為「{raw}」）",
                    {"moisture": m, "bound": bound, "item_type": item_type},
                )
            )
    return found


def find_issues(conn: psycopg.Connection) -> list[dict]:
    products = conn.execute(
        "SELECT food_id, name, item_type, ingredients, nutrition_text, suitable_for"
        " FROM core.product"
    ).fetchall()
    nutrients: dict[str, dict[str, tuple]] = {}
    for food_id, key, per100, bound, raw in conn.execute(
        "SELECT food_id, nutrient, per_100g::float, bound, raw FROM core.product_nutrient"
    ):
        nutrients.setdefault(food_id, {})[key] = (per100, bound, raw)
    counted = {
        r[0]: r[1]
        for r in conn.execute(
            "SELECT np.food_id, np.n_values FROM core.nutrition_parse np"
            " JOIN core.product_version pv USING (version_id) WHERE pv.is_current"
        )
    }
    # a person has already said what this version's nutrition text holds (R2 answered)
    curated = {
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT c.food_id FROM core.nutrition_curation c"
            " JOIN core.product_version pv USING (version_id) WHERE pv.is_current"
        )
    }
    listing = {
        r[0]: r[1] for r in conn.execute("SELECT food_id, food_name FROM core.registry_listing")
    }
    issues = []
    for food_id, name, item_type, ingredients, nut_text, suitable in products:
        row = {
            "name": name,
            "item_type": item_type,
            "ingredients": ingredients,
            "nutrition_text": nut_text,
            "suitable_for": suitable,
        }
        for field, label in REQUIRED.items():
            if _blank(row[field]):
                issues.append(
                    _issue(food_id, "R1", field, "error", f"{label}空白", {"value": row[field]})
                )

        if not _blank(nut_text) and counted.get(food_id, 0) == 0 and food_id not in curated:
            issues.append(
                _issue(
                    food_id,
                    "R2",
                    "nutrition_text",
                    "warn",
                    "營養成分有內容，但未能解析出任何數值",
                    {"text": nut_text[:300]},
                )
            )

        for rule, field, severity, message, evidence in check_nutrients(
            nutrients.get(food_id, {}), item_type
        ):
            issues.append(_issue(food_id, rule, field, severity, message, evidence))

        if not _blank(suitable) and species(suitable) is None:
            issues.append(
                _issue(
                    food_id,
                    "R5",
                    "suitable_for",
                    "warn",
                    "適用寵物未載明犬或貓",
                    {"value": suitable},
                )
            )

        if food_id not in listing:
            issues.append(
                _issue(
                    food_id,
                    "R6",
                    "only_in_open_data",
                    "warn",
                    "僅見於開放資料，申報網列表無此商品",
                    {},
                )
            )
        elif normalize_name(name) != normalize_name(listing[food_id]):
            issues.append(
                _issue(
                    food_id,
                    "R6",
                    "name",
                    "warn",
                    "開放資料與申報網的品名不一致",
                    {"open_data": name, "registry_list": listing[food_id]},
                )
            )

    # listed in ② but not in ①, unless it appeared after the latest snapshot was loaded
    for (food_id,) in conn.execute(
        """
        SELECT r.food_id FROM core.registry_listing r
          LEFT JOIN core.product p USING (food_id)
         WHERE p.food_id IS NULL
           AND r.updated_at < (SELECT max(loaded_at) FROM raw.open_snapshot)
        """
    ):
        issues.append(
            _issue(
                food_id,
                "R6",
                "only_in_registry_list",
                "warn",
                "僅見於申報網列表，開放資料無此商品",
                {},
            )
        )
    return issues


def run_rules(conn: psycopg.Connection, now: datetime | None = None) -> dict:
    """Run every rule and sync `review.issue`. Returns counts per rule and outcome."""
    started = now or datetime.now(UTC)
    issues = find_issues(conn)
    with conn.transaction():
        conn.execute(
            "CREATE TEMP TABLE found (food_id text, rule_id text, field text, severity text,"
            " message text, evidence jsonb) ON COMMIT DROP"
        )
        with conn.cursor().copy(
            "COPY found (food_id, rule_id, field, severity, message, evidence) FROM STDIN"
        ) as copy:
            for i in issues:
                copy.write_row(
                    (
                        i["food_id"],
                        i["rule_id"],
                        i["field"],
                        i["severity"],
                        i["message"],
                        json.dumps(i["evidence"], ensure_ascii=False),
                    )
                )
        new = conn.execute(
            """
            INSERT INTO review.issue AS t
                (food_id, rule_id, field, severity, message, evidence, first_seen, last_seen)
            SELECT food_id, rule_id, field, severity, message, evidence, %(now)s, %(now)s
              FROM found
            ON CONFLICT (food_id, rule_id, field) DO UPDATE SET
                severity = excluded.severity, message = excluded.message,
                evidence = excluded.evidence, last_seen = excluded.last_seen,
                status = 'open', resolved_at = NULL
            RETURNING (xmax = 0) AS inserted
            """,
            {"now": started},
        ).fetchall()
        resolved = conn.execute(
            """
            UPDATE review.issue t SET status = 'resolved', resolved_at = %(now)s
             WHERE t.status = 'open'
               AND NOT EXISTS (SELECT 1 FROM found f
                                WHERE (f.food_id, f.rule_id, f.field) = (t.food_id, t.rule_id, t.field))
            """,
            {"now": started},
        ).rowcount
        per_rule: dict[str, int] = {}
        for i in issues:
            per_rule[i["rule_id"]] = per_rule.get(i["rule_id"], 0) + 1
        counts = {
            "open": len(issues),
            "new": sum(1 for (inserted,) in new if inserted),
            "resolved": resolved,
            "per_rule": per_rule,
        }
        conn.execute(
            "INSERT INTO review.rule_run (started_at, finished_at, counts) VALUES (%s, %s, %s)",
            (started, datetime.now(UTC), Jsonb(counts)),
        )
    return counts


def summary(conn: psycopg.Connection) -> dict:
    """Open issues per rule and field, with a few examples each (public-safe: food ids only)."""
    rows = conn.execute(
        """
        SELECT rule_id, field, severity, count(*),
               (array_agg(food_id ORDER BY food_id DESC))[1:5]
          FROM review.issue WHERE status = 'open'
         GROUP BY 1, 2, 3 ORDER BY 1, 4 DESC
        """
    ).fetchall()
    return {
        "open": sum(r[3] for r in rows),
        "groups": [
            {"rule": r[0], "field": r[1], "severity": r[2], "count": r[3], "examples": r[4]}
            for r in rows
        ],
    }


def render_summary(s: dict, title: str) -> str:
    lines = [
        f"# {title}",
        "",
        f"待審問題共 {s['open']:,} 筆。",
        "",
        "| 規則 | 欄位 | 嚴重度 | 筆數 | 例子 |",
        "|---|---|---|---:|---|",
    ]
    for g in s["groups"]:
        lines.append(
            f"| {g['rule']} | {g['field']} | {g['severity']} | {g['count']:,} | "
            f"{', '.join(g['examples'])} |"
        )
    return "\n".join(lines) + "\n"
