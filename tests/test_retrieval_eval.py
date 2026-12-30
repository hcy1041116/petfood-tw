"""Retrieval eval on a real test database with fake vectors, a fake LLM judge and a
fake reranker: what each system returns, how pairs are judged, the human sample
and the report."""

import pytest

from petfood import embeddings, lexical
from petfood import retrieval_eval as re_
from petfood.nlsearch import Conditions
from tests.test_embeddings import vec
from tests.test_load_open import product
from tests.test_rules import setup

PRODUCTS = [
    product("F1", fname="鮭魚成貓乾糧", fitem="乾飼糧", fmat="雞肉、鮭魚油、糙米",
            fnut="粗蛋白 32%以上\n水分 10%以下\n磷 1.2%", fusage1="成貓"),
    product("F2", fname="雞肉成貓乾糧 挑嘴配方", fitem="乾飼糧", fmat="雞肉、豌豆",
            fnut="粗蛋白 36%以上\n水分 8%以下\n磷 0.8%", fusage1="成貓"),
    product("F3", fname="火雞貓乾糧", fitem="乾飼糧", fmat="火雞肉、馬鈴薯",
            fnut="粗蛋白 40%以上\n水分 10%以下\n磷 1.0%", fusage1="貓"),
    product("F4", fname="鮪魚貓罐", fitem="罐頭", fmat="鮪魚", fnut="磷 0.2%", fusage1="貓"),
    product("F5", fname="雞肉狗乾糧", fitem="乾飼糧", fmat="雞肉", fnut="磷 0.5%", fusage1="犬"),
]  # fmt: skip

GOLD = [
    {"question": "貓乾糧 不要魚底",
     "expected": {"species": "cat", "item_types": ["乾飼糧"], "exclude_groups": ["fish"]}},
    {"question": "適合挑嘴的貓乾糧",
     "expected": {"species": "cat", "item_types": ["乾飼糧"], "has_semantic": True}},
    {"question": "標示磷低的貓乾糧",
     "expected": {"species": "cat", "item_types": ["乾飼糧"],
                  "sort": {"nutrient": "phosphorus", "direction": "asc"}}},
    {"question": "哪個牌子的貓砂最好", "expected": {"species": "cat", "has_unsupported": True}},
]  # fmt: skip

PARSED = {
    "貓乾糧 不要魚底": Conditions(species="cat", item_types=["乾飼糧"], exclude_groups=["fish"]),
    "適合挑嘴的貓乾糧": Conditions(species="cat", item_types=["乾飼糧"], semantic="挑嘴"),
    # a sort and a fuzzy part: the sort decides the order, and E must not undo it
    "標示磷低的貓乾糧": Conditions(
        species="cat",
        item_types=["乾飼糧"],
        sort={"nutrient": "phosphorus", "direction": "asc"},
        semantic="挑嘴",
    ),
}


def fake_parse(conn, question, usage):
    usage["prompt_tokens"] = usage.get("prompt_tokens", 0) + 100
    return PARSED[question]


def embed_one(text, usage):
    """Questions mentioning 挑嘴 point where 挑嘴 products do (see the db fixture)."""
    usage["embed_tokens"] = usage.get("embed_tokens", 0) + len(text)
    return vec(0) if "挑嘴" in text else vec(1)


def always(grade, reason="符合"):
    """A fake LLM judge that gives every pair the same grade."""
    calls = []

    def ask(prompt, usage):
        calls.append(prompt)
        usage["prompt_tokens"] = usage.get("prompt_tokens", 0) + 10
        usage["calls"] = usage.get("calls", 0) + 1
        return re_.Judgment(grade=grade, reason=reason)

    ask.calls = calls
    return ask


def judge_all(db, grade=2, reason="符合", name=re_.SCORING_JUDGE):
    return re_.judge(db, limit=None, name=name, ask=always(grade, reason), model="fake")


def reverse_rerank(query, texts):
    return [float(-i) for i in range(len(texts))][::-1]  # last becomes first


@pytest.fixture
def db(conn, tmp_path, monkeypatch):
    setup(conn, tmp_path, PRODUCTS)
    embeddings.build(conn, embeddings.pending(conn), embed=lambda texts, u: [
        vec(0) if "挑嘴" in t else vec(1) for t in texts])  # fmt: skip
    monkeypatch.setattr(re_.nlsearch_eval, "load_gold", lambda: GOLD)
    return conn


def run_all(db, systems=None):
    corpus = re_.load_corpus(db)
    indexes = {
        "B": lexical.Bm25Index.build(corpus.ids, corpus.texts, lexical.bigram_tokens),
        "B2": lexical.Bm25Index.build(corpus.ids, corpus.texts, lexical.bigram_tokens),
    }
    return re_.run(db, systems or list(re_.SYSTEMS), corpus, indexes, embed_one,
                   parse=fake_parse, rerank=reverse_rerank)  # fmt: skip


def ranking(db, question, system):
    return [r[0] for r in db.execute(
        "SELECT food_id FROM search.eval_ranking WHERE question = %s AND system = %s ORDER BY rank",
        (question, system)).fetchall()]  # fmt: skip


def test_rrf_sums_reciprocal_ranks():
    got = re_.rrf([["a", "b"], ["b", "c"]], k=60)
    assert [d for d, _ in got] == ["b", "a", "c"]
    assert got[0][1] == pytest.approx(1 / 62 + 1 / 61)


def test_unsupported_questions_are_left_out(db):
    assert [g["question"] for g in re_.questions()] == [g["question"] for g in GOLD[:3]]


def test_every_system_saves_a_ranking_and_a_rerun_replaces_it(db):
    run_all(db)
    first = db.execute("SELECT count(*) FROM search.eval_ranking").fetchone()[0]
    run_all(db)

    assert db.execute("SELECT count(*) FROM search.eval_run").fetchone()[0] == 3 * 7
    assert db.execute("SELECT count(*) FROM search.eval_ranking").fetchone()[0] == first


def test_the_run_total_counts_each_api_call_once(db):
    # parse: 3 questions x 100 tokens; embeddings: A embeds each question, D each
    # fuzzy part (挑嘴, 2 characters, in 2 questions). C reuses A and E reuses D.
    usage = run_all(db)
    question_chars = sum(len(g["question"]) for g in GOLD[:3])
    assert usage == {"prompt_tokens": 300, "embed_tokens": question_chars + 2 * 2}


def test_conditions_latency_includes_the_parse_and_a_cached_parse_is_flagged(db):
    import time

    def slow_cached_parse(conn, question, usage):
        time.sleep(0.05)  # no tokens: as when the parse comes from the cache
        return PARSED[question]

    corpus = re_.load_corpus(db)
    indexes = {"B": lexical.Bm25Index.build(corpus.ids, corpus.texts, lexical.bigram_tokens)}
    re_.run(db, ["D0", "D", "E"], corpus, indexes, embed_one, parse=slow_cached_parse,
            rerank=reverse_rerank)  # fmt: skip
    seconds = db.execute("SELECT min(seconds) FROM search.eval_run").fetchone()[0]
    assert seconds >= 0.05

    r = re_.report(db, n_perm=50, n_boot=20)
    assert r["cached_parse"] == 3
    assert "有 3 題的問句解析是從快取讀出的" in re_.render(r)


def test_conditions_systems_keep_only_products_that_meet_them(db):
    run_all(db)
    # F1 has fish oil, F4 is a can, F5 is for dogs
    for s in ("D0", "D", "E"):
        assert sorted(ranking(db, "貓乾糧 不要魚底", s)) == ["F2", "F3"]
    # the vector-only system has no idea of 不要
    assert set(ranking(db, "貓乾糧 不要魚底", "A")) == {"F1", "F2", "F3", "F4", "F5"}


def test_d_ranks_the_fuzzy_part_by_vector_and_e_reranks_it(db):
    run_all(db)
    assert ranking(db, "適合挑嘴的貓乾糧", "D")[0] == "F2"  # the only 挑嘴 product
    d = ranking(db, "適合挑嘴的貓乾糧", "D")
    assert ranking(db, "適合挑嘴的貓乾糧", "E") == d[::-1]  # the fake reranker reverses
    # no fuzzy part, or an explicit sort: E is D
    assert ranking(db, "標示磷低的貓乾糧", "E") == ranking(db, "標示磷低的貓乾糧", "D")
    assert ranking(db, "標示磷低的貓乾糧", "D") == ["F2", "F3", "F1"]  # 0.8, 1.0, 1.2


def test_keyword_systems_leave_out_products_sharing_no_token(db):
    run_all(db, ["B"])
    # 鮪魚貓罐's tokens (鮪魚, 魚貓, 貓罐, 罐頭, a lone 貓) share none with the question's
    assert "F4" not in ranking(db, "適合挑嘴的貓乾糧", "B")
    assert ranking(db, "適合挑嘴的貓乾糧", "B")[0] == "F2"


def test_a_without_vectors_fails_loudly(conn, monkeypatch, tmp_path):
    setup(conn, tmp_path, PRODUCTS)
    monkeypatch.setattr(re_.nlsearch_eval, "load_gold", lambda: GOLD)
    with pytest.raises(RuntimeError, match="還沒有商品向量"):
        re_.vector_search(conn, vec(0), 5)


# ── judging ──────────────────────────────────────────────────────────────


def rule_zero(db):
    return sorted(db.execute(
        "SELECT question, food_id, model FROM search.relevance_label WHERE judge = 'rule'"
    ).fetchall())  # fmt: skip


def test_rules_grade_broken_hard_conditions_zero_and_rerun_cleanly(db):
    run_all(db)
    re_.label_by_rules(db)
    first = rule_zero(db)
    re_.label_by_rules(db)

    assert rule_zero(db) == first
    got = {(q, f): m for q, f, m in first}
    assert got[("貓乾糧 不要魚底", "F1")] == "exclude:fish"
    assert got[("貓乾糧 不要魚底", "F4")] == "item_type,exclude:fish"  # a tuna can
    assert got[("貓乾糧 不要魚底", "F5")] == "species"
    assert ("貓乾糧 不要魚底", "F2") not in got


def test_judge_asks_only_for_pairs_the_rules_left_and_only_once(db):
    run_all(db)
    re_.label_by_rules(db)
    todo = re_.to_judge(db)
    ask = always(2)

    usage = re_.judge(db, limit=None, ask=ask, model="fake", workers=3)
    assert re_.to_judge(db) == [] and len(ask.calls) == len(todo)
    assert usage == {"prompt_tokens": 10 * len(todo), "calls": len(todo)}
    assert re_.judge(db, limit=None, ask=ask, model="fake") == {}  # nothing left
    assert len(ask.calls) == len(todo)
    assert all(f != "F1" for q, f in todo if q == "貓乾糧 不要魚底")


def test_judge_limit_stops_after_n_pairs(db):
    run_all(db)
    re_.label_by_rules(db)
    before = len(re_.to_judge(db))

    re_.judge(db, limit=2, ask=always(1), model="fake")
    assert len(re_.to_judge(db)) == before - 2


def test_each_llm_judge_keeps_its_own_grade_and_only_one_scores(db):
    run_all(db)
    re_.label_by_rules(db)
    judge_all(db, grade=0, name="llm:openai")
    assert len(re_.to_judge(db, "llm:openai")) == 0
    assert len(re_.to_judge(db, "llm:claude")) > 0  # the other judge still has all to do

    judge_all(db, grade=2, name="llm:claude")
    lab = re_.labels(db)
    q, grades = next(iter(lab["llm:claude"].items()))
    assert set(grades.values()) == {2} and set(lab["llm:openai"][q].values()) == {0}
    final = re_.qrels(db)
    assert all(final[q][f] == 2 for q, g in lab["llm:claude"].items() for f in g
               if f not in lab["rule"].get(q, {}))  # fmt: skip


def test_a_grade_from_an_older_prompt_is_asked_again(db):
    run_all(db)
    re_.label_by_rules(db)
    judge_all(db)
    db.execute("UPDATE search.relevance_label SET prompt_version = 'v0' WHERE judge LIKE 'llm:%'")
    assert len(re_.to_judge(db)) > 0


def test_scores_use_only_the_current_prompts_grades(db):
    run_all(db)
    re_.label_by_rules(db)
    judge_all(db)
    q, f = re_.to_judge(db, "llm:openai")[0]  # a pair the LLM graded, not the rule
    assert re_.qrels(db)[q][f] == 2
    db.execute(
        "UPDATE search.relevance_label SET prompt_version = 'v0'"
        " WHERE judge = %s AND question = %s AND food_id = %s",
        (re_.SCORING_JUDGE, q, f),
    )
    assert f not in re_.qrels(db).get(q, {})  # unjudged until regraded, not mixed in


@pytest.mark.parametrize(
    "argv", [["eval-retrieval-run"], ["eval-retrieval-run", "--limit", "5", "--all"]]
)
def test_the_paid_run_asks_for_a_limit_or_all_first(argv, capsys, monkeypatch):
    from petfood import cli

    monkeypatch.setattr(cli.db, "connect", lambda *a, **k: pytest.fail("ran without a limit"))

    assert cli.main(argv) == 2
    assert "--limit N (start with 5) or --all" in capsys.readouterr().err


def test_a_failed_call_stops_the_run_and_keeps_what_was_graded(db):
    run_all(db)
    re_.label_by_rules(db)
    before = len(re_.to_judge(db))
    answered, tried = [], []

    def flaky(prompt, usage):
        tried.append(prompt)
        if len(answered) == 2:
            raise RuntimeError("額度用完")
        answered.append(prompt)
        return re_.Judgment(grade=1, reason="部分")

    with pytest.raises(RuntimeError, match="額度用完"):
        re_.judge(db, limit=None, ask=flaky, model="fake")
    assert len(re_.to_judge(db)) == before - 2  # a rerun carries on from here
    assert before > 6 and len(tried) <= 4  # the queued calls were dropped, not made


def test_the_judge_prompt_says_an_unlisted_ingredient_is_not_in_it():
    assert "原料清單裡沒有列出 X" in re_.JUDGE_SYSTEM and re_.JUDGE_PROMPT_VERSION == "v2"


def test_sort_questions_get_the_median_as_a_yardstick(db):
    ref = re_.sort_reference(db, GOLD[2]["expected"])
    # cat dry foods: F1 1.2, F2 0.8, F3 1.0 -> median 1.0
    assert "3 個商品" in ref and "中位數是每 100 公克 1" in ref
    assert re_.sort_reference(db, GOLD[0]["expected"]) is None


def test_the_judge_prompt_shows_the_filing_and_never_a_grade(db):
    row = re_._product(db, "F2")
    prompt = re_.judge_prompt("適合挑嘴的貓乾糧", row, None)
    assert "雞肉成貓乾糧 挑嘴配方" in prompt and "雞肉、豌豆" in prompt


# ── the human sample ─────────────────────────────────────────────────────


def test_human_sample_is_fixed_stratified_and_made_once(db):
    run_all(db)
    n = re_.sample_human(db, per_question=4)
    tasks = db.execute(
        "SELECT question, food_id, stratum FROM search.human_task ORDER BY ord"
    ).fetchall()

    assert n == len(tasks) and re_.sample_human(db) == 0
    for q in [g["question"] for g in GOLD[:3]]:
        mine = [t for t in tasks if t[0] == q]
        assert len({f for _, f, _ in mine}) == len(mine) <= 4
        assert {"text-top10", "conditions-top10"} <= {s for _, _, s in mine}


def test_the_label_page_gets_the_judges_median_for_a_sort_question(db):
    run_all(db)
    re_.sample_human(db)
    seen = set()
    while (t := re_.next_task(db)) is not None:
        seen.add(t["question"])
        expected = (
            re_.sort_reference(db, GOLD[2]["expected"])
            if t["question"] == GOLD[2]["question"]
            else None
        )
        assert t["reference"] == expected
        re_.save_human(db, t["question"], t["product"]["food_id"], 1)
    assert GOLD[2]["question"] in seen


def test_a_delisted_product_is_skipped_and_not_counted(db):
    run_all(db)
    re_.sample_human(db)
    done, total = re_.task_progress(db)
    first = re_.next_task(db)
    # taken off the market: no current version any more
    db.execute(
        "UPDATE core.product_version SET is_current = false, valid_to = valid_from + 1 WHERE food_id = %s",
        (first["product"]["food_id"],),
    )
    after = re_.next_task(db)
    assert after["product"] is not None and after["ord"] > first["ord"]
    tasks_for_it = db.execute(
        "SELECT count(*) FROM search.human_task WHERE food_id = %s", (first["product"]["food_id"],)
    ).fetchone()[0]
    assert re_.task_progress(db) == (done, total - tasks_for_it)


def test_the_label_flow_saves_human_grades_and_can_undo(db):
    run_all(db)
    re_.sample_human(db)
    total = re_.task_progress(db)[1]
    t = re_.next_task(db)

    re_.save_human(db, t["question"], t["product"]["food_id"], 2)
    assert re_.task_progress(db) == (1, total)
    assert re_.next_task(db)["ord"] == t["ord"] + 1
    re_.undo_last_human(db)
    assert re_.next_task(db)["ord"] == t["ord"]
    with pytest.raises(ValueError):
        re_.save_human(db, t["question"], t["product"]["food_id"], 3)
    with pytest.raises(ValueError):
        re_.save_human(db, "不在清單的題目", "F1", 1)


# ── report ───────────────────────────────────────────────────────────────


def test_report_scores_systems_from_rule_and_llm_grades(db):
    run_all(db)
    re_.label_by_rules(db)
    judge_all(db)

    r = re_.report(db, n_perm=200, n_boot=50)
    allq = r["table"]["all"]["systems"]

    # D only returns products that meet the conditions, all graded 2 by the fake judge
    assert allq["D"]["violation"] == 0 and allq["D"]["judged"] == 1.0
    assert allq["A"]["violation"] > 0
    assert allq["D"]["ndcg"] > allq["A"]["ndcg"]
    assert set(r["tests"]) == {f"{a} vs {b}" for a, b in re_.COMPARISONS}
    assert "## 全部（3 題）" in re_.render(r)


def test_agreement_compares_the_author_with_the_scores_grades(db):
    run_all(db)
    re_.label_by_rules(db)
    judge_all(db)
    re_.sample_human(db)
    final = re_.qrels(db)
    while (t := re_.next_task(db)) is not None:
        re_.save_human(db, t["question"], t["product"]["food_id"],
                       final[t["question"]][t["product"]["food_id"]])  # fmt: skip

    judge_all(db, grade=0, name="llm:openai")

    r = re_.report(db, n_perm=200, n_boot=50)
    a = r["agreement"]
    assert a["final"]["exact"] == 1.0
    assert a["llm:openai"]["exact"] < 1.0  # the other judge is compared too
    assert "人工 vs llm:openai（fake v2" in re_.render(r)
    assert a["rule"]["human_zero"] == a["rule"]["n"]


# ── the /label page ──────────────────────────────────────────────────────


def test_label_page_shows_the_pair_but_never_the_other_grades(db):
    from fastapi.testclient import TestClient

    from petfood import web
    from tests.conftest import TEST_DSN

    run_all(db)
    re_.label_by_rules(db)
    judge_all(db, reason="LLM 的理由不能出現")
    re_.sample_human(db)
    client = TestClient(web.create_app(TEST_DSN))
    task = re_.next_task(db)

    html = client.get("/label").text
    assert task["question"] in html and task["product"]["name"] in html
    assert "LLM 的理由不能出現" not in html and "違反明確條件" not in html

    ok = client.post("/label", json={"question": task["question"],
                                     "food_id": task["product"]["food_id"], "grade": 1})  # fmt: skip
    assert ok.status_code == 200 and re_.task_progress(db)[0] == 1
    bad = client.post("/label", json={"question": task["question"],
                                      "food_id": task["product"]["food_id"], "grade": 5})  # fmt: skip
    assert bad.status_code == 400
    client.post("/label/undo")
    assert re_.task_progress(db)[0] == 0


def test_label_page_without_a_sample_says_what_to_run(conn, tmp_path):
    from fastapi.testclient import TestClient

    from petfood import web
    from tests.conftest import TEST_DSN

    setup(conn, tmp_path, PRODUCTS)
    html = TestClient(web.create_app(TEST_DSN)).get("/label").text
    assert "eval-retrieval-sample" in html
