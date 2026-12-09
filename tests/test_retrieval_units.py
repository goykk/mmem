from datetime import datetime, timedelta, timezone

import pytest

from mmem.retrieval.contract import (
    TIER_CHECK,
    TIER_DIRECT,
    TIER_REFERENCE,
    assign_tier,
    humanize,
    requires_confirmation,
)
from mmem.retrieval.scoring import (
    HALF_LIFE_DAYS,
    Parts,
    batch_matched,
    evidence_strength,
    match_ratio,
    recency_score,
)

NOW = datetime(2025, 12, 1, tzinfo=timezone.utc)

TRIGGER = {
    "all": [
        {"field": "asset_model", "op": "eq", "value": "X-300"},
        {"field": "batch", "op": "eq", "value": "B2025Q1"},
        {"field": "fault_code", "op": "eq", "value": "E1042"},
    ]
}
CTX = {"asset_model": "X-300", "batch": "B2025Q1", "fault_code": "E1042"}


def test_match_ratio_full_and_partial():
    assert match_ratio(TRIGGER, CTX) == 1.0
    assert match_ratio(TRIGGER, {**CTX, "batch": "B2024Q3"}) == pytest.approx(2 / 3)


def test_batch_matched_detects_cross_batch():
    assert batch_matched(TRIGGER, CTX) is True
    assert batch_matched(TRIGGER, {**CTX, "batch": "B2024Q3"}) is False


def test_batch_absent_means_no_restriction():
    no_batch = {"all": [{"field": "fault_code", "op": "eq", "value": "E1042"}]}
    assert batch_matched(no_batch, CTX) is True


def test_recency_halves_at_half_life():
    reference = NOW - timedelta(days=365)
    assert recency_score(reference, "fault_mode", NOW) == pytest.approx(0.5, abs=1e-6)
    slower = recency_score(reference, "device_param", NOW)
    assert slower > 0.5, "设备参数类半衰期更长，同时点应更可信"


def test_recency_never_grows_for_future_reference():
    assert recency_score(NOW + timedelta(days=30), "fault_mode", NOW) == 1.0


def test_evidence_strength_saturates():
    assert evidence_strength(0) == 0.0
    assert evidence_strength(5) == 1.0
    assert evidence_strength(99) == 1.0


def test_total_score_uses_documented_weights():
    parts = Parts(match=1.0, confidence=0.5, recency=0.5, evidence=0.4, semantic=0.3, penalty=0.0)
    expected = 0.40 * 1.0 + 0.25 * 0.5 + 0.15 * 0.5 + 0.10 * 0.4 + 0.10 * 0.3
    assert parts.total == pytest.approx(expected)


def test_risk_penalty_reduces_score():
    base = Parts(1.0, 0.6, 0.8, 0.6, 0.5, penalty=0.0)
    risky = Parts(1.0, 0.6, 0.8, 0.6, 0.5, penalty=0.15)
    assert risky.total < base.total


def test_half_life_matches_plan():
    assert HALF_LIFE_DAYS == {"device_param": 540.0, "fault_mode": 365.0, "field_tip": 120.0}


def test_tier_direct_needs_full_match_and_clean_state():
    assert (
        assign_tier(
            match_ratio=1.0,
            same_batch=True,
            confidence=0.75,
            recency=0.9,
            status="active",
            opposed=0,
        )
        == TIER_DIRECT
    )


def test_single_success_confidence_stays_below_direct():
    assert (
        assign_tier(
            match_ratio=1.0,
            same_batch=True,
            confidence=0.6,
            recency=0.9,
            status="active",
            opposed=0,
        )
        == TIER_CHECK
    )


def test_cross_batch_is_never_recommended():
    assert (
        assign_tier(
            match_ratio=1.0,
            same_batch=False,
            confidence=0.9,
            recency=1.0,
            status="active",
            opposed=0,
        )
        == TIER_REFERENCE
    )


def test_dispute_downgrades_to_check():
    assert (
        assign_tier(
            match_ratio=1.0,
            same_batch=True,
            confidence=0.9,
            recency=1.0,
            status="disputed",
            opposed=1,
        )
        == TIER_CHECK
    )


def test_partial_match_downgrades_to_check():
    assert (
        assign_tier(
            match_ratio=0.67,
            same_batch=True,
            confidence=0.9,
            recency=1.0,
            status="active",
            opposed=0,
        )
        == TIER_CHECK
    )


def test_stale_experience_downgrades_to_check():
    assert (
        assign_tier(
            match_ratio=1.0,
            same_batch=True,
            confidence=0.9,
            recency=0.2,
            status="active",
            opposed=0,
        )
        == TIER_CHECK
    )


def test_humanize_matches_contract_wording():
    text = humanize(success=3, failure=1, last_at=NOW - timedelta(days=200), as_of=NOW)
    assert "3 次成功" in text and "1 次未解决" in text and "近半年无新记录" in text


def test_humanize_without_evidence():
    assert humanize(success=0, failure=0, last_at=None, as_of=NOW) == "尚无处置结果回填"


def test_confirmation_required_for_risk_or_lower_tier():
    assert requires_confirmation(risk_high=True, tier=TIER_DIRECT) is True
    assert requires_confirmation(risk_high=False, tier=TIER_CHECK) is True
    assert requires_confirmation(risk_high=False, tier=TIER_DIRECT) is False
