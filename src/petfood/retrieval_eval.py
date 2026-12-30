"""Retrieval eval (slice 10): how good is the ranking, and is "conditions first" worth it.

Seven systems answer the same questions (evals/nl_search_gold.jsonl, minus the ones the
site says it cannot do) and each keeps its top 20:

    A   vector only: the whole question's embedding against every product
    B   keywords only: BM25 over bigrams (no dictionary)
    B2  keywords only: BM25 over jieba with the vocabulary mined from the products
    C   A and B fused by reciprocal rank fusion (k = 60)
    D0  the site's conditions in SQL, default order (no vector)
    D   the site: conditions in SQL, the fuzzy part ranked by vector similarity
    E   D's top 50 reranked by a cross-encoder, when there is a fuzzy part and no sort

Judging (docs/research/2026-12-23-retrieval-eval.md §3, §4):
- The pool is the union of every system's top 20, so every system's top 10 is judged.
- rule: a product that breaks a hard condition of the gold answer (wrong species, has
  the excluded ingredient, ...) is grade 0, checked by `nlsearch_eval.violations`. An
  LLM shown a question that says "不要魚" and a fish product tends to call it relevant
  because the words match; the rule takes that out of its hands.
- llm: every other pooled pair, graded 0/1/2 by the LLM with its own prompt (not the
  search's prompts).
- human: a stratified sample graded blind by hand on /label; it measures how far
  the rule and the LLM can be trusted (weighted kappa with a per-question bootstrap).

Scores use rule + llm grades. Gold questions are not edited to make a system look
better; a doubtful one is flagged for a person to decide.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import statistics
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel

from petfood import catalog, embeddings, ir_metrics, lexical, llm, nlsearch, nlsearch_eval
from petfood.nlsearch import Conditions

SYSTEMS = {
    "A": "只用向量：整句問題的向量，在全部商品裡找最像的",
    "B": "只用關鍵字：BM25，中文兩字一組（不用詞典）",
    "B2": "只用關鍵字：BM25，jieba＋從商品整理出的詞彙",
    "C": "向量＋關鍵字：A 和 B 用 RRF 合併",
    "D0": "條件篩選（SQL），不用向量",
    "D": "條件篩選＋模糊需求用向量排序（網站現在的做法）",
    "E": "D 的前 50 筆用 reranker 重排（有模糊需求、沒有指定排序時）",
}
DEPTH = 20  # each system's list, and the pool depth
CUTOFF = 10  # every reported metric is @10: all of it is in the pool
CANDIDATES = 100  # A's and B's lists fused into C
RERANK_CANDIDATES = 50
RRF_K = 60
# decided before any result was seen (survey §3.6): each answers one question
COMPARISONS = [
    ("C", "A"),  # does adding keywords help vectors?
    ("C", "B"),  # does adding vectors help keywords?
    ("B2", "B"),  # does a dictionary beat bigrams?
    ("D", "C"),  # conditions first vs. the usual hybrid RAG
    ("D", "D0"),  # does vector ranking help after the filter?
    ("E", "D"),  # does the reranker help?
]
JUDGE_PROMPT_VERSION = "v2"  # v2: what the ingredient list leaves out is not in it
# LLM judges by name. Scores use one; the other is kept to compare with the human labels.
# Claude scores: it is not the model that parsed the question.
SCORING_JUDGE = "llm:claude"
LLM_JUDGES = ("llm:claude", "llm:openai")
HUMAN_PER_QUESTION = 4
# how much of a long field the judge sees; the /label page shows a person the same
INGREDIENT_CHARS = 400
NUTRITION_CHARS = 300


def questions() -> list[dict]:
    """Gold questions the site can answer (has_unsupported ones are left out: there is
    no right product for 「哪個牌子的貓砂最好」)."""
    return [g for g in nlsearch_eval.load_gold() if not g["expected"].get("has_unsupported")]


def gold_conditions(expected: dict) -> Conditions:
    return Conditions.model_validate(
        {k: v for k, v in expected.items() if not k.startswith("has_")}
    )


# ── the corpus and the keyword indexes ───────────────────────────────────


@dataclass
class Corpus:
    ids: list[str]
    texts: list[str]  # what is embedded and indexed: embeddings.text_for
    names: list[str]
    ingredients: list[str]

    def text(self, food_id: str) -> str:
        return self.texts[self._pos[food_id]]

    def __post_init__(self):
        self._pos = {f: i for i, f in enumerate(self.ids)}


def load_corpus(conn: psycopg.Connection) -> Corpus:
    rows = conn.execute(
        "SELECT food_id, name, item_type, suitable_for, ingredients FROM core.product_public"
        " ORDER BY food_id"
    ).fetchall()
    return Corpus(
        ids=[r[0] for r in rows],
        texts=[embeddings.text_for(*r[1:]) for r in rows],
        names=[r[1] or "" for r in rows],
        ingredients=[r[4] or "" for r in rows],
    )


def vocabulary(corpus: Corpus) -> dict[str, int]:
    """B2's added words: common ingredient items, and words discovered in names."""
    words = lexical.discover_words(corpus.names)
    words.update(lexical.ingredient_vocabulary(corpus.ingredients))
    return words


def build_indexes(
    corpus: Corpus,
    root: Path,
    dictionary_tokenizer: Callable[[dict[str, int]], lexical.Tokenizer] | None = None,
    on_step: Callable[[str], None] | None = None,
) -> dict[str, lexical.Bm25Index]:
    """B's and B2's indexes, cached under root/index by what they were built from."""
    say = on_step or (lambda s: None)

    def cached(name: str, tokenize: lexical.Tokenizer, recipe: str) -> lexical.Bm25Index:
        folder = (
            root / "index" / f"bm25-{name}-{lexical.corpus_key(corpus.ids, corpus.texts, recipe)}"
        )
        if (folder / "ids.json").exists():
            say(f"{name}: loading {folder}")
            return lexical.Bm25Index.load(folder, tokenize)
        say(f"{name}: building over {len(corpus.ids):,} products")
        index = lexical.Bm25Index.build(corpus.ids, corpus.texts, tokenize)
        folder.mkdir(parents=True, exist_ok=True)
        index.save(folder)
        return index

    words = vocabulary(corpus)
    say(f"B2 vocabulary: {len(words):,} words")
    if dictionary_tokenizer is None:
        base = lexical.zh_tw_dictionary(root / "lexical")

        def dictionary_tokenizer(w):
            return lexical.DictionaryTokenizer(base, w)

    return {
        "B": cached("bigram", lexical.bigram_tokens, "bigram-v1"),
        "B2": cached(
            "jieba", dictionary_tokenizer(words), f"jieba-zh_TW-v1-{lexical.words_key(words)}"
        ),
    }


# ── the systems ──────────────────────────────────────────────────────────


def vector_search(conn: psycopg.Connection, vector: list[float], k: int) -> list[tuple[str, float]]:
    """Exact cosine search over every current product's vector."""
    if not embeddings.table_ready(conn):
        raise RuntimeError("還沒有商品向量，A 和 C 跑不了：先跑 `petfood embed --all`")
    rows = conn.execute(
        """
        SELECT e.food_id, 1 - (e.embedding <=> %(v)s::halfvec)
          FROM search.product_embedding e JOIN core.product_public p USING (food_id)
         ORDER BY e.embedding <=> %(v)s::halfvec, e.food_id
         LIMIT %(k)s
        """,
        {"v": str(vector), "k": k},
    ).fetchall()
    return [(r[0], float(r[1])) for r in rows]


def rrf(lists: list[list[str]], k: int = RRF_K) -> list[tuple[str, float]]:
    """Reciprocal rank fusion: sum of 1 / (k + rank) over the lists; ties by id."""
    score: dict[str, float] = defaultdict(float)
    for ranked in lists:
        for rank, doc in enumerate(ranked, start=1):
            score[doc] += 1 / (k + rank)
    return sorted(score.items(), key=lambda x: (-x[1], x[0]))


def _sql_ranking(conn, c: Conditions, vector, limit) -> tuple[list[tuple[str, float | None]], int]:
    sql, params = nlsearch.build_sql(c, vector, limit)
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(sql, params).fetchall()
    total = rows[0]["total"] if rows else 0
    return [(r["food_id"], r["similarity"]) for r in rows], total


@dataclass
class Step:
    ranking: list[tuple[str, float | None]]
    seconds: float
    tokens: dict
    detail: dict


def run_question(
    conn: psycopg.Connection,
    question: str,
    systems: list[str],
    corpus: Corpus,
    indexes: dict[str, lexical.Bm25Index],
    embed: Callable[[str, dict], list[float]],
    parse: Callable[[psycopg.Connection, str, dict], Conditions],
    rerank: Callable[[str, list[str]], list[float]],
) -> tuple[dict[str, Step], dict]:
    """Every requested system's top DEPTH for one question (C needs A and B, E needs D),
    and the tokens actually spent. Each Step's tokens are what that system costs on its
    own (C includes A's embedding, E includes D's parse), so summing Steps would count
    a shared call several times."""
    need = set(systems)
    if "C" in need:
        need |= {"A", "B"}
    if "E" in need:
        need |= {"D"}
    out: dict[str, Step] = {}
    spent: dict = {}

    def add(u: dict) -> None:
        for k, v in u.items():
            spent[k] = spent.get(k, 0) + v

    if "A" in need:
        t, u = time.perf_counter(), {}
        hits = vector_search(conn, embed(question, u), CANDIDATES)
        out["A"] = Step(hits, time.perf_counter() - t, u, {})
        add(u)
    for name in ("B", "B2"):
        if name in need:
            t = time.perf_counter()
            hits = indexes[name].search(question, CANDIDATES)
            out[name] = Step(
                hits, time.perf_counter() - t, {}, {"tokens": indexes[name].tokenize(question)}
            )
    if "C" in need:
        t = time.perf_counter()
        fused = rrf([[d for d, _ in out["A"].ranking], [d for d, _ in out["B"].ranking]])
        seconds = out["A"].seconds + out["B"].seconds + time.perf_counter() - t
        out["C"] = Step(fused, seconds, out["A"].tokens, {})

    if need & {"D0", "D", "E"}:
        parse_usage: dict = {}
        t = time.perf_counter()
        c = parse(conn, question, parse_usage)
        parse_seconds = time.perf_counter() - t
        add(parse_usage)
        detail = {
            "conditions": c.model_dump(exclude_defaults=True),
            "parse_seconds": round(parse_seconds, 3),
            "parse_tokens": parse_usage,
            # a cached parse makes no LLM call: its time and tokens are not a live query's
            "parse_cached": not parse_usage,
        }
        if "D0" in need:
            t = time.perf_counter()
            ranking, total = _sql_ranking(conn, c, None, DEPTH)
            out["D0"] = Step(
                ranking,
                parse_seconds + time.perf_counter() - t,
                parse_usage,
                {**detail, "total": total},
            )
        if "D" in need:
            t, u = time.perf_counter(), dict(parse_usage)
            vector = embed(c.semantic, u) if c.semantic else None
            add({k: v - parse_usage.get(k, 0) for k, v in u.items()})
            ranking, total = _sql_ranking(conn, c, vector, max(DEPTH, RERANK_CANDIDATES))
            seconds = parse_seconds + time.perf_counter() - t
            out["D"] = Step(ranking, seconds, u, {**detail, "total": total})
        if "E" in need:
            d = out["D"]
            if c.semantic and not c.sort and d.ranking:
                t = time.perf_counter()
                ids = [f for f, _ in d.ranking[:RERANK_CANDIDATES]]
                s = rerank(question, [corpus.text(f) for f in ids])
                ranked = sorted(zip(ids, s, strict=True), key=lambda x: (-x[1], x[0]))
                out["E"] = Step(ranked, d.seconds + time.perf_counter() - t, d.tokens,
                                {**d.detail, "reranked": len(ids)})  # fmt: skip
            else:
                out["E"] = Step(d.ranking, d.seconds, d.tokens, {**d.detail, "reranked": 0})
    return {s: out[s] for s in systems}, spent


def save_run(conn: psycopg.Connection, question: str, results: dict[str, Step]) -> None:
    """Replace this question's rows for these systems: a rerun gives one set of rows."""
    with conn.transaction():
        for system, step in results.items():
            conn.execute(
                "DELETE FROM search.eval_run WHERE question = %s AND system = %s",
                (question, system),
            )
            conn.execute(
                "INSERT INTO search.eval_run (question, system, seconds, tokens, detail)"
                " VALUES (%s, %s, %s, %s, %s)",
                (question, system, step.seconds, json.dumps(step.tokens),
                 json.dumps(step.detail, ensure_ascii=False)),
            )  # fmt: skip
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO search.eval_ranking (question, system, rank, food_id, score)"
                    " VALUES (%s, %s, %s, %s, %s)",
                    [
                        (question, system, i, f, s)
                        for i, (f, s) in enumerate(step.ranking[:DEPTH], 1)
                    ],
                )


def run(
    conn: psycopg.Connection,
    systems: list[str],
    corpus: Corpus,
    indexes: dict[str, lexical.Bm25Index],
    embed: Callable[[str, dict], list[float]],
    parse: Callable[[psycopg.Connection, str, dict], Conditions] | None = None,
    rerank: Callable[[str, list[str]], list[float]] | None = None,
    limit: int | None = None,
    on_question: Callable[[str, dict[str, Step]], None] | None = None,
) -> dict:
    """Run the systems over the eval questions; returns the tokens spent."""
    parse = parse or nlsearch.parse_cached
    if rerank is None:
        from petfood import rerank as rr

        rerank = rr.scores
    usage: dict = {}
    for g in questions()[:limit]:
        results, spent = run_question(
            conn, g["question"], systems, corpus, indexes, embed, parse, rerank
        )
        save_run(conn, g["question"], results)
        for k, v in spent.items():
            usage[k] = usage.get(k, 0) + v
        if on_question:
            on_question(g["question"], results)
    return usage


# ── judging ──────────────────────────────────────────────────────────────


def pool(conn: psycopg.Connection) -> list[tuple[str, str]]:
    """(question, food_id) for every product in any system's top DEPTH, stable order."""
    order = {g["question"]: i for i, g in enumerate(questions())}
    rows = conn.execute(
        "SELECT DISTINCT question, food_id FROM search.eval_ranking WHERE rank <= %s", (DEPTH,)
    ).fetchall()
    return sorted(((q, f) for q, f in rows if q in order), key=lambda x: (order[x[0]], x[1]))


def _product(conn, food_id: str) -> dict | None:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            """
            SELECT p.food_id, p.name, p.item_type, p.suitable_for, p.ingredients,
                   p.nutrition_text, pv.version_id
              FROM core.product_public p
              JOIN core.product_version pv ON pv.food_id = p.food_id AND pv.is_current
             WHERE p.food_id = %s
            """,
            (food_id,),
        ).fetchone()


def label_by_rules(conn: psycopg.Connection) -> int:
    """Grade 0 for every pooled pair that breaks a gold hard condition. Recomputed in
    full each time, so a product that was fixed loses its stale 0."""
    gold = {g["question"]: gold_conditions(g["expected"]) for g in questions()}
    pairs = pool(conn)
    found = []
    for q, f in pairs:
        row = _product(conn, f)
        if row is None:  # taken off the market since the run: nothing to judge
            continue
        if broken := nlsearch_eval.violations(conn, gold[q], row):
            found.append((q, f, ",".join(broken), row["version_id"]))
    with conn.transaction():
        conn.execute("DELETE FROM search.relevance_label WHERE judge = 'rule'")
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO search.relevance_label (question, food_id, judge, grade, reason,"
                " model, version_id) VALUES (%s, %s, 'rule', 0, '違反明確條件', %s, %s)",
                found,
            )
    return len(found)


class Judgment(BaseModel):
    grade: Literal[0, 1, 2]
    reason: str


JUDGE_SYSTEM = """你是寵物食品搜尋的相關性評分員。飼主用一句話找商品，你判斷一個商品對這句話有多相關。只根據列出的申報原文判斷，不用常識補上原文沒寫的事。

評分：
- 2＝符合：符合這句話的每一個要求。
- 1＝部分符合：明確的要求（物種、種類、年齡、要有或不要的原料、數字）都符合，但模糊的需求（例如挑嘴、軟一點、小顆粒、適口性）只有部分符合，或從原文看不出是否符合。
- 0＝不符合：違反任何一個明確的要求（例如問貓卻只適用狗、問乾糧卻是零食、說不要魚卻含魚或魚油），或跟這句話無關。

注意：
- 品名或原料剛好有問句裡的字，不代表符合。例如「不要魚」的問句，含魚的商品是 0。
- 「不要X」「不含X」：原料清單裡沒有列出 X（包括 X 做的油、粉、萃取物），就算不含 X，不需要商品另外寫「不含X」。
- 「以上」「以下」是保證值，不是實際含量；沒標示的營養素不能當成低。
- 有「低X」「高X」這類需求時，參考題目給的中位數：標示值明顯優於中位數算 2，接近中位數算 1，沒有標示或比中位數差算 0。
- reason 用一句話說明依據。"""


def judge_prompt(question: str, row: dict, reference: str | None) -> str:
    lines = [f"飼主的話：{question}"]
    if reference:
        lines.append(f"參考：{reference}")
    lines += [
        "",
        "商品的申報原文：",
        f"品名：{row['name'] or ''}",
        f"種類：{row['item_type'] or ''}",
        f"適用：{row['suitable_for'] or ''}",
        f"原料：{(row['ingredients'] or '')[:INGREDIENT_CHARS]}",
        f"營養成分：{(row['nutrition_text'] or '')[:NUTRITION_CHARS]}",
    ]
    return "\n".join(lines)


def sort_reference(conn: psycopg.Connection, expected: dict) -> str | None:
    """For a 「低X」/「高X」 question: the median stated value among the products that meet
    the other conditions, so "low" has a yardstick."""
    sort = expected.get("sort")
    if not sort:
        return None
    c = gold_conditions({k: v for k, v in expected.items() if k != "sort"})
    sql, params = nlsearch.build_sql(c, None, 1_000_000)
    ids = [r[0] for r in conn.execute(sql, params).fetchall()]
    values = [
        float(r[0])
        for r in conn.execute(
            "SELECT per_100g FROM core.product_nutrient WHERE nutrient = %s AND food_id = ANY(%s)"
            " AND per_100g IS NOT NULL",
            (sort["nutrient"], ids),
        ).fetchall()
    ]
    label = catalog.NUTRIENT_LABEL[sort["nutrient"]]
    if not values:
        return f"符合其他條件的商品都沒有標示{label}"
    return (
        f"符合其他條件的 {len(ids):,} 個商品裡，{len(values):,} 個有標示{label}，"
        f"中位數是每 100 公克 {statistics.median(values):g}"
    )


def to_judge(conn: psycopg.Connection, judge: str = SCORING_JUDGE) -> list[tuple[str, str]]:
    """Pooled pairs with no rule 0 and no grade from this judge with the current prompt."""
    done = {
        (q, f)
        for q, f in conn.execute(
            "SELECT question, food_id FROM search.relevance_label"
            " WHERE judge = 'rule' OR (judge = %s AND prompt_version = %s)",
            (judge, JUDGE_PROMPT_VERSION),
        ).fetchall()
    }
    return [p for p in pool(conn) if p not in done]


Ask = Callable[[str, dict], Judgment]


def default_ask(judge: str) -> tuple[Ask, str]:
    """The call and the model name for a judge."""
    if judge == "llm:claude":
        from petfood import claude_cli

        def ask_claude(prompt: str, u: dict) -> Judgment:
            return claude_cli.ask_json(prompt, Judgment, system=JUDGE_SYSTEM, usage=u)

        return ask_claude, claude_cli.MODEL
    if judge == "llm:openai":

        def ask_openai(prompt: str, u: dict) -> Judgment:
            return llm.ask_json(prompt, Judgment, system=JUDGE_SYSTEM, usage=u)

        return ask_openai, llm.model_name()
    raise ValueError(f"unknown judge {judge!r}: one of {', '.join(LLM_JUDGES)}")


def judge(
    conn: psycopg.Connection,
    limit: int | None,
    name: str = SCORING_JUDGE,
    ask: Ask | None = None,
    model: str | None = None,
    workers: int = 1,
    on_pair: Callable[[str, str, Judgment], None] | None = None,
) -> dict:
    """Grades from one LLM judge for up to `limit` pairs, `workers` calls at a time.
    Each grade is saved as it comes; on the first failed call the rest are dropped
    and the error is raised, so a rerun carries on where it stopped. Returns tokens."""
    if ask is None:
        ask, model = default_ask(name)
    gold = {g["question"]: g["expected"] for g in questions()}
    references: dict[str, str | None] = {}
    jobs = []
    for q, f in to_judge(conn, name)[:limit]:
        row = _product(conn, f)
        if row is None:
            continue
        if q not in references:
            references[q] = sort_reference(conn, gold[q])
        jobs.append((q, f, row["version_id"], judge_prompt(q, row, references[q])))

    failed = threading.Event()  # set by the first failed call; later calls are not made

    def call(prompt: str) -> tuple[Judgment, dict] | None:
        if failed.is_set():
            return None
        u: dict = {}
        try:
            return ask(prompt, u), u
        except BaseException:
            failed.set()
            raise

    usage: dict = {}
    with ThreadPoolExecutor(max_workers=workers) as pool_:
        futures = {pool_.submit(call, prompt): (q, f, v) for q, f, v, prompt in jobs}
        try:
            for fut in as_completed(futures):
                if (done := fut.result()) is None:
                    continue
                j, u = done
                q, f, version_id = futures[fut]
                for k, n in u.items():
                    usage[k] = usage.get(k, 0) + n
                conn.execute(
                    """
                    INSERT INTO search.relevance_label (question, food_id, judge, grade, reason,
                                                        model, prompt_version, version_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (question, food_id, judge) DO UPDATE
                       SET grade = excluded.grade, reason = excluded.reason,
                           model = excluded.model, prompt_version = excluded.prompt_version,
                           version_id = excluded.version_id, labeled_at = now()
                    """,
                    (q, f, name, j.grade, j.reason, model, JUDGE_PROMPT_VERSION, version_id),
                )
                if on_pair:
                    on_pair(q, f, j)
        except BaseException:
            failed.set()
            pool_.shutdown(wait=True, cancel_futures=True)
            raise
    return usage


# ── the human sample ─────────────────────────────────────────────────────


LEXICAL, CONDITIONS = ("A", "B", "B2", "C"), ("D0", "D", "E")


def sample_human(
    conn: psycopg.Connection, per_question: int = HUMAN_PER_QUESTION, seed: int = 0
) -> int:
    """Pick the pairs a person grades, once: per question one from a text-only
    system's top 10, one from a conditions system's top 10, the rest from the whole
    pool. Fixed seed, so the same pool gives the same sample. Returns tasks added."""
    if conn.execute("SELECT EXISTS (SELECT 1 FROM search.human_task)").fetchone()[0]:
        return 0
    tops: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for q, s, f in conn.execute(
        "SELECT question, system, food_id FROM search.eval_ranking WHERE rank <= %s", (CUTOFF,)
    ).fetchall():
        tops[q][s].add(f)
    by_q: dict[str, list[str]] = defaultdict(list)
    for q, f in pool(conn):
        by_q[q].append(f)
    tasks = []
    for g in questions():
        q = g["question"]
        rng = random.Random(f"{seed}:{hashlib.sha256(q.encode()).hexdigest()}")
        chosen: list[tuple[str, str]] = []
        for stratum, group in (("text-top10", LEXICAL), ("conditions-top10", CONDITIONS)):
            cands = sorted(set().union(*(tops[q][s] for s in group)) - {f for f, _ in chosen})
            if cands:
                chosen.append((rng.choice(cands), stratum))
        rest = sorted(set(by_q[q]) - {f for f, _ in chosen})
        for f in rng.sample(rest, min(per_question - len(chosen), len(rest))):
            chosen.append((f, "pool"))
        rng.shuffle(chosen)
        tasks += [(q, f, s) for f, s in chosen]
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO search.human_task (question, food_id, ord, stratum) VALUES (%s, %s, %s, %s)",
            [(q, f, i, s) for i, (q, f, s) in enumerate(tasks, 1)],
        )
    return len(tasks)


def next_task(conn: psycopg.Connection) -> dict | None:
    """The first sampled pair not yet graded by hand, with the product to show and,
    for a 「低X」/「高X」 question, the same median the LLM judge is given. A product
    taken off the market since the sample is skipped: there is nothing to show."""
    row = conn.execute(
        """
        SELECT t.ord, t.question, t.food_id
          FROM search.human_task t
          JOIN core.product_public p USING (food_id)
          LEFT JOIN search.relevance_label l
                 ON l.question = t.question AND l.food_id = t.food_id AND l.judge = 'human'
         WHERE l.food_id IS NULL
         ORDER BY t.ord LIMIT 1
        """
    ).fetchone()
    if row is None:
        return None
    gold = {g["question"]: g["expected"] for g in questions()}
    return {
        "ord": row[0],
        "question": row[1],
        "product": _product(conn, row[2]),
        "reference": sort_reference(conn, gold[row[1]]) if row[1] in gold else None,
    }


def task_progress(conn: psycopg.Connection) -> tuple[int, int]:
    return conn.execute(
        """
        SELECT count(l.food_id), count(*) FROM search.human_task t
          JOIN core.product_public p USING (food_id)
          LEFT JOIN search.relevance_label l
                 ON l.question = t.question AND l.food_id = t.food_id AND l.judge = 'human'
        """
    ).fetchone()


def save_human(conn: psycopg.Connection, question: str, food_id: str, grade: int) -> None:
    if grade not in (0, 1, 2):
        raise ValueError(f"grade must be 0, 1 or 2: {grade!r}")
    task = conn.execute(
        "SELECT 1 FROM search.human_task WHERE question = %s AND food_id = %s", (question, food_id)
    ).fetchone()
    if task is None:
        raise ValueError("這一對不在人工標註清單裡")
    row = _product(conn, food_id)
    conn.execute(
        """
        INSERT INTO search.relevance_label (question, food_id, judge, grade, version_id)
        VALUES (%s, %s, 'human', %s, %s)
        ON CONFLICT (question, food_id, judge) DO UPDATE
           SET grade = excluded.grade, version_id = excluded.version_id, labeled_at = now()
        """,
        (question, food_id, grade, row["version_id"] if row else None),
    )


def undo_last_human(conn: psycopg.Connection) -> None:
    conn.execute(
        """
        DELETE FROM search.relevance_label
         WHERE judge = 'human'
           AND (question, food_id) = (
               SELECT question, food_id FROM search.relevance_label
                WHERE judge = 'human' ORDER BY labeled_at DESC LIMIT 1)
        """
    )


# ── scores ───────────────────────────────────────────────────────────────


def labels(conn: psycopg.Connection) -> dict[str, dict[str, dict[str, int]]]:
    """judge -> question -> food_id -> grade."""
    out: dict = defaultdict(lambda: defaultdict(dict))
    for q, f, j, g in conn.execute(
        "SELECT question, food_id, judge, grade FROM search.relevance_label"
    ).fetchall():
        out[j][q][f] = g
    return out


def qrels(conn: psycopg.Connection) -> dict[str, dict[str, int]]:
    """The grades scores use: the rule's 0 where a hard condition is broken, otherwise
    the LLM's grade. Pairs with neither stay unjudged (and show in Judged@10)."""
    out: dict[str, dict[str, int]] = defaultdict(dict)
    # only the current prompt's grades: a partial rerun must not mix two prompts
    for q, f, g in conn.execute(
        "SELECT question, food_id, grade FROM search.relevance_label"
        " WHERE judge = %s AND prompt_version = %s",
        (SCORING_JUDGE, JUDGE_PROMPT_VERSION),
    ).fetchall():
        out[q][f] = g
    for q, grades in labels(conn)["rule"].items():
        out[q].update(grades)
    return out


def rankings(conn: psycopg.Connection) -> dict[str, dict[str, list[str]]]:
    """system -> question -> ranked food ids."""
    out: dict = defaultdict(dict)
    for q, s, ids in conn.execute(
        "SELECT question, system, array_agg(food_id ORDER BY rank) FROM search.eval_ranking"
        " GROUP BY question, system"
    ).fetchall():
        out[s][q] = list(ids)
    return out


def per_question(ranked: list[str], grades: dict[str, int], rule_zero: set[str]) -> dict:
    top = ranked[:CUTOFF]
    return {
        "ndcg": ir_metrics.ndcg(ranked, grades, CUTOFF),
        "ndcg_exp": ir_metrics.ndcg(ranked, grades, CUTOFF, gain="exp"),
        "p": ir_metrics.precision(ranked, grades, CUTOFF, min_grade=2),
        "p_lenient": ir_metrics.precision(ranked, grades, CUTOFF, min_grade=1),
        "mrr": ir_metrics.reciprocal_rank(ranked, grades, CUTOFF, min_grade=2),
        "violation": (sum(f in rule_zero for f in top) / len(top)) if top else 0.0,
        "judged": ir_metrics.judged_at_k(ranked, grades, CUTOFF),
        "returned": len(top),
    }


SUBSETS = {
    "all": lambda e: True,
    "fuzzy": lambda e: bool(e.get("has_semantic")),
    "negation": lambda e: bool(e.get("exclude_groups") or e.get("exclude_terms")),
    "numbers": lambda e: bool(e.get("nutrients") or e.get("sort")),
}
SUBSET_LABEL = {
    "all": "全部",
    "fuzzy": "有模糊需求",
    "negation": "有排除條件",
    "numbers": "有數字或排序",
}


def report(conn: psycopg.Connection, n_perm: int = 100_000, n_boot: int = 2000) -> dict:
    gold = {g["question"]: g["expected"] for g in questions()}
    grades = qrels(conn)
    lab = labels(conn)
    ranks = rankings(conn)
    systems = [s for s in SYSTEMS if s in ranks]

    scores = {
        s: {q: per_question(ranks[s].get(q, []), grades.get(q, {}), set(lab["rule"].get(q, {})))
            for q in gold}
        for s in systems
    }  # fmt: skip
    table = {}
    for subset, keep in SUBSETS.items():
        qs = [q for q, e in gold.items() if keep(e)]
        table[subset] = {
            "questions": len(qs),
            "systems": {
                s: {m: statistics.fmean(scores[s][q][m] for q in qs) for m in scores[s][qs[0]]}
                for s in systems
            }
            if qs
            else {},
        }

    runs = conn.execute("SELECT system, seconds, tokens FROM search.eval_run").fetchall()
    cached_parse = conn.execute(
        "SELECT count(*) FROM search.eval_run WHERE system = 'D'"
        " AND (detail ->> 'parse_cached')::boolean"
    ).fetchone()[0]
    latency: dict = defaultdict(list)
    tokens: dict = defaultdict(lambda: defaultdict(int))
    for s, sec, tok in runs:
        latency[s].append(sec)
        for k, v in tok.items():
            tokens[s][k] += v
    speed = {
        s: {
            "p50": statistics.median(latency[s]),
            "p95": sorted(latency[s])[max(0, round(0.95 * len(latency[s])) - 1)],
            "tokens_per_query": {k: v / len(latency[s]) for k, v in tokens[s].items()},
        }
        for s in systems
    }

    qs = list(gold)
    tests = {}
    for a, b in COMPARISONS:
        if a in scores and b in scores:
            x = [scores[a][q]["ndcg"] for q in qs]
            y = [scores[b][q]["ndcg"] for q in qs]
            tests[f"{a} vs {b}"] = {
                "diff": statistics.fmean(x) - statistics.fmean(y),
                "p": ir_metrics.randomization_test(x, y, n=n_perm),
            }
    for name, p in ir_metrics.holm({k: v["p"] for k, v in tests.items()}).items():
        tests[name]["p_holm"] = p

    return {
        "table": table,
        "speed": speed,
        "cached_parse": cached_parse,
        "tests": tests,
        "agreement": agreement(lab, grades, n_boot),
        "pool": {
            "pairs": len(pool(conn)),
            "rule_zero": sum(len(v) for v in lab["rule"].values()),
            "llm": sum(len(v) for v in lab[SCORING_JUDGE].values()),
        },
        "systems": systems,
        "judges": judges(conn),
    }


def judges(conn: psycopg.Connection) -> dict[str, str]:
    """Each LLM judge that has grades: its model(s), prompt version(s) and pair counts."""
    out = {}
    for j in LLM_JUDGES:
        rows = conn.execute(
            "SELECT model, prompt_version, count(*) FROM search.relevance_label"
            " WHERE judge = %s GROUP BY 1, 2 ORDER BY 1, 2",
            (j,),
        ).fetchall()
        if rows:
            out[j] = "、".join(f"{m} {v} {n:,} 對" for m, v, n in rows)
    return out


def agreement(lab, final, n_boot: int = 2000) -> dict:
    """Human grades against the scores' grades, the LLM's, and the rule's."""
    human = lab["human"]
    out = {}
    for name, other in (("final", final), *((j, lab[j]) for j in LLM_JUDGES)):
        pairs: dict[str, tuple[list[int], list[int]]] = {}
        for q, grades in human.items():
            both = [(g, other[q][f]) for f, g in grades.items() if f in other.get(q, {})]
            if both:
                pairs[q] = ([h for h, _ in both], [o for _, o in both])
        x = [v for h, _ in pairs.values() for v in h]
        y = [v for _, o in pairs.values() for v in o]
        if not x:
            continue

        def quadratic(a, b):
            return ir_metrics.cohen_kappa(a, b, weights="quadratic")

        out[name] = {
            "n": len(x),
            "questions": len(pairs),
            "kappa_quadratic": quadratic(x, y),
            "kappa_quadratic_ci": ir_metrics.cluster_bootstrap(pairs, quadratic, n=n_boot),
            "kappa": ir_metrics.cohen_kappa(x, y),
            "kappa_binary": ir_metrics.cohen_kappa(
                [int(v >= 2) for v in x], [int(v >= 2) for v in y], categories=(0, 1)
            ),
            "alpha_ordinal": ir_metrics.krippendorff_alpha_ordinal(x, y),
            "confusion": ir_metrics.confusion(x, y),
            "exact": sum(a == b for a, b in zip(x, y, strict=True)) / len(x),
        }
    ruled = [
        (g, f, q)
        for q, grades in human.items()
        for f, g in grades.items()
        if f in lab["rule"].get(q, {})
    ]
    if ruled:
        out["rule"] = {"n": len(ruled), "human_zero": sum(g == 0 for g, _, _ in ruled)}
    return out


def render(r: dict) -> str:
    def f(x: float) -> str:
        # kappa is undefined when both sides used a single grade: say it, do not print nan
        return "無法計算" if math.isnan(x) else f"{x:.3f}"

    lines = [
        "# 檢索評估",
        "",
        f"標註池 {r['pool']['pairs']:,} 對：規則標 0 的 {r['pool']['rule_zero']:,}、LLM 標的 {r['pool']['llm']:,}",
        "",
    ]
    for subset, t in r["table"].items():
        if not t["systems"]:
            continue
        lines += [f"## {SUBSET_LABEL[subset]}（{t['questions']} 題）", "",
                  "| 做法 | nDCG@10 | P@10 | P@10（含部分符合） | MRR@10 | 違反條件 | Judged@10 |",
                  "|---|---|---|---|---|---|---|"]  # fmt: skip
        for s, m in t["systems"].items():
            lines.append(f"| {s} {SYSTEMS[s]} | {f(m['ndcg'])} | {f(m['p'])} | {f(m['p_lenient'])} | "
                         f"{f(m['mrr'])} | {m['violation']:.1%} | {m['judged']:.1%} |")  # fmt: skip
        lines.append("")
    lines += [
        "## 速度和成本（每題）",
        "",
        "| 做法 | p50 秒 | p95 秒 | token |",
        "|---|---|---|---|",
    ]
    for s, v in r["speed"].items():
        tok = "、".join(f"{k} {n:,.0f}" for k, n in v["tokens_per_query"].items() if n) or "0"
        lines.append(f"| {s} | {v['p50']:.3f} | {v['p95']:.3f} | {tok} |")
    if r["cached_parse"]:
        note = (
            f"D0、D、E 有 {r['cached_parse']} 題的問句解析是從快取讀出的："
            "這些題目的延遲和 token 不含呼叫 LLM 解析的部分，比實際查詢低。"
        )
        lines += ["", note]
    lines += ["", "## 兩兩比較（nDCG@10，以題目配對的排列檢定，Holm 校正）", "",
              "| 比較 | 差 | p | Holm 校正後 |", "|---|---|---|---|"]  # fmt: skip
    for name, t in r["tests"].items():
        lines.append(f"| {name} | {t['diff']:+.3f} | {t['p']:.4f} | {t['p_holm']:.4f} |")
    lines += ["", "## 人工標註的一致度", ""]
    a = r["agreement"]
    if not a:
        lines.append("還沒有人工標註。")
    names = {"final": f"人工 vs 計分用的標籤（規則＋{SCORING_JUDGE}）"}
    for j, info in r["judges"].items():
        names[j] = f"人工 vs {j}（{info}）"
    for name, label in names.items():
        if name in a:
            v = a[name]
            lo, hi = v["kappa_quadratic_ci"]
            summary = (
                f"**{label}**：{v['n']} 對、{v['questions']} 題；"
                f"加權 κ（quadratic）{f(v['kappa_quadratic'])}（95% 區間 {f(lo)}～{f(hi)}，以題目重抽）；"
                f"不加權 κ {f(v['kappa'])}；二元 κ（≥2 算相關）{f(v['kappa_binary'])}；"
                f"Krippendorff α（順序）{f(v['alpha_ordinal'])}；完全一樣 {v['exact']:.1%}"
            )
            lines += [summary, "", "| 人工＼對方 | 0 | 1 | 2 |", "|---|---|---|---|"]
            lines += [
                f"| {i} | " + " | ".join(map(str, row)) + " |"
                for i, row in enumerate(v["confusion"])
            ]
            lines.append("")
    if "rule" in a:
        lines.append(f"規則標 0 的商品，人工也給 0：{a['rule']['human_zero']}/{a['rule']['n']}")
    return "\n".join(lines)


def save_report(text: str, root: Path) -> Path:
    out = root / "reports" / f"retrieval-eval-{datetime.now():%Y%m%d-%H%M%S}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + "\n", encoding="utf-8")
    return out
