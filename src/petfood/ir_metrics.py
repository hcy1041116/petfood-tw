"""Ranking metrics, rater agreement and paired significance tests for retrieval eval.

Plain functions over a ranked list of ids and one question's judgments (id -> grade
0/1/2). Choices follow docs/research/2026-12-23-retrieval-eval.md:

- Unjudged ids count as grade 0, and `judged_at_k` says how much of the top k was
  judged, so a system that brings in unjudged products is visible, not hidden (§3.4).
- nDCG's ideal ranking uses every judged product of the question, not only the ones
  this system returned. Linear gain (the grade) is the main number; exponential gain
  (2^g - 1) is the sensitivity check (§3.3).
- Agreement: Cohen's kappa (unweighted, linear or quadratic weights) and
  Krippendorff's alpha (ordinal, two raters, no missing values). The alpha was checked
  against the `krippendorff` package 0.8.1 in a throwaway environment (tests).
- Confidence intervals resample whole questions: labels inside a question are not
  independent (§4.4).
- Significance: paired randomization (sign-flip) test on per-question scores, exact
  when 2^n is small; Holm for several comparisons (§3.6, Smucker et al. 2007).
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Sequence

import numpy as np


def _gain(grade: int, gain: str) -> float:
    return float(grade) if gain == "linear" else float(2**grade - 1)


def dcg(grades: Sequence[int], gain: str = "linear") -> float:
    return sum(_gain(g, gain) / math.log2(i + 2) for i, g in enumerate(grades))


def ndcg(ranked: Sequence[str], labels: dict[str, int], k: int = 10, gain: str = "linear") -> float:
    got = dcg([labels.get(i, 0) for i in ranked[:k]], gain)
    ideal = dcg(sorted(labels.values(), reverse=True)[:k], gain)
    return got / ideal if ideal > 0 else 0.0


def precision(
    ranked: Sequence[str], labels: dict[str, int], k: int = 10, min_grade: int = 2
) -> float:
    """Relevant ones in the top k, over k: a short list does not get a smaller k."""
    return sum(labels.get(i, 0) >= min_grade for i in ranked[:k]) / k


def reciprocal_rank(
    ranked: Sequence[str], labels: dict[str, int], k: int = 10, min_grade: int = 2
) -> float:
    for i, doc in enumerate(ranked[:k]):
        if labels.get(doc, 0) >= min_grade:
            return 1 / (i + 1)
    return 0.0


def judged_at_k(ranked: Sequence[str], labels: dict[str, int], k: int = 10) -> float:
    top = list(ranked[:k])
    return sum(i in labels for i in top) / len(top) if top else 1.0


# ── agreement ────────────────────────────────────────────────────────────


def confusion(x: Sequence[int], y: Sequence[int], categories=(0, 1, 2)) -> list[list[int]]:
    """Rows are the first rater's grades, columns the second's."""
    idx = {c: i for i, c in enumerate(categories)}
    out = [[0] * len(categories) for _ in categories]
    for a, b in zip(x, y, strict=True):
        out[idx[a]][idx[b]] += 1
    return out


def cohen_kappa(
    x: Sequence[int], y: Sequence[int], categories=(0, 1, 2), weights: str | None = None
) -> float:
    """Cohen's kappa; weights None, "linear" or "quadratic". NaN when chance agreement
    is total (both raters used one grade only), where kappa is undefined."""
    n = len(categories)
    table = np.array(confusion(x, y, categories), dtype=float)
    total = table.sum()
    if total == 0:
        return math.nan
    p = table / total
    i, j = np.indices((n, n))
    if weights is None:
        w = (i == j).astype(float)
    elif weights == "linear":
        w = 1 - np.abs(i - j) / (n - 1)
    elif weights == "quadratic":
        w = 1 - (i - j) ** 2 / (n - 1) ** 2
    else:
        raise ValueError(f"unknown weights: {weights}")
    po = (w * p).sum()
    pe = (w * np.outer(p.sum(axis=1), p.sum(axis=0))).sum()
    return math.nan if math.isclose(pe, 1.0) else float((po - pe) / (1 - pe))


def krippendorff_alpha_ordinal(x: Sequence[int], y: Sequence[int], categories=(0, 1, 2)) -> float:
    """Two raters, every unit rated by both. Coincidence matrix and the ordinal
    distance from Krippendorff (2011), "Computing Krippendorff's Alpha-Reliability"."""
    k = len(categories)
    idx = {c: i for i, c in enumerate(categories)}
    o = np.zeros((k, k))
    for a, b in zip(x, y, strict=True):
        o[idx[a], idx[b]] += 1
        o[idx[b], idx[a]] += 1
    n_c = o.sum(axis=1)
    n = n_c.sum()
    delta = np.zeros((k, k))
    for c in range(k):
        for d in range(k):
            lo, hi = min(c, d), max(c, d)
            delta[c, d] = (n_c[lo : hi + 1].sum() - (n_c[c] + n_c[d]) / 2) ** 2
    observed = (o * delta).sum()
    expected = (np.outer(n_c, n_c) * delta).sum()
    return math.nan if expected == 0 else float(1 - (n - 1) * observed / expected)


def cluster_bootstrap(
    pairs: dict[str, tuple[Sequence[int], Sequence[int]]],
    stat: Callable[[list[int], list[int]], float],
    n: int = 2000,
    seed: int = 0,
    level: float = 0.95,
) -> tuple[float, float]:
    """Percentile interval of `stat`, resampling whole questions with replacement."""
    rng = np.random.default_rng(seed)
    keys = list(pairs)
    values = []
    for _ in range(n):
        x: list[int] = []
        y: list[int] = []
        for q in rng.choice(len(keys), size=len(keys), replace=True):
            a, b = pairs[keys[q]]
            x += list(a)
            y += list(b)
        values.append(stat(x, y))
    if all(math.isnan(v) for v in values):  # undefined in every resample: say so
        return math.nan, math.nan
    tail = (1 - level) / 2 * 100
    lo, hi = np.nanpercentile(values, [tail, 100 - tail])
    return float(lo), float(hi)


# ── significance ─────────────────────────────────────────────────────────


def randomization_test(
    a: Sequence[float], b: Sequence[float], n: int = 100_000, seed: int = 0
) -> float:
    """Two-sided paired sign-flip test of mean(a - b). Exact over all 2^q sign patterns
    when that is at most n, otherwise n random patterns (the observed one included)."""
    d = np.asarray(a, dtype=float) - np.asarray(b, dtype=float)
    observed = abs(d.mean())
    eps = 1e-12
    if 2 ** len(d) <= n:
        signs = np.array(list(itertools.product((1, -1), repeat=len(d))))
        return float(np.mean(np.abs((signs * d).mean(axis=1)) >= observed - eps))
    rng = np.random.default_rng(seed)
    signs = rng.choice((1, -1), size=(n, len(d)))
    hits = np.sum(np.abs((signs * d).mean(axis=1)) >= observed - eps)
    return float((hits + 1) / (n + 1))


def holm(pvalues: dict[str, float]) -> dict[str, float]:
    """Holm-Bonferroni adjusted p-values, kept monotone and capped at 1."""
    order = sorted(pvalues, key=pvalues.get)
    m = len(order)
    out, running = {}, 0.0
    for i, name in enumerate(order):
        running = max(running, min(1.0, pvalues[name] * (m - i)))
        out[name] = running
    return out
