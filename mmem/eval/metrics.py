"""指标定义。

只实现能算得准的指标。证伪延迟与误杀率依赖经验层（W9–W10），
这里先定义好口径，等机制落地再接入，避免提前造一个假数字。
"""

from __future__ import annotations

import math
from dataclasses import dataclass


def accuracy(hits: list[bool]) -> float:
    if not hits:
        return float("nan")
    return sum(1 for h in hits if h) / len(hits)


def pass_at_1(runs: list[list[bool]]) -> float:
    """每组独立运行取第一次的结果。"""
    return accuracy([run[0] for run in runs if run])


def pass_pow_k(runs: list[list[bool]], k: int = 5) -> float:
    """同一任务 k 次独立运行全部成功的比例，衡量稳定性。"""
    usable = [run[:k] for run in runs if len(run) >= k]
    if not usable:
        return float("nan")
    return accuracy([all(run) for run in usable])


def p95(values: list[float]) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    idx = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return ordered[idx]


def mean(values: list[float]) -> float:
    if not values:
        return float("nan")
    return sum(values) / len(values)


def bootstrap_ci(hits: list[bool], samples: int = 2000, alpha: float = 0.05) -> tuple[float, float]:
    """小样本下必须报置信区间，否则一个 60% 可以被解读成任何东西。"""
    if len(hits) < 2:
        return (float("nan"), float("nan"))
    import random

    rng = random.Random(20261208)
    n = len(hits)
    estimates = []
    for _ in range(samples):
        draw = [hits[rng.randrange(n)] for _ in range(n)]
        estimates.append(sum(draw) / n)
    estimates.sort()
    lo = estimates[int((alpha / 2) * samples)]
    hi = estimates[int((1 - alpha / 2) * samples) - 1]
    return (lo, hi)


@dataclass(frozen=True)
class Threshold:
    """计划书表 3 的门槛值。第 4 周预实验后冻结，冻结后不再调整。"""

    name: str
    target: str
    source: str


FROZEN_THRESHOLDS = (
    Threshold("G1 经验可用性", "Top-3 可用率 ≥ 70%", "表 3 / 表 14"),
    Threshold("G2 任务效果", "一次解决率相对 B1 ≥ +8pp", "表 3 / 表 14"),
    Threshold("G3 证伪时效", "≤ 3 次反向反馈降权", "表 3 / 表 14"),
    Threshold("G4 误杀控制", "误杀率 ≤ 10%", "表 3 / 表 14"),
    Threshold("G5 成本", "上下文 ≤ B1 的 1.3 倍；p95 检索 ≤ 800ms", "表 3 / 表 14"),
    Threshold("G6 可追溯", "可回溯 100%；删除端到端生效 100%", "表 3 / 表 14"),
)
