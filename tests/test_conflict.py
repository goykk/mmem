from datetime import datetime, timezone

from mmem.memory.conflict import (
    ARBITRATE,
    DISPUTE,
    NEW,
    SUPERSEDE,
    UPDATE,
    Draft,
    Existing,
    judge,
)

TRIGGER = {
    "all": [
        {"field": "asset_model", "op": "eq", "value": "X-300"},
        {"field": "batch", "op": "eq", "value": "B2025Q1"},
        {"field": "fault_code", "op": "eq", "value": "E1042"},
    ]
}
NARROWER = {"all": TRIGGER["all"] + [{"field": "line", "op": "eq", "value": "L1"}]}


def _draft(action: str, outcome: str, day: int, trigger=TRIGGER) -> Draft:
    return Draft(
        trigger=trigger,
        action_key=action,
        outcome=outcome,
        valid_from=datetime(2025, 6, day, tzinfo=timezone.utc),
    )


def _existing(action: str, day: int, trigger=TRIGGER, confidence: float = 0.3) -> Existing:
    return Existing(
        trigger=trigger,
        action_key=action,
        valid_from=datetime(2025, 6, day, tzinfo=timezone.utc),
        confidence=confidence,
    )


def test_same_trigger_same_action_is_update():
    verdict = judge(_draft("act:a", "resolved", 10), _existing("act:a", 1))
    assert verdict.decision == UPDATE
    assert verdict.rule_hit == "identical.same_action.update"


def test_same_trigger_newer_resolved_is_supersede():
    verdict = judge(_draft("act:b", "resolved", 10), _existing("act:a", 1))
    assert verdict.decision == SUPERSEDE


def test_same_trigger_older_is_only_new():
    verdict = judge(_draft("act:b", "resolved", 1), _existing("act:a", 10))
    assert verdict.decision == NEW


def test_same_trigger_unresolved_cannot_supersede():
    """失败记录不能推翻已生效经验，否则系统会稳定推荐刚失败的做法。"""
    verdict = judge(_draft("act:b", "unresolved", 10), _existing("act:a", 1))
    assert verdict.decision == DISPUTE
    assert "不足以推翻" in verdict.reason


def test_single_success_does_not_overturn_stronger_evidence():
    """偶发成功与已被多次验证的做法并存，不互相推翻——"一次成功不是规律"的落地。"""
    strong = _existing("act:a", 1, confidence=0.714)
    verdict = judge(_draft("act:b", "resolved", 10), strong)
    assert verdict.decision == NEW
    assert verdict.rule_hit == "identical.diff_action.both_work.new"


def test_failed_alternative_does_not_supersede():
    verdict = judge(_draft("act:b", "unresolved", 10), _existing("act:a", 1, confidence=0.3))
    assert verdict.decision == DISPUTE


def test_partial_overlap_different_action_is_dispute():
    verdict = judge(_draft("act:b", "resolved", 10, NARROWER), _existing("act:a", 1))
    assert verdict.decision == DISPUTE
    assert verdict.rule_hit == "overlap.diff_action.dispute"


def test_partial_overlap_same_action_is_new():
    verdict = judge(_draft("act:a", "resolved", 10, NARROWER), _existing("act:a", 1))
    assert verdict.decision == NEW


def test_disjoint_conditions_are_new():
    other = {
        "all": [
            {"field": "asset_model", "op": "eq", "value": "X-200"},
            {"field": "batch", "op": "eq", "value": "B2024Q3"},
            {"field": "fault_code", "op": "eq", "value": "E1042"},
        ]
    }
    verdict = judge(_draft("act:b", "resolved", 10, other), _existing("act:a", 1))
    assert verdict.decision == NEW
    assert verdict.rule_hit == "disjoint.new"


def test_undecidable_goes_to_arbitration():
    any_form = {
        "any": [
            {"field": "fault_code", "op": "eq", "value": "E1042"},
            {"field": "fault_code", "op": "eq", "value": "E2210"},
        ]
    }
    verdict = judge(_draft("act:b", "resolved", 10, any_form), _existing("act:a", 1))
    assert verdict.decision == ARBITRATE
