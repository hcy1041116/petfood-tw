"""What the product prototype shows: search, and one product in three layers.

1. the filing as published (open data ①), with the data date and where to check it;
2. what we read from it automatically (parser values, rule issues), not confirmed;
3. what a person approved (review.suggestion -> write_back), next to the quoted text.

Only source ① is shown; the registry's ② ③ fields (status, makers, photos) are used
in the back end only.
Individual filers' names come
from core.product_public, which already masks them. Suggestions still pending are
never read here: nothing a person has not approved reaches the page.
"""

from __future__ import annotations

import psycopg
from psycopg.rows import dict_row

from petfood import nutrition

PER_PAGE = 20
REGISTRY_SEARCH_URL = "https://petfood.moa.gov.tw/Web/Food"
LICENSE_URL = "https://data.gov.tw/license"
DATASET_ID = "93696"
# shown at the top of every page, one point per line
DISCLAIMER = (
    "所有數值皆為業者向農業部申報的內容，未經本站或主管機關檢驗。",
    "完成申報不代表品質認證；本站內容亦非獸醫建議，寵物如有健康狀況，請先諮詢獸醫師。",
    "營養素顯示「未標示」，表示申報內容未載明，不代表含量低。",
)

SPECIES = {"dog": nutrition.DOG_RE.pattern, "cat": nutrition.CAT_RE.pattern}
SPECIES_LABEL = {"dog": "犬", "cat": "貓"}
# R6 compares open data with the registry list: about our sources, not the filing
SHOWN_RULES = ("R1", "R2", "R3", "R4", "R5")

NUTRIENT_LABEL = {
    "energy": "熱量", "protein": "粗蛋白", "fat": "粗脂肪", "fiber": "粗纖維",
    "ash": "粗灰分", "moisture": "水分", "carbohydrate": "碳水化合物",
    "sat_fat": "飽和脂肪", "trans_fat": "反式脂肪", "sugar": "糖", "sodium": "鈉",
    "calcium": "鈣", "phosphorus": "磷", "potassium": "鉀", "magnesium": "鎂",
    "taurine": "牛磺酸",
}  # fmt: skip
# the nutrients most filings state; when one is missing the page says so
COMMON = ("protein", "fat", "fiber", "ash", "moisture", "calcium", "phosphorus")
NOT_STATED = "未標示"
BOUND_LABEL = {"min": "以上", "max": "以下", "approx": "約"}
BASIS_LABEL = {
    "per_100g": "每 100 公克",
    "per_serving": "每份",
    "per_pack": "每包",
    "unspecified": "未註明基準",
}
KIND_LABEL = {
    "extract": "依原文重新解析的數值",
    "no_value": "營養成分原文未載明數值",
    "unreliable": "原文數值互相矛盾，下列數值不予採用",
}
FIELD_LABEL = {
    "fname": "品名", "fitem": "食品種類", "fsource": "來源", "fwcn": "包裝",
    "fmat": "原料", "fnut": "營養成分", "fusage1": "適用寵物", "fusage2": "用途",
    "fusage3": "保存方式", "forigin": "產地", "flegalname": "申報者",
}  # fmt: skip
SEVERITY_LABEL = {"error": "錯誤", "warn": "提醒"}


# ── search ───────────────────────────────────────────────────────────────


def _like(q: str) -> str:
    """A LIKE pattern that matches q literally: % and _ typed by a user are text."""
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def item_types(conn: psycopg.Connection) -> list[str]:
    return [
        r[0]
        for r in conn.execute(
            "SELECT item_type FROM core.product_public WHERE coalesce(item_type, '') <> ''"
            " GROUP BY 1 ORDER BY count(*) DESC"
        )
    ]


def search(
    conn: psycopg.Connection,
    q: str = "",
    species: str = "",
    item_type: str = "",
    page: int = 1,
    per_page: int = PER_PAGE,
) -> dict:
    """Products whose name or ingredients contain q. Name matches come first."""
    q = q.strip()
    where, params = [], {"pat": _like(q)}
    if q:
        where.append("(name ILIKE %(pat)s OR ingredients ILIKE %(pat)s)")
    if species in SPECIES:
        where.append("suitable_for ~* %(species)s")
        params["species"] = SPECIES[species]
    if item_type:
        where.append("item_type = %(item_type)s")
        params["item_type"] = item_type
    sql_where = ("WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT count(*) FROM core.product_public {sql_where}", params)
    total = total.fetchone()[0]
    page = max(1, page)
    params |= {"limit": per_page, "offset": (page - 1) * per_page, "shown": list(SHOWN_RULES)}
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            f"""
            SELECT h.*,
                   (SELECT count(*) FROM review.issue i
                     WHERE i.food_id = h.food_id AND i.status = 'open'
                       AND i.rule_id = ANY(%(shown)s)) AS issues,
                   EXISTS (SELECT 1 FROM core.nutrition_curation c
                             JOIN core.product_version pv USING (version_id)
                            WHERE pv.food_id = h.food_id AND pv.is_current) AS confirmed
              FROM (SELECT food_id, name, item_type, suitable_for,
                           name ILIKE %(pat)s AS in_name
                      FROM core.product_public {sql_where}
                     ORDER BY name ILIKE %(pat)s DESC, food_id DESC
                     LIMIT %(limit)s OFFSET %(offset)s) h
             ORDER BY h.in_name DESC, h.food_id DESC
            """,
            params,
        ).fetchall()
    return {
        "rows": rows,
        "total": total,
        "page": page,
        "pages": max(1, -(-total // per_page)),
    }


# ── one product ──────────────────────────────────────────────────────────


def data_date(conn: psycopg.Connection):
    """The newest open-data snapshot loaded: the date the page's data is as of."""
    return conn.execute("SELECT max(snapshot_date) FROM raw.open_snapshot").fetchone()[0]


def mentioned(text: str | None) -> set[str]:
    """Nutrient keys whose name appears anywhere in the text."""
    found = set()
    for m in nutrition.NAME_RE.finditer(nutrition.normalize(text or "")):
        found.add(nutrition._NAME_TO_KEY[nutrition._GROUP_NAME[m.lastgroup]])
    return found


def _fmt(x) -> str:
    """12.50 -> 12.5, 30.0 -> 30, None -> ''."""
    if x is None:
        return ""
    s = f"{float(x):.4f}".rstrip("0").rstrip(".")
    return s or "0"


def text_of(pub: dict) -> str:
    return pub.get("nutrition_text") or ""


def describe(n: dict) -> str:
    """One stated amount as a person would read it: 粗蛋白 30 % 以上（每 100 公克）."""
    parts = []
    if n.get("bound") == "approx":
        parts.append("約")
    parts.append(f"{_fmt(n['value'])} {n.get('unit') or ''}".strip())
    if n.get("bound") in ("min", "max"):
        parts.append(BOUND_LABEL[n["bound"]])
    basis = BASIS_LABEL.get(n.get("basis") or "", "")
    if n.get("basis") == "per_serving" and n.get("serving_g"):
        basis = f"每份 {_fmt(n['serving_g'])} 公克"
    out = " ".join(parts)
    unit = n.get("unit") or ""
    # kcal/100g, mg/kg: the unit already says what the amount is per
    if basis and unit != "%" and "/" not in unit:
        out += f"（{basis}）"
    return out


def per_100g_text(n: dict, key: str) -> str:
    if n.get("per_100g") is None:
        return "無法換算"
    unit = "大卡" if key == "energy" else "%"
    return f"{_fmt(n['per_100g'])} {unit}"


def dry_matter(values: dict[str, dict]) -> dict | None:
    """Dry-matter basis from moisture: x / (100 - moisture) * 100, for mass nutrients.

    Only when moisture converts to per 100 g and is below 100. The inputs are the
    filed guarantees (以上/以下), so the result is an estimate from the label, not a
    measurement; the page says so and shows the formula with the numbers used.
    """
    m = values.get("moisture")
    if not m or m.get("per_100g") is None or not 0 <= float(m["per_100g"]) < 100:
        return None
    moisture = float(m["per_100g"])
    rows = []
    for key, n in values.items():
        if key in ("moisture", "energy") or n.get("per_100g") is None:
            continue
        x = float(n["per_100g"])
        dm = x / (100 - moisture) * 100
        rows.append(
            {
                "key": key,
                "label": NUTRIENT_LABEL.get(key, key),
                "as_fed": _fmt(x),
                "dm": _fmt(round(dm, 2)),
                "formula": f"{_fmt(x)} ÷ (100 − {_fmt(moisture)}) × 100 = {_fmt(round(dm, 2))}",
            }
        )
    if not rows:
        return None
    return {
        "moisture": _fmt(moisture),
        "moisture_raw": m.get("raw"),
        "moisture_bound": BOUND_LABEL.get(m.get("bound") or "", ""),
        "rows": sorted(rows, key=lambda r: list(NUTRIENT_LABEL).index(r["key"])),
    }


def history(conn: psycopg.Connection, food_id: str, masked: bool) -> list[dict]:
    """Every version we have seen, newest first, with the fields that changed."""
    versions = conn.execute(
        "SELECT valid_from, valid_to, record FROM core.product_version"
        " WHERE food_id = %s ORDER BY valid_from",
        (food_id,),
    ).fetchall()
    out, prev = [], None
    for valid_from, valid_to, record in versions:
        changes = []
        if prev is not None:
            for key, label in FIELD_LABEL.items():
                if record.get(key) == prev.get(key):
                    continue
                hide = key == "flegalname" and (
                    masked or str(prev.get(key) or "").startswith("【個人】")
                )
                changes.append(
                    {
                        "label": label,
                        "before": None if hide else prev.get(key),
                        "after": None if hide else record.get(key),
                    }
                )
        out.append({"valid_from": valid_from, "valid_to": valid_to, "changes": changes})
        prev = record
    return list(reversed(out))


def product(conn: psycopg.Connection, food_id: str) -> dict | None:
    """Everything the product page shows, or None when the id is not a current product."""
    with conn.cursor(row_factory=dict_row) as cur:
        pub = cur.execute(
            "SELECT * FROM core.product_public WHERE food_id = %s", (food_id,)
        ).fetchone()
        if pub is None:
            return None
        version_id = cur.execute(
            "SELECT version_id FROM core.product_version WHERE food_id = %s AND is_current",
            (food_id,),
        ).fetchone()["version_id"]
        parsed = cur.execute(
            "SELECT nutrient, value, unit, bound, basis, serving_g, per_100g, raw"
            "  FROM core.nutrient_value WHERE version_id = %s AND rank = 1",
            (version_id,),
        ).fetchall()
        curated = cur.execute(
            "SELECT nutrient, value, unit, bound, basis, serving_g, per_100g, raw, unreliable"
            "  FROM core.nutrient_curated WHERE version_id = %s",
            (version_id,),
        ).fetchall()
        kinds = [
            r["kind"]
            for r in cur.execute(
                "SELECT kind FROM core.nutrition_curation WHERE version_id = %s"
                " ORDER BY curated_at",
                (version_id,),
            )
        ]
        issues = cur.execute(
            "SELECT rule_id, field, severity, message FROM review.issue"
            " WHERE food_id = %s AND status = 'open' AND rule_id = ANY(%s)"
            " ORDER BY rule_id, field",
            (food_id, list(SHOWN_RULES)),
        ).fetchall()

    order = list(NUTRIENT_LABEL)
    parsed_by = {n["nutrient"]: n for n in parsed}
    curated_by = {n["nutrient"]: n for n in curated}
    in_text = mentioned(pub["nutrition_text"])

    auto = []
    for key in sorted(parsed_by, key=order.index):
        n = parsed_by[key]
        auto.append(
            {
                "key": key,
                "label": NUTRIENT_LABEL[key],
                "stated": describe(n),
                "per_100g": per_100g_text(n, key),
                "raw": n["raw"],
                "replaced": key in curated_by,
            }
        )
    # "未標示" only when the text truly does not state it: a name the parser could not
    # attach a number to, or numbers it could not read at all (R2), is not that
    unread = not parsed_by and not curated_by and any(c.isdigit() for c in text_of(pub))
    missing = []
    for key in COMMON:
        if key in parsed_by or key in curated_by:
            continue
        if key in in_text:
            status = "原文列有此項目，但未能解析數值，請參閱原文"
        elif unread and "no_value" not in kinds:
            status = "原文含數值，但未能解析，請參閱原文"
        else:
            status = NOT_STATED
        missing.append({"label": NUTRIENT_LABEL[key], "status": status})

    confirmed = []
    for key in sorted(curated_by, key=order.index):
        n = curated_by[key]
        confirmed.append(
            {
                "label": NUTRIENT_LABEL[key],
                "stated": "不予採用（原文矛盾）" if n["unreliable"] else describe(n),
                "per_100g": "" if n["unreliable"] else per_100g_text(n, key),
                "quote": n["raw"],
                "was": describe(parsed_by[key]) if key in parsed_by else "未解析",
            }
        )

    # what to use: a confirmed value first, never one marked unreliable
    usable = {k: v for k, v in parsed_by.items()}
    for key, n in curated_by.items():
        if n["unreliable"]:
            usable.pop(key, None)
        else:
            usable[key] = n

    # an open R3 means the stated amounts cannot all be true: a ratio built on them
    # misleads (a real one came out as 106 % protein). R3 lets sums up to 102 % pass
    # as rounding, so a ratio over 100 % is caught here too.
    dm = dry_matter(usable)
    contradicts = any(i["rule_id"] == "R3" for i in issues) or bool(
        dm and any(float(r["dm"]) > 100 for r in dm["rows"])
    )

    return {
        "p": pub,
        "data_date": data_date(conn),
        "auto": auto,
        "missing": missing,
        "any_not_stated": any(m["status"] == NOT_STATED for m in missing),
        "issues": [
            {**i, "severity_label": SEVERITY_LABEL.get(i["severity"], i["severity"])}
            for i in issues
        ],
        "kinds": [KIND_LABEL[k] for k in dict.fromkeys(kinds)],
        "confirmed": confirmed,
        "contradicts": contradicts,
        "dry_matter": None if contradicts else dm,
        "history": history(conn, food_id, pub["filer_type"] == "individual"),
        "registry_url": REGISTRY_SEARCH_URL,
    }
