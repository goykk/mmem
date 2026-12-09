import pytest

from mmem.memory.confidence import PRIOR_BASELINE, from_outcomes, from_weighted_outcomes
from mmem.memory.decay import DEFAULT_CLASS, HALF_LIFE_DAYS, half_life, weight


def test_weight_halves_at_half_life():
    assert weight(0) == 1.0
    assert weight(half_life("fault_mode")) == pytest.approx(0.5, abs=1e-6)


def test_device_param_decays_slower_than_field_tip():
    assert half_life("device_param") > half_life("fault_mode") > half_life("field_tip")
    assert weight(200, "device_param") > weight(200, "field_tip")


def test_unknown_class_falls_back_to_default():
    assert half_life("不存在") == HALF_LIFE_DAYS[DEFAULT_CLASS]


def test_weighted_equals_equal_weights_when_all_fresh():
    items = [(True, 1.0), (True, 1.0), (False, 1.0)]
    assert from_weighted_outcomes(items) == pytest.approx(from_outcomes(2, 1))


def test_recent_failure_outweighs_old_success():
    """旧的成功权重被压低，新的失败占主导——这正是"证伪"能生效的地方。"""
    items = [(True, 0.2), (True, 0.2), (True, 0.2), (False, 1.0), (False, 1.0)]
    equal = from_outcomes(3, 2)
    assert from_weighted_outcomes(items) < equal


def test_all_weights_zero_falls_back_to_prior():
    assert from_weighted_outcomes([]) == 0.5


def test_prior_baseline_is_half():
    assert PRIOR_BASELINE == 0.5


def test_continuous_failures_demote_but_occasional_ones_do_not():
    """这是证伪集要测的东西：规律性失效该降权，偶发失手不该。"""
    base = [(True, 0.55), (True, 0.44)]  # 两次成功，证据偏旧

    continuous = [from_weighted_outcomes(base + [(False, 1.0)] * k) for k in range(1, 6)]
    assert any(v < PRIOR_BASELINE for v in continuous), "连续失败最终应跌破先验基线"

    occasional = base + [(True, 1.0), (False, 1.0), (True, 1.0)]
    trajectory = [from_weighted_outcomes(occasional[: len(base) + k]) for k in range(1, 4)]
    assert all(v >= PRIOR_BASELINE for v in trajectory), "单次失手不应把经验判死"
