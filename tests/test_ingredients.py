"""Ingredient groups: the same answer in Python and in PostgreSQL, and none of the
substring traps found in the real snapshot."""

import pytest

from petfood import ingredients

CASES = [
    # (group, text, in the group?)
    ("fish", "雞肉、鮭魚油", True),
    ("fish", "鮪魚、柴魚片", True),
    ("fish", "魚膠", True),
    ("fish", "Salmon, chicken", True),
    ("fish", "雞肉、魚腥草", False),
    ("fish", "cod liver", True),
    ("fish", "coconut", False),
    ("chicken", "雞肉粉", True),
    ("chicken", "火雞肉", False),
    ("chicken", "雞蛋", False),
    ("turkey", "火雞肉", True),
    ("beef", "牛肉、牛磺酸", True),
    ("beef", "雞肉、牛磺酸", False),
    ("beef", "牛奶、牛蒡、牛樟芝、蝸牛", False),
    ("horse", "馬鈴薯", False),
    ("horse", "馬肉", True),
    ("lamb", "羊栖菜", False),
    ("lamb", "羊肉", True),
    ("lamb", "羊奶粉", False),
    ("venison", "鹿角菜", False),
    ("venison", "鹿肉", True),
    ("egg", "水解蛋白、蛋白質", False),
    ("egg", "雞蛋、蛋黃", True),
    ("egg", "eggplant", False),
    ("dairy", "羊奶粉", True),
    ("grain", "糙米、燕麥", True),
    ("grain", "蝦米", False),
    ("seafood", "綠貽貝", True),
    ("soy", "大豆蛋白", True),
]


@pytest.mark.parametrize(("group", "text", "expected"), CASES)
def test_group_in_python(group, text, expected):
    assert bool(ingredients.matches(group, text)) is expected


def test_python_and_postgresql_agree(conn):
    for group, text, expected in CASES:
        got = conn.execute("SELECT %s ~* %s", (text, ingredients.sql_pattern(group))).fetchone()[0]
        assert got is expected, (group, text)


def test_matches_returns_the_evidence():
    assert ingredients.matches("fish", "雞肉、鮭魚油、鮪魚") == ["鮭", "魚", "鮪", "魚"]
