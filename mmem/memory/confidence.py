"""置信度。

计划书的公式：带先验的加权成功比例。先验取 α=β=2，等价于初始 0.5，
且单次成功最多把置信度推到 0.6 附近——这是刻意的保守：
宁可让工程师多做一次核对，也不要让一次偶然成功伪装成规律。

权重同时反映时间远近与来源可靠性（5.4）。W10 起写入库的置信度按证据时间加权；
等权版本保留下来，供 A3 消融（关掉衰减）作对照。
"""

from __future__ import annotations

PRIOR_ALPHA = 2.0
PRIOR_BETA = 2.0

# 先验基线：没有任何证据时的置信度，也代表"正反证据打平"。
# 跌破这条线说明失败证据已经压过成功证据——这才叫降权。
# 分档线（0.65）是另一回事：掉到"需核对"只是要求人多看一眼，不等于这条经验失效。
PRIOR_BASELINE = PRIOR_ALPHA / (PRIOR_ALPHA + PRIOR_BETA)


def from_outcomes(success: int, failure: int) -> float:
    """等权版本：不区分证据新旧。"""
    return (PRIOR_ALPHA + success) / (PRIOR_ALPHA + PRIOR_BETA + success + failure)


def from_weighted_outcomes(items: list[tuple[bool, float]]) -> float:
    """时间加权版本。items 为 (是否闭环, 证据权重)。

    一条五年前的"成功"和一次上周的"成功"不该等值；权重由半衰期算出，
    证据越旧越轻，于是旧证据自然会被新证据挤下去，而不必靠人去翻旧账。
    """
    weighted_success = sum(weight for resolved, weight in items if resolved)
    total_weight = sum(weight for _resolved, weight in items)
    return (PRIOR_ALPHA + weighted_success) / (PRIOR_ALPHA + PRIOR_BETA + total_weight)
