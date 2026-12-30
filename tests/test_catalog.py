"""How one stated amount is written on the page."""

from petfood import catalog


def test_a_unit_that_names_its_basis_gets_no_second_basis():
    n = {"value": 57, "unit": "kcal/100g", "bound": None, "basis": "unspecified"}
    assert catalog.describe(n) == "57 kcal/100g"


def test_an_unstated_basis_is_said_in_words():
    n = {"value": 3.2, "unit": "g", "bound": "min", "basis": "unspecified"}
    assert catalog.describe(n) == "3.2 g 以上（未註明基準）"
