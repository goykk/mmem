"""时间衰减参数与校准。

计划书表 10 给的是初始值，要求第 10 周用实测数据校准。这里把参数集中到一处，
校准只输出观测结果与建议值，改不改由人决定——自动调参会让评估失去参照。
"""

from __future__ import annotations

from dataclasses import dataclass

import psycopg

# 初始值，第 10 周校准；校准结果需人工确认后才会写回这里
HALF_LIFE_DAYS: dict[str, float] = {
    "device_param": 540.0,
    "fault_mode": 365.0,
    "field_tip": 120.0,
}

DEFAULT_CLASS = "fault_mode"


def half_life(decay_class: str) -> float:
    return HALF_LIFE_DAYS.get(decay_class, HALF_LIFE_DAYS[DEFAULT_CLASS])


def weight(age_days: float, decay_class: str = DEFAULT_CLASS) -> float:
    """证据的时间权重：过一个半衰期衰减一半。"""
    if age_days <= 0:
        return 1.0
    return 0.5 ** (age_days / half_life(decay_class))


@dataclass(frozen=True)
class Calibration:
    decay_class: str
    samples: int
    median_lifetime_days: float | None
    current_half_life: float
    suggested_half_life: float | None


def calibrate(
    conn: psycopg.Connection, tenant_id: str, *, min_samples: int = 10
) -> list[Calibration]:
    """用"经验存活时长"反推半衰期。

    存活时长 = valid_from 到 valid_to（被取代或失效的时刻）。它说明这条经验
    在被判定不再适用之前撑了多久，所以中位存活时长是可观测的过时速度。

    样本太少时不给建议值：三个样本算出来的中位数什么都说明不了，
    给个数字反而会被人当真。
    """
    rows = conn.execute(
        """
        select decay_class,
               count(*)::int,
               percentile_cont(0.5) within group (
                   order by extract(epoch from (valid_to - valid_from)) / 86400.0
               )
        from experience
        where tenant_id = %s and valid_to is not null
        group by decay_class
        """,
        (tenant_id,),
    ).fetchall()

    observed = {row[0]: (row[1], row[2]) for row in rows}
    result: list[Calibration] = []
    for decay_class, current in HALF_LIFE_DAYS.items():
        samples, median = observed.get(decay_class, (0, None))
        suggested = None
        if samples >= min_samples and median is not None:
            # 存活到失效说明"可信度已经不够了"，按降到约 0.5 反推：半衰期 ≈ 存活中位数
            suggested = round(float(median), 1)
        result.append(
            Calibration(
                decay_class=decay_class,
                samples=samples,
                median_lifetime_days=None if median is None else round(float(median), 1),
                current_half_life=current,
                suggested_half_life=suggested,
            )
        )
    return result
