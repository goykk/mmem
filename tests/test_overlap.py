from mmem.memory.overlap import (
    DISJOINT,
    IDENTICAL,
    OVERLAPS,
    UNDECIDABLE,
    relation,
    trigger_key,
)

BASE = {
    "all": [
        {"field": "asset_model", "op": "eq", "value": "X-200"},
        {"field": "batch", "op": "eq", "value": "B2024Q3"},
        {"field": "fault_code", "op": "eq", "value": "E1042"},
    ]
}


def test_identical_ignores_predicate_order():
    reordered = {"all": list(reversed(BASE["all"]))}
    assert relation(BASE, reordered) == IDENTICAL
    assert trigger_key(BASE) == trigger_key(reordered)


def test_identical_after_flattening_nested_all():
    nested = {"all": [BASE["all"][0], {"all": BASE["all"][1:]}]}
    assert relation(BASE, nested) == IDENTICAL
    assert trigger_key(BASE) == trigger_key(nested)


def test_same_field_different_value_is_disjoint():
    other = {
        "all": [
            {"field": "asset_model", "op": "eq", "value": "X-300"},
            {"field": "batch", "op": "eq", "value": "B2024Q3"},
            {"field": "fault_code", "op": "eq", "value": "E1042"},
        ]
    }
    assert relation(BASE, other) == DISJOINT


def test_constraints_on_unknown_fields_are_independent():
    wider = {"all": BASE["all"] + [{"field": "line", "op": "eq", "value": "L1"}]}
    # 多一个约束、两边无冲突字段 → 存在同时满足的取值，属交叠（更具体）
    assert relation(BASE, wider) == OVERLAPS


def test_in_and_eq_overlap():
    in_form = {
        "all": [
            {"field": "asset_model", "op": "in", "value": ["X-200", "X-300"]},
            {"field": "batch", "op": "eq", "value": "B2024Q3"},
        ]
    }
    exact = {
        "all": [
            {"field": "asset_model", "op": "eq", "value": "X-200"},
            {"field": "batch", "op": "eq", "value": "B2024Q3"},
        ]
    }
    assert relation(in_form, exact) == OVERLAPS


def test_any_composition_needs_arbitration():
    any_form = {
        "any": [
            {"field": "fault_code", "op": "eq", "value": "E1042"},
            {"field": "fault_code", "op": "eq", "value": "E2210"},
        ]
    }
    assert relation(any_form, BASE) == UNDECIDABLE


def test_contains_needs_arbitration():
    contains = {"all": [{"field": "fault_code", "op": "contains", "value": "E1"}]}
    assert relation(contains, BASE) == UNDECIDABLE


def test_range_against_exact():
    ranged = {
        "all": [
            {"field": "asset_model", "op": "eq", "value": "X-200"},
            {"field": "batch", "op": "eq", "value": "B2024Q3"},
            {"field": "fault_code", "op": "eq", "value": "E1042"},
            {"field": "pressure_mpa", "op": "gte", "value": 10},
        ]
    }
    assert relation(BASE, ranged) == OVERLAPS
    too_high = {
        "all": BASE["all"] + [{"field": "pressure_mpa", "op": "gte", "value": 10}]
    }
    exact_low = {"all": BASE["all"] + [{"field": "pressure_mpa", "op": "eq", "value": 5}]}
    assert relation(too_high, exact_low) == DISJOINT
