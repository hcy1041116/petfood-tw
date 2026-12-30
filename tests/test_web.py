"""The local product prototype, rendered from a real test database.

What must hold on every page: individual filers' names never appear, the disclaimer
and the open-data attribution are there, "未標示" is not confused with a low value,
and a suggestion nobody has approved never shows up.
"""

import json

import pytest
from fastapi.testclient import TestClient

from petfood import catalog, review, review_flow, web
from petfood.rules import run_rules
from tests.conftest import TEST_DSN
from tests.test_load_open import product
from tests.test_rules import setup
from tests.test_suggest import SIDE_BY_SIDE

PERSON = "王小明"
CAT_DRY = "粗蛋白 30%以上\n粗脂肪 12%以上\n水分 10%以下\n磷 0.8%"
EXTRACT = {
    "kind": "extract",
    "values": [
        {"nutrient": "protein", "value": 38.6, "unit": "g", "basis": "per_100g",
         "quote": "每100公克38.6克"},
    ],
    "reason": "每100公克那一欄",
}  # fmt: skip
PENDING = {**EXTRACT, "values": [{**EXTRACT["values"][0], "value": 77.7, "quote": "77.7"}]}

PRODUCTS = [
    product("F1", fname="鮭魚成貓乾糧", fitem="乾飼糧", fmat="鮭魚、雞肉粉", fnut=CAT_DRY,
            fusage1="成貓"),
    product("F2", fname="雞肉條", fmat="雞肉", fnut="粗蛋白 20%以上\n鈣", fusage1="犬",
            flegalname=f"【個人】{PERSON}"),
    product("F3", fname="100%鮮肉罐", fitem="罐頭", fmat="牛肉", fusage1="犬貓"),
    product("F4", fname="側邊對照", fmat="豬肉", fnut=SIDE_BY_SIDE),
    product("F5", fname="還沒審", fmat="豬肉", fnut=SIDE_BY_SIDE),
    product("F6", fname="牛肉丁", fmat="牛肉、雞肉"),  # a newer id, 雞肉 only in ingredients
    product("F7", fname="矛盾罐", fmat="豬肉", fnut="粗蛋白 60%\n粗脂肪 45%\n水分 5%"),
    # 101 % passes R3 as rounding, but 17 / 16 is still over 100 % on dry matter
    product("F8", fname="差一點罐", fmat="豬肉", fnut="粗蛋白 17%\n水分 84%"),
]  # fmt: skip


@pytest.fixture
def client(conn, tmp_path):
    setup(conn, tmp_path, PRODUCTS)
    run_rules(conn)
    return TestClient(web.create_app(TEST_DSN))


def approve_f4_leave_f5_pending(conn, fake_llm):
    fake_llm(json.dumps(EXTRACT, ensure_ascii=False), json.dumps(PENDING, ensure_ascii=False))
    with review_flow.checkpointer(TEST_DSN) as saver:
        graph = review_flow.build_graph(conn, saver)
        issues = dict(
            conn.execute("SELECT food_id, issue_id FROM review.issue WHERE rule_id = 'R2'")
        )
        review_flow.start(graph, issues["F4"])
        review_flow.start(graph, issues["F5"])
        f4 = conn.execute("SELECT suggestion_id FROM review.suggestion WHERE food_id='F4'")
        f4 = f4.fetchone()[0]
        review_flow.save_decision(conn, f4, "approved", "tester", EXTRACT)
        review_flow.resume_decided(conn, graph)
    assert review.pending(conn) != []  # F5 is still waiting for a person


def test_search_matches_ingredients_not_only_names(client):
    html = client.get("/", params={"q": "雞肉"}).text

    assert "雞肉條" in html  # in the name
    assert "鮭魚成貓乾糧" in html  # only in the ingredients
    assert "原料相符" in html
    assert html.index("雞肉條") < html.index("牛肉丁")  # name matches first
    assert "<strong>3</strong> 筆" in html


def test_name_matches_come_first_across_pages(conn, client):
    first = catalog.search(conn, "雞肉", per_page=1)

    assert (first["total"], first["pages"]) == (3, 3)
    assert [r["food_id"] for r in first["rows"]] == ["F2"]  # not F6, the newest id


def test_search_filters_by_species_and_item_type(client):
    cats = client.get("/", params={"species": "cat"}).text
    assert "鮭魚成貓乾糧" in cats and "100%鮮肉罐" in cats and "雞肉條" not in cats

    cans = client.get("/", params={"item_type": "罐頭"}).text
    assert "100%鮮肉罐" in cans and "鮭魚成貓乾糧" not in cans


def test_percent_in_a_query_is_text_not_a_wildcard(client):
    html = client.get("/", params={"q": "%"}).text

    assert "<strong>1</strong> 筆" in html
    assert "100%鮮肉罐" in html


def test_every_page_has_disclaimer_attribution_and_no_personal_name(client):
    pages = [
        client.get("/"),
        client.get("/", params={"q": "雞肉"}),
        client.get("/food/F1"),
        client.get("/food/F2"),
        client.get("/food/NOPE"),
    ]
    for r in pages:
        assert all(line in r.text for line in catalog.DISCLAIMER)
        assert "政府資料開放授權條款" in r.text and "https://data.gov.tw/license" in r.text
        assert (
            "農業部 2026 寵物食品資料（政府資料開放平臺資料集 93696，2026-12-14 版）。"
            "此開放資料依政府資料開放授權條款 (Open Government Data License) 進行公眾釋出，"
            "使用者於遵守本條款各項規定之前提下，得利用之。"
        ) in r.text
        assert PERSON not in r.text
    assert "個人申報者" in pages[3].text


def test_unknown_food_id_is_a_404(client):
    r = client.get("/food/NOPE")

    assert r.status_code == 404
    assert "找不到食品編號 NOPE" in r.text


def test_product_page_shows_three_layers_with_original_text(client):
    html = client.get("/food/F1").text

    for layer in ("1. 申報原文", "2. 自動整理", "3. 人工確認"):
        assert layer in html
    assert "粗蛋白 30%以上" in html  # the filing, as written
    assert "資料日期 2026-12-14" in html
    assert "petfood.moa.gov.tw/Web/Food" in html
    assert "30 % 以上" in html  # parsed, with its bound
    assert "此商品尚無人工確認的更正" in html


def test_not_stated_is_not_the_same_as_low(client):
    f1 = client.get("/food/F1").text
    assert "0.8 %" in f1  # phosphorus: stated, and low
    assert "粗纖維：未標示" in f1
    assert "「未標示」表示申報原文未載明，不代表含量低" in f1

    # 鈣 is named but has no number: that is not "未標示"
    f2 = client.get("/food/F2").text
    assert "鈣：原文列有此項目，但未能解析數值" in f2
    assert "鈣：未標示" not in f2

    # numbers the parser could not read at all (R2): nothing can be called "未標示"
    f4 = client.get("/food/F4").text
    assert "未標示" not in f4.replace(catalog.DISCLAIMER[2], "")
    assert "粗纖維：原文含數值，但未能解析，請參閱原文" in f4


def test_dry_matter_shows_the_formula_and_the_numbers_used(client):
    html = client.get("/food/F1").text

    assert "30 ÷ (100 − 10) × 100 = 33.33" in html
    assert "水分 10 %（以下）" in html
    assert "僅供參考，並非實測值" in html


def test_no_dry_matter_without_moisture(client):
    assert "乾物比" not in client.get("/food/F2").text


def test_no_dry_matter_when_the_numbers_contradict_each_other(client):
    html = client.get("/food/F7").text  # 60 + 45 + 5 = 110 %: an open R3 issue

    assert "合計超過 100%" in html
    assert "÷ (100 − 5)" not in html  # each ratio alone would look fine
    assert "原文數值互相矛盾，不計算乾物比" in html

    html = client.get("/food/F8").text  # no R3, yet 17 / (100 - 84) > 100 %
    assert "合計超過 100%" not in html
    assert "÷ (100 − 84)" not in html
    assert "原文數值互相矛盾，不計算乾物比" in html


def test_rule_issues_are_shown_as_unconfirmed(client):
    html = client.get("/food/F3").text  # the default nutrition text, no issue
    assert "規則檢查未發現疑點" in html

    html = client.get("/food/F4").text
    assert "營養成分有內容，但未能解析出任何數值" in html


def test_approved_value_shows_in_layer_three_and_pending_never_shows(conn, client, fake_llm):
    approve_f4_leave_f5_pending(conn, fake_llm)

    f4 = client.get("/food/F4").text
    human = f4[f4.index("3. 人工確認") :]
    assert "依原文重新解析的數值" in human
    assert "38.6 g（每 100 公克）" in human
    assert "每100公克38.6克" in human  # the quote it rests on
    assert "此商品尚無人工確認的更正" not in human

    f5 = client.get("/food/F5").text
    assert "77.7" not in f5
    assert "此商品尚無人工確認的更正" in f5

    listed = client.get("/", params={"q": "側邊"}).text
    assert "已人工確認" in listed


def test_version_history_lists_changed_fields(conn, client, tmp_path):
    changed = [p if p["ID"] != "F1" else {**p, "fmat": "鮭魚、雞肉粉、魚油"} for p in PRODUCTS]
    setup(conn, tmp_path, changed, date="2026-12-15")

    html = client.get("/food/F1").text

    assert "2026-12-15 ～ 今" in html
    assert "變更原料" in html
    assert "鮭魚、雞肉粉、魚油" in html
    assert "2026-12-14 ～ 2026-12-15" in html


def test_individual_filer_name_change_is_not_shown(conn, client, tmp_path):
    changed = [p if p["ID"] != "F2" else {**p, "flegalname": "【個人】李大同"} for p in PRODUCTS]
    setup(conn, tmp_path, changed, date="2026-12-15")

    html = client.get("/food/F2").text

    assert "變更申報者" in html
    assert PERSON not in html and "李大同" not in html


# ── /ask: one sentence ───────────────────────────────────────────────────


def ask_replies(fake_llm, parsed, answer):
    return fake_llm(json.dumps(parsed, ensure_ascii=False), json.dumps(answer, ensure_ascii=False))


def test_ask_shows_conditions_results_and_a_checked_answer(client, fake_llm):
    ask_replies(
        fake_llm,
        {"species": "dog", "exclude_groups": ["fish"], "unsupported": ["價格：本站沒有價格資料"]},
        {"summary": "符合的狗食有幾款。",
         "picks": [{"food_id": "F2", "reason": "原料只有雞肉", "quote": "雞肉"}]},
    )  # fmt: skip

    html = client.get("/ask", params={"q": "狗 不要魚 便宜的"}).text

    assert "適用：犬" in html and "原料不含：魚類" in html
    assert "價格：本站沒有價格資料" in html
    assert "原料只有雞肉" in html
    assert "雞肉條" in html  # F2, a dog product
    assert "鮭魚成貓乾糧" not in html  # a cat product
    assert all(line in html for line in catalog.DISCLAIMER)
    assert PERSON not in html


def test_ask_hides_an_answer_that_fails_the_checks(client, fake_llm):
    ask_replies(
        fake_llm,
        {"species": "dog"},
        {"summary": "可以改善腎臟。", "picks": []},
    )

    html = client.get("/ask", params={"q": "狗"}).text

    assert "可以改善腎臟" not in html
    assert "AI 摘要未通過原文核對" in html
    assert "雞肉條" in html  # results stay


def test_ask_without_llm_settings_fails_loudly(client, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")

    r = client.get("/ask", params={"q": "貓乾糧"})

    assert r.status_code == 200
    assert "暫時無法查詢" in r.text and "OPENAI_API_KEY" in r.text


def test_ask_without_a_question_calls_nothing(client, fake_llm):
    fake = fake_llm()

    html = client.get("/ask").text

    assert "我理解的條件" not in html
    assert fake.calls == []
