import csv

import pytest

from petfood import llm, llm_eval
from petfood.suggest import Reading, Suggestion
from tests.test_nutrition_eval import R002

# R002 as open data shows it: the same table, flattened
R002_TEXT = "粗蛋白(以上)\t36\t%\r\n灰分(以下)\t\t%\r\n水分(以上)\t10\t%"


def test_numeric_match_compares_the_first_number_within_tolerance():
    close = llm_eval.numeric_match(rel_tol=0.01)

    assert close("36.2", "36")
    assert not close("38", "36")
    assert not close("", "36")
    assert close("3,500", "3500")


def test_an_empty_expected_answer_means_the_model_must_not_give_a_number():
    close = llm_eval.numeric_match()

    assert close("", "")
    assert not close("0", "")


def test_a_gold_answer_without_a_number_stops_the_run():
    with pytest.raises(ValueError, match="請把 expected 寫成空字串"):
        llm_eval.numeric_match()("1", "無")


def test_gold_cases_split_values_empty_cells_and_absent_nutrients():
    cases = {c["nutrient"]: c for c in llm_eval.gold_cases(R002)}

    assert cases["protein"] == {
        "nutrient": "protein", "category": "value", "expected": "36", "bound": "min"
    }  # fmt: skip
    assert cases["moisture"]["category"] == "value"
    assert cases["ash"] == {"nutrient": "ash", "category": "empty_cell", "expected": "",
                            "bound": None}  # fmt: skip
    assert cases["phosphorus"]["category"] == "absent"


def model_reading(*values):
    def ask(text, item_type, usage=None):
        usage["calls"] = usage.get("calls", 0) + 1
        return Suggestion(kind="extract", values=list(values), reason="x")

    return ask


@pytest.fixture
def one_product(monkeypatch, fake_llm):
    fake_llm()  # settings only: these tests never reach the network
    monkeypatch.setattr(
        llm_eval, "products", lambda conn, limit: [("F1", "乾飼糧", R002_TEXT, R002)]
    )


def test_a_correct_reading_scores_every_case(one_product):
    ask = model_reading(
        Reading(nutrient="protein", value=36, unit="%", bound="min", basis="unspecified",
                quote="粗蛋白(以上)\t36\t%"),
        Reading(nutrient="moisture", value=10, unit="%", bound="min", basis="unspecified",
                quote="水分(以上)\t10\t%"),
    )  # fmt: skip

    result = llm_eval.run(None, 1, ask=ask)

    s = llm_eval.score(result)
    assert s["value"] == (2, 2)
    assert s["empty_cell"] == (1, 1)
    assert s["absent"] == (13, 13)
    assert s["bound"] == (2, 2)


def test_filling_an_empty_cell_is_caught(one_product):
    ask = model_reading(
        Reading(nutrient="protein", value=36, unit="%", bound="min", basis="unspecified",
                quote="粗蛋白(以上)\t36\t%"),
        Reading(nutrient="ash", value=0, unit="%", basis="unspecified", quote="灰分(以下)\t\t%"),
    )  # fmt: skip

    result = llm_eval.run(None, 1, ask=ask)

    s = llm_eval.score(result)
    assert s["empty_cell"] == (0, 1)
    assert s["value"] == (1, 2)  # moisture missed
    assert "✗ F1 ash（empty_cell） 標準答案「」 模型「0」" in llm_eval.render(result)


def test_an_llm_error_marks_that_product_wrong_and_goes_on(one_product):
    def ask(text, item_type, usage=None):
        raise llm.LLMFormatError("格式仍然不對")

    result = llm_eval.run(None, 1, ask=ask)

    assert all(not r["correct"] for r in result["rows"])
    assert result["rows"][0]["got"].startswith("［錯誤］")


@pytest.mark.parametrize("error", [llm.LLMConfigError("缺少設定"), llm.LLMBudgetError("上限")])
def test_settings_and_budget_errors_stop_the_run(one_product, error):
    def ask(text, item_type, usage=None):
        raise error

    with pytest.raises(type(error)):
        llm_eval.run(None, 1, ask=ask)


def test_save_writes_one_row_per_case(one_product, tmp_path):
    result = llm_eval.run(None, 1, ask=model_reading())

    path = llm_eval.save(result, tmp_path)

    with path.open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == len(result["rows"]) == 16
