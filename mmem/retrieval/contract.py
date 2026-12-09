"""输出契约。

四条缺一不可（计划书 5.5）：
1. 三条候选，按档位分组，低档默认折叠——对抗"召回太多反而没人看"；
2. 每条附证据链，能一路点回原始记录；
3. 冲突必须显式，不允许系统静默选边；
4. 置信度说人话，不用小数。
"""

from __future__ import annotations

from datetime import datetime

TIER_DIRECT = "可直接参考"
TIER_CHECK = "需核对"
TIER_REFERENCE = "仅供参考"
TIER_ORDER = (TIER_DIRECT, TIER_CHECK, TIER_REFERENCE)

# 初始阈值，第 10 周随权重一起校准。
# 置信度门槛定在 0.65 是刻意的：单次成功按先验公式恰好 0.6，进不了"可直接参考"，
# 至少要有两次成功（0.667）才能上档——对应"偶发成功不应被当成规律"。
CONFIDENCE_FLOOR = 0.65
RECENCY_FLOOR = 0.5


def assign_tier(
    *,
    match_ratio: float,
    same_batch: bool,
    confidence: float,
    recency: float,
    status: str,
    opposed: int,
) -> str:
    """决定这条候选该放在哪一档。

    档位只回答"这条经验的信息够不够可靠"，不回答"能不能直接动手"。
    高危动作是后者，靠降权与强制确认处理，不改变档位语义。
    """
    if not same_batch:
        return TIER_REFERENCE
    if match_ratio < 0.999:
        return TIER_CHECK
    if status == "disputed" or opposed > 0:
        return TIER_CHECK
    if confidence < CONFIDENCE_FLOOR or recency < RECENCY_FLOOR:
        return TIER_CHECK
    return TIER_DIRECT


def humanize(*, success: int, failure: int, last_at: datetime | None, as_of: datetime) -> str:
    """把 0.5 这种小数换成工程师能直接判断的一句话。"""
    if success == 0 and failure == 0:
        return "尚无处置结果回填"

    parts: list[str] = []
    if success:
        parts.append(f"{success} 次成功")
    if failure:
        parts.append(f"{failure} 次未解决")

    if last_at is None:
        parts.append("无回填时间")
    else:
        parts.append(f"最近一次 {last_at:%Y-%m-%d}")
        if (as_of - last_at).days > 180:
            parts.append("近半年无新记录")
    return "、".join(parts)


def requires_confirmation(*, risk_high: bool, tier: str) -> bool:
    """高危动作一律要人确认，不管分数多高。"""
    return risk_high or tier != TIER_DIRECT
