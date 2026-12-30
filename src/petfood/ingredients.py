"""Ingredient groups for "不要魚" / "要雞肉" style conditions.

Each group is one regular expression that works the same in Python `re` and in
PostgreSQL's `~` (lookahead and lookbehind only), so a filter can run in SQL and be
re-checked in Python. The exceptions come from the 2026-12-17 open-data snapshot,
where plain substrings would be wrong on thousands of products:
牛 in 牛磺酸 (19,484 filings), 馬 in 馬鈴薯 (7,181), 蛋 in 蛋白 (25,022),
雞 in 火雞 (5,396), plus 牛蒡, 鹿角菜, 魚腥草, 羊栖菜 and 蝸牛.

Grain was listed item by item on 2026-12-24 (every matched ingredient, by count): not
grain are 麥蘆卡 honey (455), 奈米 (119), 奧米加 (182), 玉米黃素 (221), 米麴菌 (189),
穀胱甘肽 (83), 麩胺酸 and the other amino acids, 黑醋粟, 罌粟, licorice, and the claim
「不含麩質」, 麥門冬 (a herb), 麥飯石 (a stone), 米蕈, 米豆, 米諾魚 (a fish), 丹麥 (Denmark),
洋車前子穀 (husk, 殼 written 穀) and 穀聚醣 (殼聚醣, chitosan). Barley and wheat grass
(the leaves), 玉米糖膠 (xanthan gum) and 玉米鬚 (corn silk) are not grain either: products
named 無穀 list them, as they do 藜麥. Items in fewer than 5 products were not reviewed. 高梁 is 高粱 misspelt. 藜麥 (and 黎麥, its misspelling) and 蕎麥 are left out on
purpose: 175 products named 無穀 list 藜麥.

Excluding a group is meant to be strict (an allergy, or "不要魚底"): fish oil,
fish meal and fish gelatin count as fish.
"""

from __future__ import annotations

import re

GROUPS: dict[str, tuple[str, str]] = {
    # key: (label, pattern)
    "fish": (
        "魚類",
        (
            r"(魚(?!腥草)|鮭|鮪|鱈|鯖|沙丁|鯷|鰹|鱸|鯛|鰻|秋刀|鯡|鱒|虱目|吳郭|"
            r"fish|salmon|tuna|herring|sardine|anchov|mackerel|\mcod\M)"
        ),
    ),
    "seafood": ("蝦蟹貝類", r"(蝦|蟹|貝|魷|章魚|花枝|牡蠣|蛤|淡菜|海鮮|shrimp|krill|mussel)"),
    "chicken": ("雞肉", r"((?<!火)雞(?!蛋)|chicken)"),
    "turkey": ("火雞", r"(火雞|turkey)"),
    "beef": ("牛肉", r"((?<!蝸)牛(?!磺|奶|乳|蒡|樟)|beef|bovine)"),
    "pork": ("豬肉", r"(豬|pork)"),
    "lamb": ("羊肉", r"(羊(?!奶|乳|栖|棲)|lamb|mutton)"),
    "duck": ("鴨肉", r"(鴨|duck)"),
    "venison": ("鹿肉", r"(鹿(?!角菜)|venison)"),
    "horse": ("馬肉", r"(馬肉|horse)"),
    "egg": ("蛋", r"(雞蛋|蛋黃|全蛋|蛋粉|蛋殼|鵪鶉蛋|蛋液|\meggs?\M)"),
    "dairy": ("乳製品", r"(牛奶|羊奶|牛乳|羊乳|奶粉|乳清|乳酪|起司|起士|優格|優酪|milk|cheese)"),
    "grain": (
        "穀物",
        (
            r"((?<!車前子)[穀榖](?![胱氨胺]|與籽|聚醣)|(?<![藜蕎黎丹])麥(?![蘆盧門冬草苗]|飯石|若葉|嫩葉)|"
            r"玉米(?!黃素|糖膠|鬚)|(?<![蝦奈奧歐玉])米(?![麴麹]菌|[麴麹曲]霉|蕈|豆|諾)|"
            r"高[粱梁]|黍(?!黃素)|(?<![醋罌])粟|稗|糠|(?<![無含])麩(?![胺醯酸氨])|"
            r"wheat|corn|\mrice|barley|\moat|sorghum|millet)"
        ),
    ),
    "soy": ("大豆", r"(大豆|黃豆|豆粕|\msoy)"),
}

LABELS = {key: label for key, (label, _) in GROUPS.items()}


def _python(pattern: str) -> re.Pattern:
    # PostgreSQL's word boundaries \m \M are \b in Python
    return re.compile(pattern.replace(r"\m", r"\b").replace(r"\M", r"\b"), re.IGNORECASE)


_COMPILED = {key: _python(p) for key, (_, p) in GROUPS.items()}


def sql_pattern(group: str) -> str:
    """The pattern for `ingredients ~* %s`."""
    return GROUPS[group][1]


def matches(group: str, text: str | None) -> list[str]:
    """The words in text that put it in the group: shown next to a result as evidence."""
    return [m.group(0) for m in _COMPILED[group].finditer(text or "")]
