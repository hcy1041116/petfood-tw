"""Parse the free-text nutrition field (`fnut`) into numbers.

There is no mandatory format (MOA labelling guidance: 「目前無統一格式或強制標示項目」),
so filers write it in two families of styles, and many variants of each:

- guaranteed analysis, US style:  粗蛋白5.0%以上、水分20%(max)、蛋白質 ≥ 2.2％
- Taiwan food nutrition label:    每一份量 320 公克 … 每100公克 蛋白質 17.2 公克

How it works: normalise the text (full-width to half-width, 灰份/灰質/粗灰粉 -> 灰分,
spaces inside a name dropped), find
every nutrient name, and read the stretch of text up to the next nutrient name
for a number, its unit, a bound (以上/以下/min/max/≥/≤) and the basis set by the
nearest header before it (每100公克, 每份, 每3g). Then express each value per
100 g: mass nutrients as % (g per 100 g), energy as kcal per 100 g, or None
when the text does not say how much food the number refers to.

Bump PARSER_VERSION whenever the output can change, so stored results get
re-parsed.
"""

import re
import unicodedata
from dataclasses import dataclass

PARSER_VERSION = "9"

# canonical key -> names as filers write them (longer names are tried first)
NUTRIENTS = {
    "energy": ["熱量", "代謝能"],
    "protein": ["粗蛋白質", "粗蛋白", "蛋白質", "蛋白", "crude protein", "protein"],
    "sat_fat": ["飽和脂肪"],
    "trans_fat": ["反式脂肪"],
    "fat": ["粗脂肪", "粗脂質", "脂肪", "脂質", "油脂", "crude fat", "fat"],
    "fiber": ["粗纖維", "膳食纖維", "纖維", "crude fiber", "crude fibre", "fiber", "fibre"],
    "ash": ["粗灰分", "灰分", "ash"],
    "moisture": ["水分", "moisture"],
    "carbohydrate": ["碳水化合物", "carbohydrate"],
    "sugar": ["糖"],
    "sodium": ["鈉"],
    "calcium": ["鈣"],
    "phosphorus": ["磷"],
    "potassium": ["鉀"],
    "magnesium": ["鎂"],
    "taurine": ["牛磺酸"],
}
CJK = r"一-鿿"
# 糖 only on its own (not 葡萄糖); 鈣/磷 not as part of a ratio (鈣磷比)
_SPECIAL = {
    "糖": rf"(?<![{CJK}])糖(?![{CJK}])",
    "鈣": r"鈣(?!磷比|比)",
    "磷": r"磷(?!比)",
    "蛋白": r"蛋白(?![酶酵])",
}
_NAME_TO_KEY = {name: key for key, names in NUTRIENTS.items() for name in names}


def _name_pattern(name: str) -> str:
    if name in _SPECIAL:
        return _SPECIAL[name]
    if name.isascii():
        return rf"\b{re.escape(name)}\b"
    return re.escape(name)


NAME_RE = re.compile(
    "|".join(
        f"(?P<n{i}>{_name_pattern(n)})"
        for i, n in enumerate(sorted(_NAME_TO_KEY, key=len, reverse=True))
    ),
    re.IGNORECASE,
)
_GROUP_NAME = {f"n{i}": n for i, n in enumerate(sorted(_NAME_TO_KEY, key=len, reverse=True))}

NUMBER_RE = re.compile(r"\d+(?:\.\d+)?|\.\d+")  # ".9" is written too
UNIT_RE = re.compile(
    r"\s*(mg/kg|mg/100\s*g|g/100\s*g|kcal/kg|kcal/100\s*g|ppm|IU/kg|IU|%|kcal|大卡|千卡|卡|"
    r"毫克|mg|公克|克|g|微克|μg|mcg)",
    re.IGNORECASE,
)
BRACKET_UNIT_RE = re.compile(r"\(\s*(%|mg/kg|ppm|g|mg|IU/kg)\s*\)", re.IGNORECASE)
PER_ITEM_RE = re.compile(r"\s*/\s*(100\s*(?:g|公克|克|ml|毫升)|kg|包|罐|支|顆|錠|片|條|份)")
BOUND_RE = re.compile(
    r"以上|以下|不低於|不少於|不高於|不超過|不多於|至少|最低|最少|最小|最高|最多|最大|大約|約|"
    r"≥|≤|>|<|↑|↓|\bmin\b|\bmax\b|minimum|maximum",
    re.IGNORECASE,
)
MIN_WORDS = {
    "以上",
    "不低於",
    "不少於",
    "至少",
    "最低",
    "最少",
    "最小",
    "≥",
    ">",
    "↑",
    "min",
    "minimum",
}
MAX_WORDS = {
    "以下",
    "不高於",
    "不超過",
    "不多於",
    "最高",
    "最多",
    "最大",
    "≤",
    "<",
    "↓",
    "max",
    "maximum",
}

PER_100G_RE = re.compile(r"每\s*100\s*(?:公克|克|g|ml|毫升)", re.IGNORECASE)
SERVING_RE = re.compile(
    r"每一份量\s*(?P<size>\d+(?:\.\d+)?)?|每\s*(?P<size2>\d+(?:\.\d+)?)\s*(?:公克|克|g)|"
    r"每份|每(?:包|罐|支|顆|錠|片|條|匙)",
    re.IGNORECASE,
)
UNIT_NAMES = {
    "大卡": "kcal",
    "千卡": "kcal",
    "卡": "kcal",
    "kcal": "kcal",
    "毫克": "mg",
    "mg": "mg",
    "公克": "g",
    "克": "g",
    "g": "g",
    "微克": "ug",
    "μg": "ug",
    "mcg": "ug",
}


@dataclass(frozen=True)
class Nutrient:
    key: str
    value: float
    unit: str | None  # %, g, mg, ug, kcal, mg/kg, ppm, IU, ...
    bound: str | None  # min, max, approx, or None (stated as is)
    basis: str  # per_100g, per_serving, per_pack, unspecified
    serving_g: float | None
    per_100g: float | None  # % for mass nutrients, kcal for energy
    raw: str


# a name written with spaces or tabs inside (粗 蛋 白, 水 分: 1,026 texts on 2026-12-30)
_SPACED_NAMES = [
    (re.compile("[ \t]*".join(map(re.escape, name))), name)
    for name in sorted(
        {n for names in NUTRIENTS.values() for n in names if not n.isascii() and len(n) > 1},
        key=len,
        reverse=True,
    )
]
_NUMBER_NEXT = r"(?=[ \t]*[:：]?[ \t]*\d)"
# how ash is written, counted on 2026-12-30: 灰質 2,123, 粗灰粉 721, 灰粉 355, 粗灰質 111,
# 粗灰 166, 生灰 (粗 mistyped) 50, and a bare 灰 right before its number
_ASH = [
    (re.compile(r"灰[ \t]*[分份質粉]"), "灰分"),
    (re.compile(r"粗[ \t]*灰(?!分)"), "粗灰分"),
    (re.compile(r"生灰" + _NUMBER_NEXT), "粗灰分"),
    (re.compile(rf"(?<![{CJK}])灰(?!分){_NUMBER_NEXT}"), "灰分"),
]


# 水份 also with spaces inside (水  份, 水　份): 561 product versions on 2026-12-31
_PLAIN = [
    (re.compile(old), new) for old, new in ((r"水[ \t]*份", "水分"), ("≧", "≥"), ("≦", "≤"))
]


def _normalize_mapped(text: str) -> tuple[str, list[tuple[int, int]]]:
    """The normalised text, and for each of its characters the span of the original
    text it came from, so a snippet can be shown exactly as the filer wrote it."""
    chars: list[str] = []
    spans: list[tuple[int, int]] = []
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFKC", ch):
            chars.append(c)
            spans.append((i, i + 1))
    t = "".join(chars)
    for pattern, new in (*_ASH, *_PLAIN, *_SPACED_NAMES):
        parts: list[str] = []
        new_spans: list[tuple[int, int]] = []
        last = 0
        for m in pattern.finditer(t):
            parts.append(t[last : m.start()])
            new_spans += spans[last : m.start()]
            whole = (spans[m.start()][0], spans[m.end() - 1][1])
            parts.append(new)
            new_spans += [whole] * len(new)
            last = m.end()
        parts.append(t[last:])
        new_spans += spans[last:]
        t, spans = "".join(parts), new_spans
    return t, spans


def normalize(text: str) -> str:
    return _normalize_mapped(text or "")[0]


def _bases(text: str) -> list[tuple[int, str, float | None]]:
    """(position, basis, serving size in g) for every basis header in the text."""
    marks = [(m.start(), "per_100g", 100.0) for m in PER_100G_RE.finditer(text)]
    serving = None  # the last serving size given (每一份量 150 公克), for a later bare 每份
    for m in SERVING_RE.finditer(text):
        if PER_100G_RE.match(text, m.start()):
            continue
        size = m.group("size") or m.group("size2")
        if size:
            serving = float(size)
        if serving == 100:
            marks.append((m.start(), "per_100g", 100.0))
        else:
            marks.append((m.start(), "per_serving", serving))
    return sorted(marks)


def _bound(window: str) -> str | None:
    for m in BOUND_RE.finditer(window):
        word = m.group(0).lower()
        if word in MIN_WORDS:
            return "min"
        if word in MAX_WORDS:
            return "max"
        return "approx"
    return None


def _per_100g(key, value, unit, basis, serving_g) -> float | None:
    if unit is None:
        return None
    u = unit.lower().replace(" ", "")
    if key == "energy":
        if u == "kcal/100g":
            return value
        if u == "kcal/kg":
            return value / 10
        if u != "kcal":
            return None
    elif u == "%" or u == "g/100g":
        return value
    elif u == "mg/100g":
        return value / 1000
    elif u in ("mg/kg", "ppm"):
        return value / 10000
    elif u not in ("g", "mg", "ug"):
        return None
    scale = {"g": 1, "mg": 1e-3, "ug": 1e-6, "kcal": 1}[u]
    if basis == "per_100g":
        return value * scale
    if basis == "per_serving" and serving_g:
        return value * scale / serving_g * 100
    return None


def parse(text: str | None) -> list[Nutrient]:
    text = text or ""
    t, spans = _normalize_mapped(text)
    names = list(NAME_RE.finditer(t))
    bases = _bases(t)
    out = []
    for i, m in enumerate(names):
        name = _GROUP_NAME[m.lastgroup]
        key = _NAME_TO_KEY[name]
        end = names[i + 1].start() if i + 1 < len(names) else len(t)
        # stop at the next header too: an empty cell must not borrow 每100公克's "100"
        end = min([end, *(pos for pos, _, _ in bases if m.end() <= pos < end)])
        window = t[m.end() : end]
        num = NUMBER_RE.search(window)
        if not num:
            continue
        value = float(num.group(0))
        unit_m = UNIT_RE.match(window, num.end())
        unit = None
        tail_end = num.end()
        if unit_m:
            unit = UNIT_NAMES.get(unit_m.group(1).lower(), unit_m.group(1))
            tail_end = unit_m.end()
        else:
            bracket = BRACKET_UNIT_RE.search(window[: num.start()])
            if bracket:
                unit = bracket.group(1)
        basis, serving_g = "unspecified", None
        for pos, b, size in bases:
            if pos <= m.start():
                basis, serving_g = b, size
        per_item = PER_ITEM_RE.match(window, tail_end)
        if per_item:
            what = per_item.group(1).replace(" ", "")
            if what.startswith("100"):
                unit = f"{unit}/100g" if unit else unit
                basis, serving_g = "per_100g", 100.0
            elif what == "kg":
                unit = f"{unit}/kg" if unit else unit
            else:
                basis, serving_g = "per_pack", None
            tail_end = per_item.end()
        bound = _bound(window[: tail_end + 8])
        out.append(
            Nutrient(
                key=key,
                value=value,
                unit=unit,
                bound=bound,
                basis=basis,
                serving_g=serving_g,
                per_100g=_per_100g(key, value, unit, basis, serving_g),
                raw=_original(text, spans, m.start(), min(end, m.end() + tail_end + 8)),
            )
        )
    return out


def _original(text: str, spans: list[tuple[int, int]], start: int, stop: int) -> str:
    """The filer's own text behind normalised characters start..stop."""
    # an opening bracket at the end belongs to the next heading (【熱量】)
    return text[spans[start][0] : spans[stop - 1][1]].strip().rstrip("【（([［").strip()


def _rank(n: Nutrient) -> tuple:
    return (n.per_100g is None, n.unit != "%", {"per_100g": 0, "unspecified": 1}.get(n.basis, 2))


def best(values: list[Nutrient]) -> dict[str, Nutrient]:
    """One value per nutrient: a per-100 g figure over one we cannot scale, % over
    grams, a per-100 g header over per-serving; ties keep the first in the text."""
    chosen: dict[str, Nutrient] = {}
    for n in values:
        if n.key not in chosen or _rank(n) < _rank(chosen[n.key]):
            chosen[n.key] = n
    return chosen


DOG_RE = re.compile(r"犬|狗|汪|dog|puppy|canine", re.IGNORECASE)
CAT_RE = re.compile(r"貓|喵|cat|kitten|feline", re.IGNORECASE)


def species(text: str | None) -> str | None:
    """dog, cat, dog_cat, or None when the text names neither."""
    t = normalize(text or "")
    dog, cat = bool(DOG_RE.search(t)), bool(CAT_RE.search(t))
    if dog and cat:
        return "dog_cat"
    return "dog" if dog else "cat" if cat else None
