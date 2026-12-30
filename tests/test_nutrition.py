"""Nutrition parser, tested on real nutrition texts from the open data.

Each case is a real `fnut` value (food id in the comment). The expected values
were labelled by hand by reading the text: a small gold set for free text.
"""

import pytest

from petfood.nutrition import best, parse, species


def by_key(text):
    """nutrient -> (per_100g, bound) for the best value of each nutrient."""
    return {
        k: (round(n.per_100g, 4) if n.per_100g is not None else None, n.bound)
        for k, n in best(parse(text)).items()
    }


def test_guaranteed_analysis_with_words_after_the_value():
    # F202502170062
    text = "粗蛋白質0.5%以上，粗脂肪8.5%以上，粗纖維0.8%以下，粗灰分0.9%以下，水分13%以下"
    assert by_key(text) == {
        "protein": (0.5, "min"),
        "fat": (8.5, "min"),
        "fiber": (0.8, "max"),
        "ash": (0.9, "max"),
        "moisture": (13.0, "max"),
    }


def test_bounds_in_brackets_after_the_value():
    # A20171100132
    text = "水分20%(max)、蛋白質40%(min)、脂肪2%(min)、纖維0.2%(max)"
    assert by_key(text) == {
        "moisture": (20.0, "max"),
        "protein": (40.0, "min"),
        "fat": (2.0, "min"),
        "fiber": (0.2, "max"),
    }


def test_bounds_in_brackets_before_the_value():
    # F202505140014
    text = (
        "粗蛋白(min) 4.0%、粗脂肪 (min) 1.5%、鈣 (min) 0.001%、磷(min) 0.1%、"
        "粗纖維 (max) 9.0%、粗灰分 (max) 9.0%、水分 (max) 22.0%"
    )
    got = by_key(text)
    assert got["phosphorus"] == (0.1, "min")
    assert got["calcium"] == (0.001, "min")
    assert got["moisture"] == (22.0, "max")


def test_symbols_full_width_and_a_per_100g_header():
    # F202508200027
    text = (
        "每100g\n熱量\t       17.6kcal\n蛋白質        ≥ 2.2％\n脂肪\t        ≥ 0.3％\n"
        "水分           ≤ 94.4％\n灰分\t        ≤ 0.4％\n纖維\t        ≤ 0.6％\n"
        "碳水化合物\t  ≥ 2.1％\n磷\t            ≥ 0.12％\n鈉\t            ≥ 0.15％"
    )
    got = by_key(text)
    assert got["energy"] == (17.6, None)
    assert got["protein"] == (2.2, "min")
    assert got["moisture"] == (94.4, "max")
    assert got["phosphorus"] == (0.12, "min")
    assert got["sodium"] == (0.15, "min")


def test_greater_than_signs():
    # F202609230006
    text = "粗蛋白\t    ＞12%\n粗脂肪\t    ＞0.5%\n膳食纖維\t＞22%\n灰分\t        ＜5%\n水分\t        ＜10%"
    assert by_key(text) == {
        "protein": (12.0, "min"),
        "fat": (0.5, "min"),
        "fiber": (22.0, "min"),
        "ash": (5.0, "max"),
        "moisture": (10.0, "max"),
    }


def test_values_without_bounds_and_spelling_variants():
    # A20220400713, F202404180050
    got = by_key("熱量318大卡、蛋白質：64.0%、脂質：3.6%、碳水化合物：0.1%、灰分：2.7%、水分：5.6%")
    assert got["protein"] == (64.0, None)
    assert got["fat"] == (3.6, None)
    assert got["energy"] == (None, None)  # 318 kcal of an unknown amount
    got = by_key(
        "蛋白質6.5%以上、脂肪1.4%以上、灰份2%以下、纖維1%以下、水份89%以下、熱量62Kcal/100g"
    )
    assert got["ash"] == (2.0, "max")
    assert got["moisture"] == (89.0, "max")
    assert got["energy"] == (62.0, None)


def test_content_wording():
    # F202609120008
    text = "蛋白質含量 9.50%\n油脂含量 9.00%\n纖維含量 7.00%\n灰分 11.50%\n"
    assert by_key(text) == {
        "protein": (9.5, None),
        "fat": (9.0, None),
        "fiber": (7.0, None),
        "ash": (11.5, None),
    }


def test_taiwan_label_uses_the_per_100g_column():
    # F202612130008: per serving (320 g) and per 100 g, flattened from the registry table
    text = (
        "每一份量\t320\t公克(或毫升)\r\n本包裝含\t1\t份\r\n每份 熱量\t532\t大卡(kcal)\r\n"
        "蛋白質\t54.9\t公克(g)\r\n脂肪\t27\t公克(g)\r\n飽和脂肪\t10.5\t公克(g)\r\n"
        "反式脂肪\t0\t公克(g)\r\n碳水化合物\t13.6\t公克(g)\r\n糖\t1.7\t公克(g)\r\n"
        "鈉\t190\t毫克(mg)\r\n每100公克 熱量\t166\t大卡(kcal)\r\n蛋白質\t17.2\t公克(g)\r\n"
        "脂肪\t8.4\t公克(g)\r\n飽和脂肪\t3.3\t公克(g)\r\n反式脂肪\t0\t公克(g)\r\n"
        "碳水化合物\t4.3\t公克(g)\r\n糖\t0.5\t公克(g)\r\n鈉\t59\t毫克(mg)\r\n"
    )
    got = by_key(text)
    assert got["protein"] == (17.2, None)
    assert got["fat"] == (8.4, None)
    assert got["sat_fat"] == (3.3, None)
    assert got["sodium"] == (0.059, None)
    assert got["energy"] == (166.0, None)


def test_per_serving_only_is_converted_with_the_serving_size():
    # F202312120005: every 3 g
    got = by_key(
        "每3g，內容物包含\n熱量19.5kcal\n脂肪1.65g\n蛋白質0.99g\n碳水化合物0.21g\n鈉2.85mg\n磷24mg"
    )
    assert got["protein"] == (33.0, None)
    assert got["phosphorus"] == (0.8, None)
    assert got["energy"] == (650.0, None)


def test_empty_cells_in_a_flattened_table_are_not_values():
    # F202509150034: 灰分 has no number
    text = "粗蛋白(以上)\t36\t%\r\n粗脂肪(以上)\t10\t%\r\n粗纖維(以下)\t5\t%\r\n灰分(以下)\t\t%\r\n水分(以上)\t10\t%\r\n"
    got = by_key(text)
    assert "ash" not in got
    assert got["protein"] == (36.0, "min")
    assert got["moisture"] == (10.0, "min")


def test_units_in_brackets_before_the_value_and_ratios():
    got = by_key("鈣 (%) 1.21 銅 (mg/kg) 15\n磷 (%) 1.05 鐵 (mg/kg) 188\n鈣磷比 1.2:1")
    assert got["calcium"] == (1.21, None)
    assert got["phosphorus"] == (1.05, None)


def test_text_without_numbers_parses_to_nothing():
    assert parse("詳見包裝") == []
    assert parse("") == []
    assert parse(None) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("犬", "dog"),
        ("全齡犬", "dog"),
        ("狗", "dog"),
        ("幼犬、成犬", "dog"),
        ("貓", "cat"),
        ("貓專用", "cat"),
        ("一歲齡以上貓咪用", "cat"),
        ("犬貓", "dog_cat"),
        ("犬、貓", "dog_cat"),
        ("貓狗", "dog_cat"),
        ("寵物", None),
        ("", None),
        (None, None),
    ],
)
def test_species(text, expected):
    assert species(text) == expected


def test_decimals_written_without_a_leading_zero():
    # F202612050006: 碳水化合物 .9 per 100 g
    text = "每100公克 熱量\t289\t大卡(kcal)\r\n碳水化合物\t.9\t公克(g)\r\n糖\t.7\t公克(g)\r\n"
    got = by_key(text)
    assert got["carbohydrate"] == (0.9, None)
    assert got["sugar"] == (0.7, None)


def test_per_serving_rows_keep_the_serving_size_given_above():
    # F202612040001: serving 150 g, the per-100 g column left empty
    text = (
        "每一份量\t150\t公克(或毫升)\r\n本包裝含\t1\t份\r\n每份 熱量\t142\t大卡(kcal)\r\n"
        "蛋白質\t16.5\t公克(g)\r\n鈉\t65\t毫克(mg)\r\n每100公克 熱量\t\t大卡(kcal)\r\n"
        "蛋白質\t\t公克(g)\r\n鈉\t\t毫克(mg)\r\n"
    )
    got = by_key(text)
    assert got["protein"] == (11.0, None)
    assert got["energy"] == (round(142 / 150 * 100, 4), None)


def test_an_empty_cell_does_not_borrow_the_number_from_the_next_header():
    # F202611300041: sodium per serving left empty, then the 每100公克 header
    # (a serving of exactly 100 g makes both columns "per 100 g")
    text = (
        "每一份量\t100\t公克(或毫升)\r\n本包裝含\t1\t份\r\n每份 熱量\t\t大卡(kcal)\r\n"
        "鈉\t\t毫克(mg)\r\n每100公克 熱量\t467.6\t大卡(kcal)\r\n鈉\t370.4\t毫克(mg)\r\n"
    )
    assert by_key(text)["sodium"] == (0.3704, None)


def test_most_and_least_words():
    # F202310170005, A20211000772, F202311300098
    got = by_key(
        "粗蛋白質（最少）5%、粗脂肪（最少）1%、粗纖維（最多）1%、\n粗灰分（最多）4%、\n水分（最大）95%"
    )
    assert got["protein"] == (5.0, "min")
    assert got["fiber"] == (1.0, "max")
    assert got["moisture"] == (95.0, "max")
    got = by_key("蛋白26.0%最低\r\n灰份3.5%最多\r\n水分70%最多")
    assert got["ash"] == (3.5, "max")
    assert got["moisture"] == (70.0, "max")


def test_sugar_only_on_its_own_not_inside_glucosamine():
    got = by_key("葡萄糖胺 500mg、蛋白質 30%以上\n糖\t1.2\t公克(g)")
    assert got["sugar"] == (None, None)  # the standalone 糖 line, grams of an unknown amount
    assert by_key("葡萄糖胺 500mg") == {}


@pytest.mark.parametrize(
    ("text", "ash"),
    [
        # every way ash is written in the 2026-12-30 data that the parser missed
        ("蛋白質21%、纖維0.1%、脂肪0.8%、灰質1%、水份82%", 1.0),  # A20220100048; 灰質 2,123
        ("粗蛋白10%以上、粗灰粉2.5%以下", 2.5),  # 粗灰粉 721
        ("粗灰質3%以下", 3.0),  # 111
        ("灰粉2%", 2.0),  # 355
        ("粗灰4%以下\n碳水化合物30%", 4.0),  # 粗灰 alone, 166
        ("粗蛋白40%\r\n生灰\t6.0%\r\n水分8%", 6.0),  # 粗 mistyped as 生, 50
        ("蛋白質5%\r\n灰3.1 %\r\n水分80%", 3.1),  # a bare 灰 before its number
        ("粗蛋白32%以上\n灰   分:1.0%以下", 1.0),  # spaces inside the name
        ("粗 灰 分:3% 以下", 3.0),
    ],
)
def test_every_way_ash_is_written(text, ash):
    assert by_key(text)["ash"][0] == ash


def test_spaces_inside_a_nutrient_name_are_ignored():
    text = "粗 蛋 白:30%以上\n粗 脂 肪:10%以上\n粗 纖 維:3%以下\n水 分:10%以下"
    got = by_key(text)
    assert (got["protein"][0], got["fat"][0], got["fiber"][0], got["moisture"][0]) == (
        30,
        10,
        3,
        10,
    )


@pytest.mark.parametrize("text", ["水 份10%以下", "水\u3000份 10%以下", "水\t份:10%以下"])
def test_moisture_written_as_份_with_a_space_inside(text):
    # 561 product versions wrote it this way on 2026-12-31
    assert by_key(text)["moisture"][0] == 10


def test_gray_in_a_colour_or_a_name_is_not_ash():
    # 灰 alone only counts when a number follows
    assert "ash" not in by_key("灰色顆粒約 2 公分，粗蛋白30%以上")


def test_the_raw_snippet_is_the_filing_text_not_the_normalised_one():
    # the page shows raw under 「原文」: it must be what the filer wrote
    text = "蛋白質21%、灰質1%、水份82%、粗 脂 肪：８％以上"
    raw = {n.key: n.raw for n in parse(text)}
    assert raw["ash"].startswith("灰質1%")
    assert raw["moisture"].startswith("水份82%")
    assert raw["fat"].startswith("粗 脂 肪：８％以上")
    assert all(r in text for r in raw.values())
    assert raw["protein"] == "蛋白質21%、"  # up to the next nutrient, not into it
    assert {n.key: n.raw for n in parse("水份82%\n【熱量】57kcal/100g")}["moisture"] == "水份82%"
