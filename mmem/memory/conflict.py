"""冲突判定：新增 / 更新 / 取代 / 争议。

规则口径（与计划书一致，且优先于模型）：
- 条件完全相同 + 相同动作      → 更新（同一经验的又一次证据）
- 条件完全相同 + 不同动作 + 新 → 取代
- 条件部分交叠 + 不同动作      → 争议
- 无交叠                     → 新增

在此基础上补了一条：**未闭环的新条目不能取代已生效的经验**。
理由是数据里真实发生的场景——工程师照旧经验操作失败，如果失败记录也能"取代"，
系统就会在之后一段时间里稳定推荐这个刚失败的做法，正是本项目要防的二次损坏。
这种情况判为争议，双方都保留，检索时显式提示。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .overlap import DISJOINT, IDENTICAL, OVERLAPS, UNDECIDABLE, relation

NEW = "new"
UPDATE = "update"
SUPERSEDE = "supersede"
DISPUTE = "dispute"
ARBITRATE = "arbitrate"
NOOP = "noop"

# 置信度等于先验 0.5 表示"没有任何正面证据"。低于它说明失败多于成功。
# 只有在这种旧做法已被证伪的情况下，新做法的成功才构成"取代"。
WEAK_CONFIDENCE = 0.5


@dataclass(frozen=True)
class Draft:
    """待写入的经验：来自一条工单的抽取结果。"""

    trigger: dict
    action_key: str
    outcome: str  # resolved | unresolved | rework
    valid_from: datetime

    @property
    def resolved(self) -> bool:
        return self.outcome == "resolved"


@dataclass(frozen=True)
class Existing:
    trigger: dict
    action_key: str
    valid_from: datetime
    confidence: float = 0.5


@dataclass(frozen=True)
class Verdict:
    decision: str
    rule_hit: str
    reason: str



def judge(draft: Draft, existing: Existing) -> Verdict:
    rel = relation(draft.trigger, existing.trigger)

    if rel == UNDECIDABLE:
        return Verdict(ARBITRATE, "undecidable.arbitrate", "条件无法静态求交，需人工或模型仲裁")

    same_action = draft.action_key == existing.action_key
    newer = draft.valid_from > existing.valid_from

    if rel == IDENTICAL:
        if same_action:
            return Verdict(UPDATE, "identical.same_action.update", "条件与动作都相同，视为同一条经验的新证据")
        if not newer:
            return Verdict(NEW, "identical.diff_action.earlier.new", "条件相同但更早，属历史回溯，不覆盖现有结论")
        if not draft.resolved:
            return Verdict(
                DISPUTE,
                "identical.diff_action.unresolved.dispute",
                "条件相同、动作不同，但新条目未闭环，不足以推翻已生效经验",
            )
        if existing.confidence <= WEAK_CONFIDENCE:
            return Verdict(
                SUPERSEDE,
                "identical.diff_action.resolved.supersede",
                "旧做法没有正面证据，新做法已闭环，取代成立",
            )
        return Verdict(
            NEW,
            "identical.diff_action.both_work.new",
            "两种做法在同条件下都被证明有效，作为并行方案，不互相推翻",
        )

    if rel == OVERLAPS:
        if same_action:
            return Verdict(NEW, "overlap.same_action.new", "条件部分交叠但动作一致，视为互补条目")
        return Verdict(DISPUTE, "overlap.diff_action.dispute", "条件部分交叠且结论相反，判并行争议")

    # DISJOINT
    return Verdict(NEW, "disjoint.new", "适用条件无交集，可并行存在")
