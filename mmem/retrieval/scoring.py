"""打分。

总分 = 0.40·M + 0.25·C + 0.15·R + 0.10·E + 0.10·S − P

权重与阈值都是**初始值**，计划书要求第 10 周用消融实验校准，校准前不得当作结论。
M 条件匹配度、C 置信度、R 时效、E 证据强度、S 语义相似、P 风险惩罚。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..memory.decay import HALF_LIFE_DAYS, half_life
from ..memory.overlap import CannotCompare, conjuncts
from ..pipeline.conditions import ConditionError, evaluate

WEIGHTS = {
    "match": 0.40,
    "confidence": 0.25,
    "recency": 0.15,
    "evidence": 0.10,
    "semantic": 0.10,
}

RISK_PENALTY = {"normal": 0.0, "high": 0.15}

EVIDENCE_SATURATION = 5.0  # 5 条证据封顶，再多也不额外加分

# 这两个字段决定"是不是同一类问题"，不匹配就根本不该进候选。
# 批次不在此列：同型号换批次正是要提示的情形，只是不能推荐。
IDENTITY_FIELDS = ("asset_model", "fault_code")


@dataclass(frozen=True)
class Parts:
    match: float
    confidence: float
    recency: float
    evidence: float
    semantic: float
    penalty: float

    @property
    def total(self) -> float:
        return (
            WEIGHTS["match"] * self.match
            + WEIGHTS["confidence"] * self.confidence
            + WEIGHTS["recency"] * self.recency
            + WEIGHTS["evidence"] * self.evidence
            + WEIGHTS["semantic"] * self.semantic
            - self.penalty
        )


def match_ratio(trigger: dict[str, Any], context: dict[str, Any]) -> float:
    """适用条件满足了多大比例。

    全部满足才是"可直接参考"的前提；部分满足只说明情形相近，必须让人核对。
    """
    try:
        leaves = conjuncts(trigger)
    except CannotCompare:
        return 1.0 if _safe_evaluate(trigger, context) else 0.0
    if not leaves:
        return 0.0
    return sum(1 for leaf in leaves if _safe_evaluate(leaf, context)) / len(leaves)


def identity_ok(trigger: dict[str, Any], context: dict[str, Any]) -> bool:
    """型号与故障码必须同时成立，否则这条经验讲的是另一类问题。

    只按匹配比例筛会把"语义像但不是同一故障"的经验拉进来——
    E3055 的记录在 E1042 的检索里命中 2/3，看起来挺高，实际毫无用处。
    """
    try:
        leaves = conjuncts(trigger)
    except CannotCompare:
        return _safe_evaluate(trigger, context)
    return all(
        _safe_evaluate(leaf, context) for leaf in leaves if leaf["field"] in IDENTITY_FIELDS
    )


def batch_matched(trigger: dict[str, Any], context: dict[str, Any]) -> bool:
    """条件里有没有对批次下约束、以及约束是否满足。"""
    try:
        leaves = conjuncts(trigger)
    except CannotCompare:
        return _safe_evaluate(trigger, context)
    for leaf in leaves:
        if leaf["field"] == "batch":
            return _safe_evaluate(leaf, context)
    return True


def _safe_evaluate(condition: dict[str, Any], context: dict[str, Any]) -> bool:
    try:
        return evaluate(condition, context)
    except ConditionError:
        return False


def recency_score(
    reference_at: datetime, decay_class: str, as_of: datetime, *, use_decay: bool = True
) -> float:
    """指数衰减：过一个半衰期，可信度打对折。

    use_decay=False 是 A3 消融：关掉衰减，看"只加不减"会差多少。
    """
    if not use_decay:
        return 1.0
    age_days = max(0.0, (as_of - reference_at).total_seconds() / 86400.0)
    return 0.5 ** (age_days / half_life(decay_class))


def evidence_strength(outcome_count: int) -> float:
    return min(1.0, outcome_count / EVIDENCE_SATURATION)


def compute(
    *,
    trigger: dict[str, Any],
    context: dict[str, Any],
    confidence: float,
    decay_class: str,
    reference_at: datetime,
    outcome_count: int,
    semantic: float,
    risk_level: str,
    as_of: datetime,
    use_decay: bool = True,
) -> Parts:
    return Parts(
        match=match_ratio(trigger, context),
        confidence=max(0.0, min(1.0, confidence)),
        recency=recency_score(reference_at, decay_class, as_of, use_decay=use_decay),
        evidence=evidence_strength(outcome_count),
        semantic=max(0.0, min(1.0, semantic)),
        penalty=RISK_PENALTY.get(risk_level, 0.0),
    )
