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
    # grains the 2026-12-24 count found missing (products in the snapshot)
    ("grain", "研磨高粱", True),  # 高粱 ~550
    ("grain", "玉蜀黍粉", True),  # corn by its other name ~150
    ("grain", "13榖粉", True),  # the variant 榖
    ("grain", "紅黍、珍珠粟、日本稗子", True),
    ("grain", "中白糠", True),
    ("grain", "麩皮", True),
    ("grain", "麩質", True),
    ("grain", "Brown rice, millet, sorghum", True),
    ("grain", "麥芽糊精", True),  # starch, usually from corn or wheat: a judgment call
    # and words that only look like grain
    ("grain", "穀胱甘肽、榖胱甘肽、穀氨酸、聚榖胺酸", False),
    ("grain", "麥蘆卡蜂蜜、麥盧卡蜂蜜", False),  # Manuka honey
    ("grain", "奈米天然毒素吸附劑", False),
    ("grain", "奧米加3脂肪酸", False),
    ("grain", "含5%玉米黃素", False),  # zeaxanthin, from marigold
    ("grain", "乾燥米麴菌發酵萃取物", False),  # the koji mould, by name
    ("grain", "麩胺酸、麩醯胺酸、L-麩酸鈉", False),  # amino acids
    ("grain", "不含麩質、無麩質", False),  # a claim, not an ingredient
    ("grain", "黑醋粟、加州罌粟", False),
    ("grain", "Licorice", False),
    ("grain", "研磨高梁", True),  # 高粱 misspelt
    ("grain", "藜麥、蕎麥、黎麥", False),
    ("grain", "洋車前子穀與籽", False),  # psyllium husk, 殼 written 穀
    ("grain", "麥門冬、麥冬、麥飯石粉", False),  # a herb and a stone
    ("grain", "米蕈多醣體、米豆、米麹菌、乾米曲霉發酵提取物", False),
    ("grain", "米諾魚、歐米伽3、乾米麴霉發酵提取物、丹麥鯡魚、穀聚醣", False),
    # leaves, a gum and silk from cereal plants: products named 無穀 list them
    ("grain", "大麥草、大麥若葉、小麥草、大麥苗、大麥嫩葉、玉米糖膠、玉米鬚", False),
    ("grain", "玉米筍", True),  # the ear itself  # pseudo-grains: 175 products named 無穀 list 藜麥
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
