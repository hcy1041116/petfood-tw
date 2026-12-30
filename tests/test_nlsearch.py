"""Natural-language search on a real test database, with a fake LLM.

The LLM's two jobs are faked; what is tested is everything around them: that each
condition is applied exactly in SQL, that the evidence shown is the filing's own
text, that an answer outside the results or with a health claim is refused, and
that asking again costs nothing.
"""

import json

import pytest

from petfood import nlsearch
from petfood.nlsearch import Conditions
from tests.test_load_open import product
from tests.test_rules import setup

PRODUCTS = [
    product("F1", fname="鮭魚成貓乾糧", fitem="乾飼糧", fmat="雞肉、鮭魚油、糙米",
            fnut="粗蛋白 32%以上\n水分 10%以下\n磷 1.2%", fusage1="成貓"),
    product("F2", fname="雞肉成貓乾糧", fitem="乾飼糧", fmat="雞肉、魚腥草、豌豆",
            fnut="粗蛋白 36%以上\n水分 8%以下\n磷 0.8%", fusage1="成貓"),
    product("F3", fname="火雞幼貓乾糧", fitem="乾飼糧", fmat="火雞肉、馬鈴薯",
            fnut="粗蛋白 40%以上\n水分 10%以下", fusage1="幼貓"),
    product("F4", fname="鮪魚貓罐", fitem="罐頭", fmat="鮪魚", fnut="粗蛋白 12%以上\n水分 82%以下\n磷 0.2%",
            fusage1="貓"),
    product("F5", fname="原料空白乾糧", fitem="乾飼糧", fmat="", fnut="粗蛋白 30%以上", fusage1="貓"),
    product("F6", fname="雞肉狗乾糧", fitem="乾飼糧", fmat="雞肉", fnut="磷 0.5%", fusage1="犬"),
]  # fmt: skip


@pytest.fixture
def db(conn, tmp_path):
    setup(conn, tmp_path, PRODUCTS)
    return conn


def ids(result):
    return [r["food_id"] for r in result["rows"]]


def cats_dry(**kw):
    return Conditions(species="cat", item_types=["乾飼糧"], **kw)


def test_exclude_fish_is_strict_and_skips_the_word_traps(db):
    got = nlsearch.retrieve(db, cats_dry(exclude_groups=["fish"]))

    # F1 has fish oil; F2's 魚腥草 is a plant; F5 lists no ingredients, so proves nothing
    assert sorted(ids(got)) == ["F2", "F3"]
    assert got["rows"][0]["evidence"] == ["原料不含魚類"]


def test_include_group_shows_the_words_that_matched(db):
    got = nlsearch.retrieve(db, Conditions(species="cat", include_groups=["chicken"]))

    assert sorted(ids(got)) == ["F1", "F2"]  # 火雞 is turkey, not chicken
    assert got["rows"][0]["evidence"] == ["原料含雞肉（雞）"]


def test_nutrient_limit_needs_a_stated_value(db):
    c = cats_dry(nutrients=[{"nutrient": "phosphorus", "op": "<=", "value": 1}])

    got = nlsearch.retrieve(db, c)

    assert ids(got) == ["F2"]  # F1 is 1.2 %; F3 and F5 do not state phosphorus
    assert got["rows"][0]["evidence"] == ["標示磷 0.8 %（原文：磷 0.8%）"]


def test_dry_matter_limit(db):
    # protein on dry matter: F1 32/90 = 35.6, F2 36/92 = 39.1, F3 40/90 = 44.4
    c = cats_dry(
        nutrients=[{"nutrient": "protein", "op": ">=", "value": 39, "basis": "dry_matter"}]
    )

    assert sorted(ids(nlsearch.retrieve(db, c))) == ["F2", "F3"]


def test_sort_puts_not_stated_last(db):
    c = Conditions(species="cat", sort={"nutrient": "phosphorus", "direction": "asc"})

    got = ids(nlsearch.retrieve(db, c))

    assert got[:3] == ["F4", "F2", "F1"]
    assert set(got[3:]) == {"F3", "F5"}
    rows = nlsearch.retrieve(db, c)["rows"]
    assert rows[-1]["evidence"] == ["磷：未標示"]


def test_sort_descending_also_puts_not_stated_last(db):
    got = ids(nlsearch.retrieve(db, Conditions(sort={"nutrient": "protein", "direction": "desc"})))

    assert got[0] == "F3" and got[-1] == "F6"  # F6 states no protein


def test_stage_and_species(db):
    assert ids(nlsearch.retrieve(db, Conditions(species="cat", stage="young"))) == ["F3"]
    assert ids(nlsearch.retrieve(db, Conditions(species="dog"))) == ["F6"]


def test_terms_are_literal(db):
    assert ids(nlsearch.retrieve(db, Conditions(include_terms=["%"]))) == []
    got = nlsearch.retrieve(db, cats_dry(exclude_terms=["糙米"]))
    assert sorted(ids(got)) == ["F2", "F3"]


# ── answers ──────────────────────────────────────────────────────────────

PARSED = {"species": "cat", "item_types": ["乾飼糧"], "exclude_groups": ["fish"]}
GOOD = {
    "summary": "符合條件的貓乾糧有 2 款，原料都沒有魚類。",
    "picks": [{"food_id": "F2", "reason": "原料第一項是雞肉", "quote": "雞肉、魚腥草"}],
}


def reply(d):
    return json.dumps(d, ensure_ascii=False)


def test_search_parses_retrieves_and_answers(db, fake_llm):
    client = fake_llm(reply(PARSED), reply(GOOD))

    got = nlsearch.search(db, "貓乾糧  不要魚底")

    assert got["question"] == "貓乾糧 不要魚底"
    assert got["described"] == ["適用：貓", "種類：乾飼糧", "原料不含：魚類"]
    assert sorted(ids(got)) == ["F2", "F3"]
    assert got["answer"].picks[0].food_id == "F2"
    assert got["answer_problems"] == []
    assert len(client.calls) == 2
    prompt = client.calls[1]["messages"][-1]["content"]
    assert "F2" in prompt and "雞肉、魚腥草" in prompt  # the retrieved products and their text
    assert "F1" not in prompt  # and only those


def test_asking_again_costs_nothing(db, fake_llm):
    client = fake_llm(reply(PARSED), reply(GOOD))
    nlsearch.search(db, "貓乾糧 不要魚底")

    again = nlsearch.search(db, "貓乾糧　不要魚底")  # a full-width space is the same question

    assert len(client.calls) == 2  # the fake would raise on a third call
    assert again["answer"].picks[0].food_id == "F2"
    row = db.execute("SELECT asked, model, prompt_tokens FROM search.nl_query").fetchone()
    assert row == (2, "fake-model", 20)  # still says which model wrote what is stored


def test_a_changed_parse_prompt_parses_again(db, fake_llm, monkeypatch):
    """Cached conditions belong to the prompt that made them: after a prompt change
    the site must not keep the old reading."""
    client = fake_llm(reply(PARSED), reply(PARSED))
    nlsearch.parse_cached(db, "貓乾糧 不要魚底")
    nlsearch.parse_cached(db, "貓乾糧 不要魚底")
    assert len(client.calls) == 1

    monkeypatch.setattr(nlsearch, "PARSE_SYSTEM", nlsearch.PARSE_SYSTEM + "\n- 新規則")
    nlsearch.parse_cached(db, "貓乾糧 不要魚底")
    assert len(client.calls) == 2


@pytest.mark.parametrize(
    ("bad", "problem"),
    [
        ({**GOOD["picks"][0], "food_id": "F1"}, "F1 不在檢索結果裡"),
        ({**GOOD["picks"][0], "quote": "100% 雞肉"}, "不在申報原文裡"),
        ({**GOOD["picks"][0], "reason": "可以預防腎臟病"}, "療效或疾病說法「預防」"),
        ({**GOOD["picks"][0], "reason": "適合腎貓"}, "療效或疾病說法「適合腎」"),
    ],
)
def test_an_ungrounded_answer_is_refused(db, fake_llm, bad, problem):
    fake_llm(reply(PARSED), reply({**GOOD, "picks": [bad]}))

    got = nlsearch.search(db, "貓乾糧 不要魚底")

    assert got["answer"] is None
    assert any(problem in p for p in got["answer_problems"])
    assert sorted(ids(got)) == ["F2", "F3"]  # the results still show: they are SQL, not LLM


def test_unsupported_wishes_are_kept_and_nothing_is_guessed(db, fake_llm):
    parsed = {"species": "cat", "unsupported": ["腎貓：本站不判斷是否適合疾病，請問獸醫"]}
    fake_llm(reply(parsed), reply({"summary": "以下是貓的商品。", "picks": []}))

    got = nlsearch.search(db, "腎貓可以吃的")

    assert got["conditions"].nutrients == [] and got["conditions"].sort is None
    assert got["conditions"].unsupported == ["腎貓：本站不判斷是否適合疾病，請問獸醫"]


def test_no_results_means_no_answer_call(db, fake_llm):
    client = fake_llm(reply({"species": "dog", "item_types": ["罐頭"]}))

    got = nlsearch.search(db, "狗罐頭")

    assert got["rows"] == [] and got["answer"] is None
    assert len(client.calls) == 1


def test_a_field_name_before_the_quote_is_ours_not_the_filing(db, fake_llm):
    # seen live on 2026-12-17: 4 of 5 quotes started with the prompt's "原料: "
    labelled = {**GOOD, "picks": [{**GOOD["picks"][0], "quote": "原料: 雞肉、魚腥草"}]}
    fake_llm(reply(PARSED), reply(labelled))

    got = nlsearch.search(db, "貓乾糧 不要魚底")

    assert got["answer_problems"] == []


def test_a_field_name_alone_is_not_a_quote(db, fake_llm):
    empty = {**GOOD, "picks": [{**GOOD["picks"][0], "quote": "原料："}]}
    fake_llm(reply(PARSED), reply(empty))

    got = nlsearch.search(db, "貓乾糧 不要魚底")

    assert got["answer"] is None


def test_senior_means_a_life_stage_not_any_word_with_old(conn, tmp_path):
    # live run 2026-12-17: 老 alone matched 聖誕老公公 and 老虎蝦
    setup(conn, tmp_path, [
        product("S1", fname="聖誕老公公餅乾", fusage1="犬"),
        product("S2", fname="老虎蝦凍乾", fusage1="犬"),
        product("S3", fname="高齡犬雞肉條", fusage1="老犬"),
        product("S4", fname="幼兒餅乾", fusage1="犬"),
    ])  # fmt: skip

    assert ids(nlsearch.retrieve(conn, Conditions(stage="senior"))) == ["S3"]
    assert ids(nlsearch.retrieve(conn, Conditions(stage="young"))) == []


def test_a_quote_from_suitable_for_is_part_of_the_filing(db, fake_llm):
    # live run 2026-12-17: "1-12個月齡幼貓" was quoted from 適用寵物 and refused
    from_use = {**GOOD, "picks": [{**GOOD["picks"][0], "quote": "成貓"}]}
    fake_llm(reply(PARSED), reply(from_use))

    assert nlsearch.search(db, "貓乾糧 不要魚底")["answer_problems"] == []


def test_a_quote_cannot_span_two_fields(db, fake_llm):
    across = {**GOOD, "picks": [{**GOOD["picks"][0], "quote": "成貓雞肉"}]}  # 適用 + 原料
    fake_llm(reply(PARSED), reply(across))

    assert nlsearch.search(db, "貓乾糧 不要魚底")["answer"] is None


def test_a_product_name_with_a_health_word_is_not_our_claim(conn, tmp_path, fake_llm):
    # live 2026-12-17: an answer naming "皇家處方…" was refused for 處方
    setup(conn, tmp_path, [product("P1", fname="皇家處方腎臟貓糧", fitem="乾飼糧", fusage1="貓")])
    named = {"summary": "皇家處方腎臟貓糧符合條件。",
             "picks": [{"food_id": "P1", "reason": "品名是皇家處方腎臟貓糧", "quote": "雞肉"}]}  # fmt: skip
    fake_llm(reply({"species": "cat"}), reply(named))

    assert nlsearch.search(conn, "皇家的貓乾糧")["answer_problems"] == []


def test_our_own_health_word_is_still_refused_next_to_a_name(conn, tmp_path, fake_llm):
    setup(conn, tmp_path, [product("P1", fname="皇家處方腎臟貓糧", fitem="乾飼糧", fusage1="貓")])
    claim = {"summary": "皇家處方腎臟貓糧可以改善腎臟。", "picks": []}
    fake_llm(reply({"species": "cat"}), reply(claim))

    assert nlsearch.search(conn, "皇家的貓乾糧")["answer"] is None


def test_a_malformed_answer_keeps_the_results(db, fake_llm):
    # live 2026-12-17: the model left out "summary" twice and the whole run failed
    fake_llm(reply(PARSED), reply({"picks": []}), reply({"picks": []}))

    got = nlsearch.search(db, "貓乾糧 不要魚底")

    assert got["answer"] is None
    assert "說明的格式不對" in got["answer_problems"][0]
    assert sorted(ids(got)) == ["F2", "F3"]
