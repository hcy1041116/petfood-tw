"""What the LLM may suggest for an R2 or R3 issue, how it is asked, and the checks a
suggestion must pass before a person can approve it as is.

The model only reads: it copies numbers, units, bounds and the basis from the text,
with a verbatim quote for each. Converting to per 100 g is done by the parser's own
code (`nutrition._per_100g`), never by the model. Three kinds of suggestion:

- extract     the text has numbers: here they are
- no_value    the text has no numbers for any tracked nutrient (R2 only)
- unreliable  the text's own numbers are impossible: do not use these nutrients (R3 only)

A suggestion is *blocked* when a check fails: a quote is not in the text, a number is
not in its quote, it leaves the issue unsolved, or the rules find a new problem with it.
"""

from __future__ import annotations

import math
import re
from typing import Literal

from pydantic import BaseModel, Field

from petfood import llm, nutrition
from petfood.rules import check_nutrients

KEYS = tuple(nutrition.NUTRIENTS)
NutrientKey = Literal[KEYS]  # type: ignore[valid-type]
Unit = Literal[
    "%", "g", "mg", "ug", "kcal", "kcal/kg", "kcal/100g", "g/100g", "mg/100g", "mg/kg",
    "ppm", "IU", "IU/kg",
]  # fmt: skip
RULES = ("R2", "R3")


class Reading(BaseModel):
    nutrient: NutrientKey
    value: float
    unit: Unit
    bound: Literal["min", "max", "approx"] | None = None
    basis: Literal["per_100g", "per_serving", "per_pack", "unspecified"]
    serving_g: float | None = None
    quote: str = Field(description="原文中這個數值所在的片段，逐字照抄，含營養素名稱和數字")


class Suggestion(BaseModel):
    kind: Literal["extract", "no_value", "unreliable"]
    values: list[Reading] = Field(default_factory=list)
    unreliable: list[NutrientKey] = Field(default_factory=list)  # type: ignore[valid-type]
    quote: str = Field(default="", description="unreliable 時，原文中矛盾的片段，逐字照抄")
    reason: str = Field(description="一兩句中文，說明判斷依據")


NAMES = "、".join(f"{k}={'/'.join(v[:2])}" for k, v in nutrition.NUTRIENTS.items())

SYSTEM = f"""你是寵物食品標示資料的校對助理。只根據使用者給的「營養成分原文」回答：不用常識補值、不推測、不換算。

營養素代號（只處理這些，其他營養素不要列）：{NAMES}。

kind 三選一：
- extract：原文有寫數值。values 列出原文寫的每一個上述營養素的數值。
- no_value：原文沒有任何上述營養素的數值，例如只有營養素名稱、表格的數值格是空的、只寫「-」或寫的是別的東西。values 留空。
- unreliable：原文自己寫的數值不可能成立（例如每 100 公克含蛋白質 109 公克），又無法從原文看出正確的值。unreliable 列出不可信的營養素代號，quote 逐字抄出矛盾的片段。

每個數值：
- value、unit 照原文，不要換算。％ 寫 %，公克/克 寫 g，毫克 mg，微克 ug，大卡/千卡 kcal；mg/kg、ppm、kcal/kg、IU 照寫。
- bound：以上、至少、不低於、min、≥ → min；以下、最多、不超過、max、≤ → max；約 → approx；沒寫 → null。
- basis：數值在「每100公克」底下 → per_100g；在「每份」或「每 N 公克」底下 → per_serving，serving_g 填一份幾公克（原文沒寫就 null）；每包、每罐 → per_pack；只寫 % 或沒寫基準 → unspecified。
- quote：從原文逐字複製這個數值所在的片段，要包含營養素名稱和數字，不要改寫。
- 同一個營養素同時有「每份」和「每100公克」的數值時，兩個都列。
- 原文沒寫的營養素不要列。表格的數值格空白（例如「糖\t\t公克(g)」「反式脂肪\t\t公克(g)」）就是沒寫：這一行不要列進 values，也不要填 0。"""


def prompt_for(text: str, item_type: str | None, issue: dict | None = None) -> str:
    """The user turn. `issue` (rule_id, message, current values) only for a review issue."""
    parts = [f"食品種類：{item_type or '（未填）'}"]
    if issue and issue.get("rule_id") == "R3":
        current = "\n".join(
            f"- {k}：每 100 公克 {v[0]:g}（{v[1] or '沒寫上下限'}），解析器讀的原文「{v[2]}」"
            if v[0] is not None
            else f"- {k}：無法換算，原文「{v[2]}」"
            for k, v in issue["current"].items()
        )
        parts.append(
            f"規則找到的問題：{issue['message']}\n解析器目前的讀法：\n{current}\n"
            "請判斷是解析器讀錯（kind=extract，列出這些營養素正確的讀法），"
            "還是原文本身寫錯（kind=unreliable）。"
        )
    parts.append(f"營養成分原文：\n<<<\n{text}\n>>>")
    return "\n\n".join(parts)


def ask(text: str, item_type: str | None, issue: dict | None = None, usage=None) -> Suggestion:
    return llm.ask_json(prompt_for(text, item_type, issue), Suggestion, system=SYSTEM, usage=usage)


# ── checks ─────────────────────────────


def _squash(s: str) -> str:
    """Compare text the way a person reads it: NFKC, whitespace ignored (tabs in table
    text come back as spaces, or not at all). Numbers are checked on the quote itself."""
    return re.sub(r"\s+", "", nutrition.normalize(s))


def _numbers(s: str) -> list[float]:
    return [float(m) for m in nutrition.NUMBER_RE.findall(nutrition.normalize(s))]


def to_nutrients(s: Suggestion) -> list[nutrition.Nutrient]:
    return [
        nutrition.Nutrient(
            key=r.nutrient,
            value=r.value,
            unit=r.unit,
            bound=r.bound,
            basis=r.basis,
            serving_g=r.serving_g,
            per_100g=nutrition._per_100g(r.nutrient, r.value, r.unit, r.basis, r.serving_g),
            raw=r.quote,
        )
        for r in s.values
    ]


def chosen(s: Suggestion) -> dict[str, nutrition.Nutrient]:
    """One reading per nutrient, picked the way the parser picks (per 100 g first)."""
    return nutrition.best(to_nutrients(s))


def apply(current: dict[str, tuple], s: Suggestion) -> dict[str, tuple]:
    """The product's nutrients {key: (per_100g, bound, raw)} if `s` were written back."""
    merged = dict(current)
    if s.kind == "extract":
        for key, n in chosen(s).items():
            merged[key] = (n.per_100g, n.bound, n.raw)
    elif s.kind == "unreliable":
        for key in s.unreliable:
            bound, raw = current.get(key, (None, None, s.quote))[1:]
            merged[key] = (None, bound, raw)
    return merged


def check(
    s: Suggestion,
    rule_id: str,
    field: str,
    text: str,
    item_type: str | None,
    current: dict[str, tuple],
    involved: set[str] | None = None,
) -> list[str]:
    """Reasons to block `s`; empty means it passed. `current` is what the product has now;
    `involved` the nutrients the R3 issue is about (unreliable may name only those)."""
    reasons = []
    allowed = {"R2": ("extract", "no_value"), "R3": ("extract", "unreliable")}[rule_id]
    if s.kind not in allowed:
        reasons.append(f"{rule_id} 的建議只能是 {' 或 '.join(allowed)}，不能是 {s.kind}")
    if s.kind == "extract" and not s.values:
        reasons.append("kind 是 extract，卻沒有任何數值")
    if s.kind != "extract" and s.values:
        reasons.append(f"kind 是 {s.kind}，卻列了數值")
    if s.kind == "unreliable":
        if not s.unreliable:
            reasons.append("kind 是 unreliable，卻沒有列出哪個營養素不可信")
        if involved is not None:
            unrelated = [k for k in s.unreliable if k not in involved]
            if unrelated:
                reasons.append(f"標成不可信的營養素跟這個問題無關：{'、'.join(unrelated)}")
        unknown = [k for k in s.unreliable if k not in current]
        if unknown:
            reasons.append(f"標成不可信的營養素目前沒有數值：{'、'.join(unknown)}")
        if not s.quote.strip() or _squash(s.quote) not in _squash(text):
            reasons.append(f"引用的原文找不到：「{s.quote}」")

    source = _squash(text)
    for r in s.values:
        if not r.quote.strip() or _squash(r.quote) not in source:
            reasons.append(f"{r.nutrient}：引用的原文找不到：「{r.quote}」")
        elif not any(math.isclose(n, r.value, rel_tol=1e-9) for n in _numbers(r.quote)):
            reasons.append(f"{r.nutrient}：數值 {r.value:g} 不在引用的原文裡：「{r.quote}」")

    if rule_id == "R3" and s.kind == "extract":
        for key, n in chosen(s).items():
            if n.per_100g is None and current.get(key, (None,))[0] is not None:
                reasons.append(
                    f"{key}：新的讀法換算不出每 100 公克，等於把值丟掉；原文有錯應該用 unreliable"
                )

    before = {(f[0], f[1]) for f in check_nutrients(current, item_type)}
    after_findings = check_nutrients(apply(current, s), item_type)
    after = {(f[0], f[1]) for f in after_findings}
    if rule_id == "R3" and (rule_id, field) in after:
        reasons.append("套用之後規則還是找到同一個問題")
    for f in after_findings:
        if (f[0], f[1]) not in before:
            reasons.append(f"套用之後出現新的問題：{f[0]} {f[1]} {f[3]}")
    return reasons
