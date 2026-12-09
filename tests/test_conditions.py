import pytest

from mmem.pipeline.conditions import ConditionError, evaluate, validate

CTX = {"asset_model": "X-200", "batch": "B2024Q3", "fault_code": "E1042"}


def test_all_requires_every_predicate():
    cond = {
        "all": [
            {"field": "fault_code", "op": "eq", "value": "E1042"},
            {"field": "asset_model", "op": "eq", "value": "X-200"},
        ]
    }
    validate(cond)
    assert evaluate(cond, CTX) is True
    assert evaluate(cond, {**CTX, "asset_model": "X-300"}) is False


def test_any_needs_one_predicate():
    cond = {
        "any": [
            {"field": "batch", "op": "eq", "value": "B2025Q1"},
            {"field": "fault_code", "op": "in", "value": ["E1042", "E2210"]},
        ]
    }
    assert evaluate(cond, CTX) is True


def test_missing_field_never_matches():
    cond = {"field": "batch", "op": "eq", "value": "B2024Q3"}
    assert evaluate(cond, {"fault_code": "E1042"}) is False


def test_unknown_operator_is_rejected():
    with pytest.raises(ConditionError, match="不支持的操作符"):
        validate({"field": "x", "op": "looks_like", "value": 1})


def test_missing_value_is_rejected_unless_exists():
    with pytest.raises(ConditionError, match="缺少 value"):
        validate({"field": "x", "op": "eq"})
    validate({"field": "x", "op": "exists"})


def test_extra_fields_are_rejected():
    with pytest.raises(ConditionError, match="多余字段"):
        validate({"field": "x", "op": "eq", "value": 1, "note": "凭直觉"})


def test_nested_condition_validates_children():
    with pytest.raises(ConditionError, match=r"all\[1\]"):
        validate({"all": [{"field": "a", "op": "eq", "value": 1}, {"field": "b"}]})
