from petfood.nutrition_eval import compare, table_gold

# real rows from the registry detail API (F202612130008 shortened, and an R002 template)
R001 = [
    {
        "NutrientID": "R001N001",
        "NutrientName": "每一份量",
        "NutrientQty": "320",
        "NutrientQty_100": "",
        "NutrientUnit": "公克(或毫升)",
    },
    {
        "NutrientID": "R001N003",
        "NutrientName": "熱量",
        "NutrientQty": "532",
        "NutrientQty_100": "166",
        "NutrientUnit": "大卡(kcal)",
    },
    {
        "NutrientID": "R001N004",
        "NutrientName": "蛋白質",
        "NutrientQty": "54.9",
        "NutrientQty_100": "17.2",
        "NutrientUnit": "公克(g)",
    },
    {
        "NutrientID": "R001N010",
        "NutrientName": "鈉",
        "NutrientQty": "190",
        "NutrientQty_100": "",
        "NutrientUnit": "毫克(mg)",
    },
]
R002 = [
    {
        "NutrientID": "R002N001",
        "NutrientName": "粗蛋白(以上)",
        "NutrientQty": "36",
        "NutrientQty_100": "",
        "NutrientUnit": "%",
    },
    {
        "NutrientID": "R002N004",
        "NutrientName": "灰分(以下)",
        "NutrientQty": "",
        "NutrientQty_100": "",
        "NutrientUnit": "%",
    },
    {
        "NutrientID": "R002N005",
        "NutrientName": "水分(以上)",
        "NutrientQty": "10",
        "NutrientQty_100": "",
        "NutrientUnit": "%",
    },
]


def test_gold_from_a_taiwan_label_table_uses_per_100g_or_scales_per_serving():
    gold = table_gold(R001)
    assert gold["energy"] == (166.0, None)
    assert gold["protein"] == (17.2, None)
    assert round(gold["sodium"][0], 6) == round(0.190 / 320 * 100, 6)


def test_gold_from_a_guaranteed_analysis_table_keeps_bounds_and_skips_blanks():
    assert table_gold(R002) == {"protein": (36.0, "min"), "moisture": (10.0, "min")}


def test_compare_counts_matches_misses_and_wrong_values():
    gold = {"protein": (36.0, "min"), "fat": (10.0, "min"), "ash": (5.0, "max")}
    parsed = {"protein": (36.0, "min"), "fat": (1.0, "min")}

    c = compare(gold, parsed)

    assert c == {"protein": "match", "fat": "wrong", "ash": "missed"}
