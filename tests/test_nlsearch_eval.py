"""Scoring for natural-language search: parse fields, result re-checks, and a full
run with a fake model."""

import json

import pytest

from petfood import llm, nlsearch, nlsearch_eval
from petfood.nlsearch import Conditions
from tests.test_nlsearch import PRODUCTS
from tests.test_rules import setup


def test_the_gold_file_loads_and_every_expected_answer_is_a_valid_condition():
    gold = nlsearch_eval.load_gold()

    assert len(gold) == 40  # 30 from slice 9, 10 fuzzy-heavy ones for slice 10
    for g in gold:
        e = {k: v for k, v in g["expected"].items() if not k.startswith("has_")}
        Conditions.model_validate(e)  # raises on a typo such as "fishh"


def test_exact_parse_scores_every_field_right():
    c = Conditions(species="cat", item_types=["乾飼糧"], exclude_groups=["fish"])

    got = nlsearch_eval.score_parse(c, {"species": "cat", "item_types": ["乾飼糧"],
                                        "exclude_groups": ["fish"]})  # fmt: skip

    assert all(got.values())


def test_an_added_condition_is_wrong():
    c = Conditions(
        species="cat", item_types=["乾飼糧"], sort={"nutrient": "fat", "direction": "asc"}
    )

    got = nlsearch_eval.score_parse(c, {"species": "cat", "item_types": ["乾飼糧"]})

    assert [f for f, ok in got.items() if not ok] == ["sort"]


def test_free_terms_are_checked_only_when_listed():
    c = Conditions(include_terms=["皇家", "成貓"])

    assert nlsearch_eval.score_parse(c, {"include_terms": ["皇家"]})["include_terms"] is True
    assert "include_terms" not in nlsearch_eval.score_parse(c, {})
    assert nlsearch_eval.score_parse(c, {"include_terms": ["渴望"]})["include_terms"] is False


def test_unsupported_and_semantic_are_scored_as_present_or_not():
    c = Conditions(species="cat", unsupported=["腎貓：請問獸醫"], semantic="挑嘴")

    got = nlsearch_eval.score_parse(c, {"species": "cat", "has_unsupported": True})

    assert got["has_unsupported"] is True and got["has_semantic"] is False


def test_unknown_gold_field_stops_the_run(tmp_path):
    bad = tmp_path / "gold.jsonl"
    bad.write_text(json.dumps({"question": "x", "expected": {"specis": "cat"}}) + "\n")

    with pytest.raises(ValueError, match="specis"):
        nlsearch_eval.load_gold(bad)


def test_violations_catch_a_wrong_result(conn, tmp_path):
    setup(conn, tmp_path, PRODUCTS)
    c = Conditions(species="cat", exclude_groups=["fish"],
                   nutrients=[{"nutrient": "phosphorus", "op": "<=", "value": 1}])  # fmt: skip
    f1 = conn.execute(
        "SELECT food_id, name, item_type, suitable_for, ingredients FROM core.product_public"
        " WHERE food_id = 'F1'"
    ).fetchone()
    row = dict(zip(("food_id", "name", "item_type", "suitable_for", "ingredients"), f1))

    assert nlsearch_eval.violations(conn, c, row) == ["exclude:fish", "nutrient:phosphorus"]


def _row(conn, food_id):
    r = conn.execute(
        "SELECT food_id, name, item_type, suitable_for, ingredients FROM core.product_public"
        " WHERE food_id = %s",
        (food_id,),
    ).fetchone()
    return dict(zip(("food_id", "name", "item_type", "suitable_for", "ingredients"), r))


def test_violations_check_the_life_stage_in_name_or_suitable_for(conn, tmp_path):
    setup(conn, tmp_path, PRODUCTS)
    young = Conditions(species="cat", stage="young")

    assert nlsearch_eval.violations(conn, young, _row(conn, "F3")) == []  # 幼貓
    assert nlsearch_eval.violations(conn, young, _row(conn, "F2")) == ["stage"]  # 成貓


def test_violations_check_required_terms_in_name_or_ingredients(conn, tmp_path):
    setup(conn, tmp_path, PRODUCTS)
    c = Conditions(include_terms=["魚腥草"])

    assert nlsearch_eval.violations(conn, c, _row(conn, "F2")) == []
    assert nlsearch_eval.violations(conn, c, _row(conn, "F1")) == ["include_term:魚腥草"]
    # the name counts too, as in the search's SQL
    assert (
        nlsearch_eval.violations(conn, Conditions(include_terms=["幼貓"]), _row(conn, "F3")) == []
    )


def test_run_with_a_fake_model(conn, tmp_path, monkeypatch):
    setup(conn, tmp_path, PRODUCTS)
    gold = [
        {"question": "貓乾糧 不要魚底",
         "expected": {"species": "cat", "item_types": ["乾飼糧"], "exclude_groups": ["fish"]}},
        {"question": "狗罐頭", "expected": {"species": "dog", "item_types": ["罐頭"]}},
    ]  # fmt: skip
    monkeypatch.setattr(nlsearch_eval, "load_gold", lambda: gold)
    parsed = iter([
        Conditions(species="cat", item_types=["乾飼糧"], exclude_groups=["fish"]),
        Conditions(species="dog"),  # forgot 罐頭
    ])  # fmt: skip

    def answer(q, rows, usage):
        return nlsearch.Answer(summary="兩款", picks=[{"food_id": "F2", "reason": "雞肉",
                                                       "quote": "雞肉"}])  # fmt: skip

    rows, _ = nlsearch_eval.run(conn, 2, parse=lambda q, u: next(parsed), answer=answer)
    s = nlsearch_eval.summary(rows)

    assert s["parse_exact"] == 1
    assert s["wrong_by_field"] == {"item_types": 1}
    assert s["violations"] == 0 and s["results_checked"] == 3  # F2, F3; then F6
    assert (s["answers"], s["answers_grounded"]) == (2, 1)  # F2 is not a dog product
    assert "條件解析完全正確：1/2" in nlsearch_eval.render(s)


def test_a_malformed_answer_is_one_wrong_answer(conn, tmp_path, monkeypatch):
    setup(conn, tmp_path, PRODUCTS)
    gold = [{"question": "貓", "expected": {"species": "cat"}}] * 2
    monkeypatch.setattr(nlsearch_eval, "load_gold", lambda: gold)
    replies = iter(
        [llm.LLMFormatError("summary：Field required"), nlsearch.Answer(summary="好", picks=[])]
    )

    def answer(q, rows, usage):
        r = next(replies)
        if isinstance(r, Exception):
            raise r
        return r

    rows, _ = nlsearch_eval.run(
        conn, 2, parse=lambda q, u: Conditions(species="cat"), answer=answer
    )

    assert [r["answer_ok"] for r in rows] == [False, True]
    assert "格式錯" in rows[0]["answer_problems"]


def test_a_config_error_still_stops_the_run(conn, tmp_path, monkeypatch):
    setup(conn, tmp_path, PRODUCTS)
    monkeypatch.setattr(nlsearch_eval, "load_gold", lambda: [{"question": "貓", "expected": {}}])

    def answer(q, rows, usage):
        raise llm.LLMConfigError("缺少設定：OPENAI_API_KEY")

    with pytest.raises(llm.LLMConfigError):
        nlsearch_eval.run(conn, 1, parse=lambda q, u: Conditions(species="cat"), answer=answer)
