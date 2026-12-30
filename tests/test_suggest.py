import json

from petfood import nutrition, suggest
from petfood.suggest import Reading, Suggestion

# a real R2 text (F202312040016): numbers sit after 每份/每100公克, which the parser misses
SIDE_BY_SIDE = (
    "每一份量60公克\n本包裝含1份\n             \n"
    "熱量         每份230.5大卡        每100公克384.2大卡\n"
    "蛋白質        每份23.2克           每100公克38.6克\n"
    "脂肪          每份9.2克           每100公克15.4克\n"
)


def reading(nutrient, value, unit, basis, quote, bound=None, serving_g=None):
    return Reading(
        nutrient=nutrient, value=value, unit=unit, basis=basis, quote=quote, bound=bound,
        serving_g=serving_g,
    )  # fmt: skip


def extract(*values, reason="讀原文"):
    return Suggestion(kind="extract", values=list(values), reason=reason)


def test_the_example_really_is_an_r2_case():
    assert nutrition.parse(SIDE_BY_SIDE) == []


def test_r2_extract_with_verbatim_quotes_passes():
    s = extract(
        reading("protein", 38.6, "g", "per_100g", "每100公克38.6克"),
        reading("protein", 23.2, "g", "per_serving", "蛋白質        每份23.2克", serving_g=60),
        reading("fat", 15.4, "g", "per_100g", "每100公克15.4克"),
    )

    assert suggest.check(s, "R2", "nutrition_text", SIDE_BY_SIDE, "乾飼糧", {}) == []
    # per 100 g is computed by the parser's code, and the per-100 g reading is chosen
    assert suggest.apply({}, s)["protein"][0] == 38.6


def test_quote_matching_ignores_whitespace_and_full_width_forms():
    s = extract(reading("protein", 30, "%", "unspecified", "粗蛋白 30% 以上", bound="min"))

    assert suggest.check(s, "R2", "nutrition_text", "粗蛋白\t30％以上", None, {}) == []


def test_a_quote_that_is_not_in_the_text_blocks():
    s = extract(reading("protein", 38.6, "g", "per_100g", "蛋白質 每100公克 38.6 公克"))

    reasons = suggest.check(s, "R2", "nutrition_text", SIDE_BY_SIDE, None, {})

    assert reasons == ["protein：引用的原文找不到：「蛋白質 每100公克 38.6 公克」"]


def test_a_number_that_is_not_in_its_quote_blocks():
    s = extract(reading("protein", 36.8, "g", "per_100g", "每100公克38.6克"))

    reasons = suggest.check(s, "R2", "nutrition_text", SIDE_BY_SIDE, None, {})

    assert reasons == ["protein：數值 36.8 不在引用的原文裡：「每100公克38.6克」"]


def test_kind_must_fit_the_rule():
    no_value = Suggestion(kind="no_value", reason="沒有數字")
    unreliable = Suggestion(kind="unreliable", unreliable=["protein"], quote="蛋白質", reason="x")

    assert suggest.check(no_value, "R2", "nutrition_text", "蛋白質", None, {}) == []
    assert "R3 的建議只能是 extract 或 unreliable，不能是 no_value" in suggest.check(
        no_value, "R3", "protein", "蛋白質", None, {"protein": (109.1, None, "蛋白質 109.1 g")}
    )
    assert "R2 的建議只能是 extract 或 no_value，不能是 unreliable" in suggest.check(
        unreliable, "R2", "nutrition_text", "蛋白質", None, {}
    )


def test_extract_without_values_and_no_value_with_values_are_blocked():
    empty = Suggestion(kind="extract", reason="x")
    mixed = Suggestion(
        kind="no_value", values=[reading("fat", 9.2, "g", "per_serving", "每份9.2克")], reason="x"
    )

    assert "kind 是 extract，卻沒有任何數值" in suggest.check(
        empty, "R2", "nutrition_text", SIDE_BY_SIDE, None, {}
    )
    assert "kind 是 no_value，卻列了數值" in suggest.check(
        mixed, "R2", "nutrition_text", SIDE_BY_SIDE, None, {}
    )


OVER = {"protein": (109.1, None, "蛋白質           109.1  g")}
OVER_TEXT = "每100公克\n蛋白質           109.1  g\n脂肪 9 g"


def test_r3_unreliable_resolves_an_impossible_amount():
    s = Suggestion(
        kind="unreliable",
        unreliable=["protein"],
        quote="蛋白質           109.1  g",
        reason="超過100",
    )

    assert suggest.check(s, "R3", "protein", OVER_TEXT, None, OVER) == []
    assert suggest.apply(OVER, s)["protein"][0] is None


def test_r3_unreliable_must_name_a_nutrient_the_product_has():
    s = Suggestion(kind="unreliable", unreliable=["fat"], quote="脂肪 9 g", reason="x")

    reasons = suggest.check(s, "R3", "protein", OVER_TEXT, None, OVER)

    assert "標成不可信的營養素目前沒有數值：fat" in reasons
    assert "套用之後規則還是找到同一個問題" in reasons


def test_r3_extract_that_keeps_the_problem_is_blocked():
    s = extract(reading("protein", 109.1, "g", "per_100g", "蛋白質           109.1  g"))

    assert suggest.check(s, "R3", "protein", OVER_TEXT, None, OVER) == [
        "套用之後規則還是找到同一個問題"
    ]


def test_r3_extract_cannot_hide_a_value_by_making_it_unconvertible():
    s = extract(reading("protein", 109.1, "g", "unspecified", "蛋白質           109.1  g"))

    reasons = suggest.check(s, "R3", "protein", OVER_TEXT, None, OVER)

    assert reasons == [
        "protein：新的讀法換算不出每 100 公克，等於把值丟掉；原文有錯應該用 unreliable"
    ]


def test_r3_extract_that_reads_the_basis_right_passes():
    # the parser took 每30克 as per 100 g; per 30 g, 32.7 g is 109 %... still impossible,
    # but 每份 30 g with 3.27 g is fine: here the model reads the real number
    text = "每份30公克\n蛋白質 3.27 g"
    current = {"protein": (327.0, None, "蛋白質 3.27 g")}  # pretend the parser misread
    s = extract(reading("protein", 3.27, "g", "per_serving", "蛋白質 3.27 g", serving_g=30))

    assert suggest.check(s, "R3", "protein", text, None, current) == []
    assert round(suggest.apply(current, s)["protein"][0], 2) == 10.9


def test_a_suggestion_that_creates_a_new_problem_is_blocked():
    text = "粗蛋白 60%以上 粗脂肪 50%以上"
    s = extract(
        reading("protein", 60, "%", "unspecified", "粗蛋白 60%以上", bound="min"),
        reading("fat", 50, "%", "unspecified", "粗脂肪 50%以上", bound="min"),
    )

    reasons = suggest.check(s, "R2", "nutrition_text", text, None, {})

    assert reasons == [
        "套用之後出現新的問題：R3 nutrition_sum 蛋白質、脂肪、纖維、灰分、水分等成分的標示值合計超過 100%（110%）"
    ]


def test_prompt_gives_r3_context_and_the_text():
    issue = {
        "rule_id": "R3",
        "message": "換算後每 100 公克超過 100 公克（109.1 公克）",
        "current": OVER,
    }

    p = suggest.prompt_for(OVER_TEXT, "罐頭", issue)

    assert "食品種類：罐頭" in p
    assert "規則找到的問題：換算後每 100 公克超過 100 公克（109.1 公克）" in p
    assert "protein：每 100 公克 109.1" in p
    assert p.endswith(f"<<<\n{OVER_TEXT}\n>>>")


def test_ask_sends_the_schema_and_parses_the_reply(fake_llm):
    reply = {"kind": "no_value", "values": [], "reason": "只有名稱"}
    client = fake_llm(json.dumps(reply, ensure_ascii=False))
    usage = {}

    s = suggest.ask("蛋白質", None, usage=usage)

    assert s.kind == "no_value"
    assert usage["calls"] == 1
    system = client.calls[0]["messages"][0]["content"]
    assert "數值格空白" in system and "也不要填 0" in system and "JSON Schema" in system


def test_unreliable_may_name_only_the_nutrients_the_issue_is_about():
    # real case A20230800101: the model marked all nine nutrients, energy and sodium too
    current = {"protein": (40.0, None, "蛋白質 40g"), "fat": (70.0, None, "脂肪 70g"),
               "sodium": (0.05, None, "鈉 50mg")}  # fmt: skip
    text = "蛋白質 40g 脂肪 70g 鈉 50mg"
    s = Suggestion(kind="unreliable", unreliable=["protein", "fat", "sodium"],
                   quote="蛋白質 40g 脂肪 70g", reason="x")  # fmt: skip

    reasons = suggest.check(s, "R3", "nutrition_sum", text, None, current, {"protein", "fat"})

    assert reasons == ["標成不可信的營養素跟這個問題無關：sodium"]
