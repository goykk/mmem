import math

from mmem.eval.metrics import accuracy, bootstrap_ci, mean, p95, pass_pow_k


def test_accuracy():
    assert accuracy([True, False, True, True]) == 0.75
    assert math.isnan(accuracy([]))


def test_p95_picks_top_tail_not_max():
    values = [float(v) for v in range(1, 101)]  # 1..100
    assert p95(values) == 95.0
    assert p95([12.0]) == 12.0


def test_pass_pow_k_requires_all_runs_success():
    runs = [[True, True], [True, False], [True, True]]
    assert pass_pow_k(runs, k=2) == 2 / 3


def test_pass_pow_k_ignores_insufficient_runs():
    assert math.isnan(pass_pow_k([[True, True]], k=5))


def test_bootstrap_ci_bounds():
    low, high = bootstrap_ci([True] * 8 + [False] * 4)
    assert 0.0 <= low <= high <= 1.0


def test_mean_ignores_empty():
    assert math.isnan(mean([]))
