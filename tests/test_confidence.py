from mmem.memory.confidence import from_outcomes


def test_prior_starts_at_half():
    assert from_outcomes(0, 0) == 0.5


def test_single_success_stays_at_the_cap():
    """一次成功最多到 0.6，进不了"可直接参考"档（门槛 0.65）。"""
    assert from_outcomes(1, 0) == 0.6
    assert from_outcomes(2, 0) > 0.65


def test_more_successes_raise_confidence():
    assert from_outcomes(4, 0) > from_outcomes(2, 0) > 0.5


def test_failures_pull_confidence_down():
    assert from_outcomes(3, 1) < from_outcomes(3, 0)
    assert from_outcomes(1, 3) < 0.5


def test_confidence_is_bounded():
    assert 0.0 < from_outcomes(0, 50) < 0.5
    assert from_outcomes(50, 0) < 1.0
