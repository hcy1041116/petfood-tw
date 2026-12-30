"""Natural-language search: one sentence -> conditions -> products -> a cited answer.

Hybrid retrieval:
1. parse: the LLM turns the sentence into `Conditions` (species, item types, ingredient
   groups to require or exclude, nutrient limits, a sort, and whatever fuzzy need is
   left). It only reads the sentence; it never sees or invents product data.
2. retrieve: SQL applies every exact condition, so each result can be re-checked.
   Negations ("不要魚") and numbers ("磷 ≤ 1%") are what vector search does badly,
   which is why they are filters and not similarity. The fuzzy remainder ("挑嘴")
   ranks the filtered set by vector similarity when embeddings exist.
3. answer: the LLM writes a short answer from the retrieved products only. Every pick
   must be one of them, every quote must be in that product's filing, and words that
   claim a health effect are refused (product survey §3.1).

Parses and answers are cached by question in `search.nl_query`, so asking again costs
nothing and gives the same result.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Literal

import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from petfood import catalog, ingredients, llm, nutrition

ITEM_TYPES = (
    "零食", "乾飼糧", "罐頭", "補助食品", "生鮮、冷凍", "潔牙骨", "半溼性飼糧(水分含量20-35％)",
)  # fmt: skip
GroupKey = Literal[tuple(ingredients.GROUPS)]  # type: ignore[valid-type]
NutrientKey = Literal[tuple(nutrition.NUTRIENTS)]  # type: ignore[valid-type]
# whole words only: a bare 老 matched 聖誕老公公 and 老虎蝦 on the first live run
STAGE_RE = {
    "young": r"(幼犬|幼貓|幼齡|離乳|kitten|puppy)",
    "senior": r"(老犬|老貓|老狗|老年|老齡|高齡|熟齡|銀髮|7歲|七歲|11歲|senior)",
}
DEFAULT_LIMIT = 20
ANSWER_TOP = 8
# words that claim to prevent or treat disease: never in an answer (認定原則, survey §3.1)
CLAIM_RE = re.compile(
    r"治療|治癒|預防|改善|療效|醫療|處方|適合(?:腎|心|肝|糖尿|泌尿)|有助於(?:腎|心|肝)"
)


class NutrientLimit(BaseModel):
    nutrient: NutrientKey
    op: Literal["<=", ">="]
    value: float = Field(description="百分比（每 100 公克的公克數）；熱量用每 100 公克的大卡")
    basis: Literal["as_fed", "dry_matter"] = "as_fed"


class SortBy(BaseModel):
    nutrient: NutrientKey
    direction: Literal["asc", "desc"]
    basis: Literal["as_fed", "dry_matter"] = "as_fed"


class Conditions(BaseModel):
    species: Literal["dog", "cat"] | None = None
    item_types: list[Literal[ITEM_TYPES]] = []  # type: ignore[valid-type]
    stage: Literal["young", "senior"] | None = None
    include_groups: list[GroupKey] = []
    exclude_groups: list[GroupKey] = []
    include_terms: list[str] = Field(default=[], description="品名或原料要有的詞，例如品牌")
    exclude_terms: list[str] = Field(default=[], description="原料不能有的詞（不在群組裡的）")
    nutrients: list[NutrientLimit] = []
    sort: SortBy | None = None
    semantic: str = Field(default="", description="以上條件表達不了的模糊需求，沒有就空字串")
    unsupported: list[str] = Field(default=[], description="做不到的部分，例如疾病、價格")


GROUP_LIST = "、".join(f"{k}={label}" for k, label in ingredients.LABELS.items())
NUTRIENT_LIST = "、".join(f"{k}={catalog.NUTRIENT_LABEL[k]}" for k in nutrition.NUTRIENTS)

PARSE_SYSTEM = f"""你把飼主的一句話轉成寵物食品的查詢條件。只根據這句話，不要加使用者沒說的條件。

- species：只說「狗、犬、汪」填 dog，「貓、喵」填 cat；沒說就 null。
- item_types：乾糧、飼料、貓糧、狗糧=乾飼糧，罐頭／主食罐／餐包=罐頭，零食=零食，保健品／營養品=補助食品，潔牙=潔牙骨，生食=生鮮、冷凍，半乾=半溼性飼糧(水分含量20-35％)。沒說就空陣列。「凍乾」是做法不是種類（凍乾有零食、乾糧、生鮮），不填 item_types，改把「凍乾」放進 include_terms。
- stage：幼貓幼犬=young，老貓老犬高齡=senior。
- 原料群組（include_groups／exclude_groups）只能用：{GROUP_LIST}。「不要魚」「不要魚底」「對魚過敏」都是 exclude_groups 填 fish；「無穀」是 exclude_groups 填 grain；「雞肉口味」「鮭魚口味」這類「X口味」是 include_groups 填 X 所屬的群組（chicken、fish），不要把「口味」放進 include_terms。群組裡沒有的原料放 include_terms／exclude_terms，用原文的詞。品牌名放 include_terms。
- nutrients：只有使用者說了數字才填，例如「磷低於 1%」填 phosphorus <= 1。營養素只能用：{NUTRIENT_LIST}。說「乾物比」basis 填 dry_matter。
- sort：「低X」「高X」（例如低磷、低脂、低鈉、高蛋白）但沒給數字，一律用 sort（低=asc，高=desc），不要自己編門檻，也不要省略。
- 疾病、療效、價格、口碑、哪個最好、不是寵物食品的東西（例如貓砂）：本站做不到，句子裡提到的寵物還是照填 species；寫進 unsupported（例如「腎貓：本站不判斷是否適合疾病，請問獸醫；可以改用磷由低到高排序」），不要自動轉成營養條件。
- semantic：上面都表達不了的需求（例如「挑嘴」「軟一點」「小顆粒」），用原句的詞；沒有就空字串。"""


ANSWER_SYSTEM = """你根據「檢索到的商品」回答飼主的問題。規則：
- 只能用列出的商品和它們的申報原文，不用常識補充，不推測實際含量。
- picks 最多 5 個，food_id 必須是列出的商品；quote 是那個商品申報原文裡逐字出現的一小段（品名、種類、適用、原料或營養成分），用來說明為什麼挑它。quote 只抄單一欄位裡連續的原文，一字不差：不能跳過中間的字、不能改單位或數字，不要把兩個欄位接在一起，也不要包含「原料:」「品名:」這類欄位名稱。
- 不寫療效或疾病：不能出現治療、預防、改善、適合腎貓這類說法。營養數字要寫「標示」，例如「標示磷 0.8%」。
- 「以上」「以下」是保證值，不是實際含量；沒標示的營養素不能說含量低。
- summary 兩三句，說明條件和結果，不要推銷。"""


class Pick(BaseModel):
    food_id: str
    reason: str
    quote: str


class Answer(BaseModel):
    summary: str
    picks: list[Pick] = []


# ── parse ────────────────────────────────────────────────────────────────


def normalize_question(q: str) -> str:
    return re.sub(r"\s+", " ", nutrition.normalize(q)).strip()


def parse(question: str, usage: dict | None = None) -> Conditions:
    return llm.ask_json(f"飼主的話：{question}", Conditions, system=PARSE_SYSTEM, usage=usage)


def describe(c: Conditions) -> list[str]:
    """The conditions as a person reads them: shown above the results."""
    out = []
    if c.species:
        out.append(f"適用：{catalog.SPECIES_LABEL[c.species]}")
    if c.item_types:
        out.append("種類：" + "、".join(c.item_types))
    if c.stage:
        out.append("階段：" + {"young": "幼齡", "senior": "高齡"}[c.stage])
    if c.include_groups:
        out.append("原料須含：" + "、".join(ingredients.LABELS[g] for g in c.include_groups))
    if c.exclude_groups:
        out.append("原料不含：" + "、".join(ingredients.LABELS[g] for g in c.exclude_groups))
    if c.include_terms:
        out.append("品名或原料須含：" + "、".join(c.include_terms))
    if c.exclude_terms:
        out.append("原料不含：" + "、".join(c.exclude_terms))
    for n in c.nutrients:
        basis = "乾物比" if n.basis == "dry_matter" else "標示"
        out.append(f"{basis}{catalog.NUTRIENT_LABEL[n.nutrient]} {n.op} {n.value:g}")
    if c.sort:
        basis = "乾物比" if c.sort.basis == "dry_matter" else "標示"
        way = "由低到高" if c.sort.direction == "asc" else "由高到低"
        out.append(f"依{basis}{catalog.NUTRIENT_LABEL[c.sort.nutrient]}{way}排序")
    if c.semantic:
        out.append(f"其他需求（依相似度排序）：{c.semantic}")
    return out


# ── retrieve ─────────────────────────────────────────────────────────────


def _amount_sql(key: str, basis: str, params: dict, tag: str) -> str:
    """SQL for a nutrient's per-100 g amount (or dry matter), NULL when unknown."""
    params[f"n_{tag}"] = key
    amount = (
        f"(SELECT pn.per_100g FROM core.product_nutrient pn"
        f" WHERE pn.food_id = p.food_id AND pn.nutrient = %(n_{tag})s)"
    )
    if basis == "as_fed":
        return amount
    moisture = (
        "(SELECT pn.per_100g FROM core.product_nutrient pn"
        " WHERE pn.food_id = p.food_id AND pn.nutrient = 'moisture')"
    )
    return f"({amount} / NULLIF(100 - {moisture}, 0) * 100)"


def build_sql(c: Conditions, vector: list[float] | None, limit: int) -> tuple[str, dict]:
    """One query for every exact condition; ORDER BY the sort, similarity, or name."""
    where, params = [], {}
    if c.species:
        where.append("p.suitable_for ~* %(species)s")
        params["species"] = catalog.SPECIES[c.species]
    if c.item_types:
        where.append("p.item_type = ANY(%(item_types)s)")
        params["item_types"] = list(c.item_types)
    if c.stage:
        where.append("(coalesce(p.suitable_for, '') || ' ' || coalesce(p.name, '')) ~* %(stage)s")
        params["stage"] = STAGE_RE[c.stage]
    for i, g in enumerate(c.include_groups):
        where.append(f"p.ingredients ~* %(inc_g{i})s")
        params[f"inc_g{i}"] = ingredients.sql_pattern(g)
    for i, g in enumerate(c.exclude_groups):
        # no ingredient list at all cannot prove the absence of anything
        where.append(f"coalesce(p.ingredients, '') <> '' AND p.ingredients !~* %(exc_g{i})s")
        params[f"exc_g{i}"] = ingredients.sql_pattern(g)
    for i, t in enumerate(c.include_terms):
        where.append(f"(p.name ILIKE %(inc_t{i})s OR p.ingredients ILIKE %(inc_t{i})s)")
        params[f"inc_t{i}"] = catalog._like(t)
    for i, t in enumerate(c.exclude_terms):
        where.append(f"coalesce(p.ingredients, '') <> '' AND p.ingredients NOT ILIKE %(exc_t{i})s")
        params[f"exc_t{i}"] = catalog._like(t)
    for i, n in enumerate(c.nutrients):
        op = "<=" if n.op == "<=" else ">="
        where.append(f"{_amount_sql(n.nutrient, n.basis, params, f'f{i}')} {op} %(v{i})s")
        params[f"v{i}"] = n.value
    sql_where = ("WHERE " + " AND ".join(where)) if where else ""

    if c.sort:
        direction = "ASC" if c.sort.direction == "asc" else "DESC"
        order = f"{_amount_sql(c.sort.nutrient, c.sort.basis, params, 's')} {direction} NULLS LAST"
        rank = "NULL::float8"
    elif vector is not None:
        # products without a vector yet still match: they come after the ranked ones
        order = "e.embedding <=> %(vec)s::halfvec ASC NULLS LAST"
        rank = "1 - (e.embedding <=> %(vec)s::halfvec)"
        params["vec"] = str(vector)
    else:
        order, rank = "p.food_id DESC", "NULL::float8"
    join = "LEFT JOIN search.product_embedding e USING (food_id)" if vector is not None else ""
    params["limit"] = limit
    sql = f"""
        SELECT p.food_id, p.name, p.item_type, p.suitable_for, p.ingredients,
               p.nutrition_text, {rank} AS similarity, count(*) OVER () AS total
          FROM core.product_public p {join}
          {sql_where}
         ORDER BY {order}, p.food_id DESC
         LIMIT %(limit)s
    """
    return sql, params


def retrieve(
    conn: psycopg.Connection,
    c: Conditions,
    vector: list[float] | None = None,
    limit: int = DEFAULT_LIMIT,
) -> dict:
    sql, params = build_sql(c, vector if c.semantic else None, limit)
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(sql, params).fetchall()
    total = rows[0]["total"] if rows else 0
    for r in rows:
        r["evidence"] = evidence(conn, c, r)
    return {"rows": rows, "total": total}


def evidence(conn: psycopg.Connection, c: Conditions, row: dict) -> list[str]:
    """Why this product passed: the words and numbers behind each condition."""
    out = []
    for g in c.include_groups:
        words = sorted(set(ingredients.matches(g, row["ingredients"])))
        out.append(f"原料含{ingredients.LABELS[g]}（{'、'.join(words)}）")
    for g in c.exclude_groups:
        out.append(f"原料不含{ingredients.LABELS[g]}")
    keys = [n.nutrient for n in c.nutrients] + ([c.sort.nutrient] if c.sort else [])
    for key in dict.fromkeys(keys):
        hit = conn.execute(
            "SELECT value, unit, bound, basis, NULL, per_100g, raw"  # the view has no serving_g
            "  FROM core.product_nutrient WHERE food_id = %s AND nutrient = %s",
            (row["food_id"], key),
        ).fetchone()
        label = catalog.NUTRIENT_LABEL[key]
        if hit is None:
            out.append(f"{label}：{catalog.NOT_STATED}")
            continue
        n = dict(zip(("value", "unit", "bound", "basis", "serving_g", "per_100g", "raw"), hit))
        out.append(f"標示{label} {catalog.describe(n)}（原文：{n['raw']}）")
    return out


# ── answer ───────────────────────────────────────────────────────────────


def answer_prompt(question: str, rows: list[dict]) -> str:
    parts = [f"飼主的問題：{question}", "", "檢索到的商品："]
    for r in rows[:ANSWER_TOP]:
        parts += [
            f"- food_id: {r['food_id']}",
            f"  品名: {r['name']}",
            f"  種類: {r['item_type']}",
            f"  適用: {r['suitable_for']}",
            f"  原料: {(r['ingredients'] or '')[:300]}",
            f"  營養成分: {(r['nutrition_text'] or '')[:300]}",
        ]
    return "\n".join(parts)


def _squash(s: str) -> str:
    return re.sub(r"\s+", "", nutrition.normalize(s or ""))


# the field names answer_prompt puts before each text: ours, not the filing's
FIELD_PREFIX_RE = re.compile(r"^\s*(品名|原料|營養成分|種類|適用)\s*[:：]\s*")


def check_answer(a: Answer, rows: list[dict]) -> list[str]:
    """Reasons to refuse the answer; empty when it is grounded in the results."""
    by_id = {r["food_id"]: r for r in rows[:ANSWER_TOP]}
    # product names are the filing's words (處方 is in 920 names): only our own words count
    names = sorted((r["name"] for r in by_id.values() if r["name"]), key=len, reverse=True)
    problems = []
    for text in [a.summary] + [p.reason for p in a.picks]:
        for name in names:
            text = text.replace(name, "")
        if m := CLAIM_RE.search(text):
            problems.append(f"出現療效或疾病說法「{m.group(0)}」")
    for p in a.picks:
        r = by_id.get(p.food_id)
        if r is None:
            problems.append(f"{p.food_id} 不在檢索結果裡")
            continue
        # every filing field the prompt showed counts (live: quotes from 適用 were real)
        shown = ("name", "item_type", "suitable_for", "ingredients", "nutrition_text")
        filing = "\n".join(_squash(r[f] or "") for f in shown)
        quote = FIELD_PREFIX_RE.sub("", p.quote)
        if not quote.strip() or _squash(quote) not in filing:
            problems.append(f"{p.food_id} 的引用「{p.quote}」不在申報原文裡")
    return problems


def answer(question: str, rows: list[dict], usage: dict | None = None) -> Answer:
    return llm.ask_json(answer_prompt(question, rows), Answer, system=ANSWER_SYSTEM, usage=usage)


# ── the whole thing, cached ──────────────────────────────────────────────


def _key(question: str) -> str:
    """The question under the parse prompt in use: a changed prompt is a new key, so no
    condition read by an older prompt is served."""
    text = f"{PARSE_SYSTEM}\n\n{normalize_question(question)}"
    return hashlib.sha256(text.encode()).hexdigest()


def parse_cached(conn: psycopg.Connection, question: str, usage: dict | None = None) -> Conditions:
    """The conditions the site would use for this question: from the cache when it has
    been asked before, otherwise parsed once and cached (without an answer)."""
    question = normalize_question(question)
    key = _key(question)
    row = conn.execute(
        "SELECT conditions FROM search.nl_query WHERE question_key = %s", (key,)
    ).fetchone()
    if row:
        return Conditions.model_validate(row[0])
    u: dict = {}
    c = parse(question, u)
    conn.execute(
        """
        INSERT INTO search.nl_query (question_key, question, conditions, model,
                                     prompt_tokens, completion_tokens)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (question_key) DO NOTHING
        """,
        (key, question, json.dumps(c.model_dump(), ensure_ascii=False), llm.model_name(),
         u.get("prompt_tokens", 0), u.get("completion_tokens", 0)),
    )  # fmt: skip
    if usage is not None:
        for k, v in u.items():
            usage[k] = usage.get(k, 0) + v
    return c


def search(
    conn: psycopg.Connection,
    question: str,
    embed=None,
    with_answer: bool = True,
    limit: int = DEFAULT_LIMIT,
) -> dict:
    """Parse (cached), retrieve (always fresh), answer (cached for the same results).

    `embed` turns text into a vector, or is None when there are no embeddings: the
    semantic part is then shown but not used for ranking, and the page says so.
    """
    question = normalize_question(question)
    key = _key(question)
    cached = conn.execute(
        "SELECT conditions, answer, answer_for FROM search.nl_query WHERE question_key = %s",
        (key,),
    ).fetchone()
    usage: dict = {}
    if cached:
        conditions = Conditions.model_validate(cached[0])
    else:
        conditions = parse(question, usage)
    vector = embed(conditions.semantic, usage) if (embed and conditions.semantic) else None
    found = retrieve(conn, conditions, vector, limit)
    ids = [r["food_id"] for r in found["rows"][:ANSWER_TOP]]

    result_answer, problems = None, []
    if with_answer and ids:
        if cached and cached[2] == ids and cached[1] is not None:
            result_answer = Answer.model_validate(cached[1])
        else:
            try:
                result_answer = answer(question, found["rows"], usage)
            except llm.LLMFormatError as exc:
                # the results come from SQL and stand on their own; only the text is lost
                problems = [f"說明的格式不對：{exc}"]
        if result_answer is not None:
            problems = check_answer(result_answer, found["rows"])

    conn.execute(
        """
        INSERT INTO search.nl_query (question_key, question, conditions, answer, answer_for,
                                     model, prompt_tokens, completion_tokens)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (question_key) DO UPDATE
           SET conditions = excluded.conditions,
               model = CASE WHEN excluded.model = 'cache' THEN search.nl_query.model
                            ELSE excluded.model END,
               answer = coalesce(excluded.answer, search.nl_query.answer),
               answer_for = coalesce(excluded.answer_for, search.nl_query.answer_for),
               prompt_tokens = search.nl_query.prompt_tokens + excluded.prompt_tokens,
               completion_tokens = search.nl_query.completion_tokens + excluded.completion_tokens,
               asked = search.nl_query.asked + 1,
               last_asked = now()
        """,
        (
            key,
            question,
            json.dumps(conditions.model_dump(), ensure_ascii=False),
            json.dumps(result_answer.model_dump(), ensure_ascii=False) if result_answer else None,
            json.dumps(ids) if result_answer else None,
            llm.model_name() if usage.get("calls") else "cache",
            usage.get("prompt_tokens", 0),
            usage.get("completion_tokens", 0),
        ),
    )
    return {
        "question": question,
        "conditions": conditions,
        "described": describe(conditions),
        "rows": found["rows"],
        "total": found["total"],
        "answer": None if problems else result_answer,
        "answer_problems": problems,
        "semantic_used": vector is not None,
        "usage": usage,
    }
