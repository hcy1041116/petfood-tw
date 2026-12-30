"""Ranking metrics, agreement statistics and significance tests, on hand-worked cases."""

import math

import pytest

from petfood import ir_metrics as m

LABELS = {"a": 2, "b": 0, "c": 1, "d": 2}  # one question's judgments


def test_ndcg_linear_gain_by_hand():
    # ranked a, b, c: DCG = 2/log2(2) + 0 + 1/log2(4) = 2.5
    # ideal from every judged label: 2, 2, 1 -> 2 + 2/log2(3) + 1/2
    ideal = 2 + 2 / math.log2(3) + 0.5
    assert m.ndcg(["a", "b", "c"], LABELS, k=3) == pytest.approx(2.5 / ideal)


def test_ndcg_exponential_gain_weights_grade_2_more():
    # gains 2^g - 1: a=3, c=1. ranked c, a: 1 + 3/log2(3); ideal a, d: 3 + 3/log2(3)
    got = m.ndcg(["c", "a"], LABELS, k=2, gain="exp")
    assert got == pytest.approx((1 + 3 / math.log2(3)) / (3 + 3 / math.log2(3)))


def test_unjudged_counts_as_not_relevant_and_shows_in_judged_at_k():
    ranked = ["x", "a", "y"]
    assert m.ndcg(ranked, LABELS, k=3) == pytest.approx(m.ndcg(["b", "a", "b"], LABELS, k=3))
    assert m.judged_at_k(ranked, LABELS, k=3) == pytest.approx(1 / 3)


def test_ndcg_with_no_relevant_product_is_zero_not_a_division_error():
    assert m.ndcg(["b"], {"b": 0}, k=10) == 0.0


def test_precision_counts_only_grades_at_or_above_the_bar():
    ranked = ["a", "b", "c", "d"]
    assert m.precision(ranked, LABELS, k=4, min_grade=2) == 0.5
    assert m.precision(ranked, LABELS, k=4, min_grade=1) == 0.75
    # fewer results than k: the missing places are not relevant
    assert m.precision(["a"], LABELS, k=10, min_grade=2) == 0.1


def test_reciprocal_rank_is_one_over_the_first_relevant_place():
    assert m.reciprocal_rank(["b", "c", "a"], LABELS, k=10, min_grade=2) == pytest.approx(1 / 3)
    assert m.reciprocal_rank(["b", "c"], LABELS, k=10, min_grade=2) == 0.0
    assert m.reciprocal_rank(["b", "c", "a"], LABELS, k=2, min_grade=2) == 0.0


# ── agreement ────────────────────────────────────────────────────────────


def test_cohen_kappa_unweighted_by_hand():
    # 2x2 table [[20, 5], [10, 15]]: po = 0.7, pe = 0.5*0.6 + 0.5*0.4 = 0.5 -> 0.4
    x = [0] * 25 + [1] * 25
    y = [0] * 20 + [1] * 5 + [0] * 10 + [1] * 15
    assert m.cohen_kappa(x, y, categories=(0, 1)) == pytest.approx(0.4)


def test_quadratic_kappa_punishes_two_grades_off_more_than_one():
    base = [0, 1, 2, 0, 1, 2]
    one_off = [1, 1, 2, 0, 1, 2]
    two_off = [2, 1, 2, 0, 1, 2]
    k1 = m.cohen_kappa(base, one_off, weights="quadratic")
    k2 = m.cohen_kappa(base, two_off, weights="quadratic")
    assert m.cohen_kappa(base, base, weights="quadratic") == pytest.approx(1.0)
    assert k2 < k1 < 1.0


def test_quadratic_kappa_by_hand():
    # x = [0, 1, 2], y = [0, 2, 2]; weights w_ij = 1 - (i-j)^2/4
    # observed agreement: (1 + 0.75 + 1) / 3; expected from margins x=(1,1,1)/3, y=(1,0,2)/3
    w = [[1 - (i - j) ** 2 / 4 for j in range(3)] for i in range(3)]
    po = (w[0][0] + w[1][2] + w[2][2]) / 3
    px, py = [1 / 3] * 3, [1 / 3, 0, 2 / 3]
    pe = sum(w[i][j] * px[i] * py[j] for i in range(3) for j in range(3))
    got = m.cohen_kappa([0, 1, 2], [0, 2, 2], weights="quadratic")
    assert got == pytest.approx((po - pe) / (1 - pe))


def test_krippendorff_alpha_ordinal_matches_the_reference_package():
    # value from the `krippendorff` package (0.8.1), level_of_measurement="ordinal",
    # computed once in a throwaway environment: see the module docstring
    x = [0, 1, 2, 2, 1, 0, 2, 1, 0, 2]
    y = [0, 1, 2, 1, 1, 0, 2, 2, 0, 2]
    assert m.krippendorff_alpha_ordinal(x, y) == pytest.approx(REFERENCE_ALPHA, abs=1e-9)
    assert m.krippendorff_alpha_ordinal([0, 1, 2], [0, 2, 2]) == pytest.approx(7 / 9, abs=1e-9)


REFERENCE_ALPHA = 0.8416666666666667


def test_confusion_matrix_rows_are_the_first_rater():
    assert m.confusion([0, 0, 2], [0, 1, 2], categories=(0, 1, 2)) == [
        [1, 1, 0],
        [0, 0, 0],
        [0, 0, 1],
    ]


def test_cluster_bootstrap_resamples_whole_questions():
    # two questions: one with perfect agreement, one with none. Resampling whole
    # questions gives some samples with only the first question (kappa 1).
    pairs = {"q1": ([0, 1, 2], [0, 1, 2]), "q2": ([0, 1, 2], [2, 0, 1])}
    lo, hi = m.cluster_bootstrap(
        pairs, lambda x, y: m.cohen_kappa(x, y, weights="quadratic"), n=500, seed=1
    )
    assert hi == pytest.approx(1.0)
    assert lo < 0


# ── significance ─────────────────────────────────────────────────────────


def test_randomization_test_finds_a_consistent_difference():
    a = [0.9, 0.8, 0.85, 0.95, 0.7, 0.9, 0.8, 0.88, 0.92, 0.75]
    b = [x - 0.3 for x in a]
    assert m.randomization_test(a, b, n=20_000, seed=0) < 0.01


def test_randomization_test_sees_no_difference_in_identical_systems():
    a = [0.1, 0.5, 0.9, 0.3]
    assert m.randomization_test(a, a, n=2_000, seed=0) == 1.0


def test_randomization_test_exact_for_few_questions():
    # 3 questions, all +1: of 8 sign patterns, 2 are as extreme (+3 and -3) -> p = 0.25
    assert m.randomization_test([1, 1, 1], [0, 0, 0], n=100_000, seed=0) == pytest.approx(0.25)


def test_holm_adjusts_in_order_and_never_decreases():
    adjusted = m.holm({"x": 0.01, "y": 0.04, "z": 0.03})
    # sorted 0.01, 0.03, 0.04 times 3, 2, 1 -> 0.03, 0.06, 0.06 (kept monotone)
    assert adjusted == pytest.approx({"x": 0.03, "z": 0.06, "y": 0.06})


def test_bootstrap_of_an_undefined_statistic_is_undefined_not_a_warning():
    pairs = {"q1": ([2, 2], [2, 2])}  # one grade only: kappa is undefined
    lo, hi = m.cluster_bootstrap(pairs, lambda x, y: m.cohen_kappa(x, y), n=20)
    assert math.isnan(lo) and math.isnan(hi)
