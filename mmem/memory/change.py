"""变更触发失效（退化方案）。

计划书的风险表里，"变更映射缺数据"概率高。退化做法：不依赖工程变更单据，
而是从工单本身找**行为断点**——同一个动作在某个时点之前连续成功、之后连续失败，
这个时点就近似一次工程变更。

它的价值在于把失效从"时间的函数"变成"时间的函数 × 事件的函数"：
时间衰减要等证据慢慢变旧，断点检测在第一次连续失败时就动手。
代价是会误报（比如只是操作员换人），所以命中的经验全部进待复核清单，不直接删除。
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg

from ..ingest.events import record_audit

MIN_SUCCESSES = 2
MIN_FAILURES = 2


@dataclass(frozen=True)
class ChangeSignal:
    tenant_id: str
    site_id: str
    asset_model: str
    fault_code: str
    action_key: str
    action_name: str
    change_at: datetime
    successes_before: int
    failures_after: int


def trigger_fields(trigger: dict[str, Any]) -> dict[str, str]:
    """把 trigger 里的等值谓词摊平成字典，用于按型号／故障码归组。"""
    fields: dict[str, str] = {}
    predicates = trigger.get("all") or []
    for predicate in predicates:
        if predicate.get("op") == "eq":
            fields[predicate["field"]] = str(predicate.get("value"))
    return fields


def _matches(trigger: dict[str, Any], model: str, fault: str) -> bool:
    fields = trigger_fields(trigger)
    return fields.get("asset_model") == model and fields.get("fault_code") == fault


def detect(
    conn: psycopg.Connection,
    tenant_id: str,
    *,
    min_successes: int = MIN_SUCCESSES,
    min_failures: int = MIN_FAILURES,
) -> list[ChangeSignal]:
    rows = conn.execute(
        """
        select e.site_id, e.trigger, e.action_key, o.result, o.occurred_at
        from experience e
        join experience_outcome o on o.experience_id = e.experience_id
        where e.tenant_id = %s
        order by e.site_id, e.action_key, o.occurred_at
        """,
        (tenant_id,),
    ).fetchall()

    grouped: dict[tuple[str, str, str, str], list[tuple[str, datetime]]] = defaultdict(list)
    for site_id, trigger, action_key, result, occurred_at in rows:
        fields = trigger_fields(trigger)
        key = (site_id, fields.get("asset_model", ""), fields.get("fault_code", ""), action_key)
        grouped[key].append((result, occurred_at))

    names = dict(
        conn.execute(
            "select entity_id, canonical_name from entity where tenant_id = %s and entity_type = 'action'",
            (tenant_id,),
        ).fetchall()
    )

    signals: list[ChangeSignal] = []
    for (site_id, model, fault, action), sequence in grouped.items():
        signal = _scan(sequence, min_successes, min_failures)
        if signal is None:
            continue
        change_at, before, after = signal
        signals.append(
            ChangeSignal(
                tenant_id=tenant_id,
                site_id=site_id,
                asset_model=model,
                fault_code=fault,
                action_key=action,
                action_name=names.get(action, action),
                change_at=change_at,
                successes_before=before,
                failures_after=after,
            )
        )
    return signals


def _scan(
    sequence: list[tuple[str, datetime]], min_successes: int, min_failures: int
) -> tuple[datetime, int, int] | None:
    """找第一个"连续成功 → 连续失败"的断点。只取第一个，避免一节链被切碎。"""
    streak = 0
    index = 0
    while index < len(sequence):
        result, occurred_at = sequence[index]
        if result == "resolved":
            streak += 1
            index += 1
            continue

        if streak >= min_successes:
            end = index
            while end < len(sequence) and sequence[end][0] != "resolved":
                end += 1
            if end - index >= min_failures:
                return occurred_at, streak, end - index
            streak = 0
            index = end
            continue

        streak = 0
        index += 1
    return None


def apply_signals(
    conn: psycopg.Connection,
    signals: list[ChangeSignal],
    *,
    actor: str = "governance",
) -> int:
    """把断点之前的同域经验批量置失效，并生成待复核清单。"""
    affected_total = 0
    for signal in signals:
        candidates = conn.execute(
            """
            select experience_id::text, trigger, valid_from
            from experience
            where tenant_id = %s and site_id = %s and action_key = %s
              and status = 'active'
              and valid_from < %s
            """,
            (signal.tenant_id, signal.site_id, signal.action_key, signal.change_at),
        ).fetchall()

        hit = [row[0] for row in candidates if _matches(row[1], signal.asset_model, signal.fault_code)]
        for experience_id in hit:
            conn.execute(
                """
                update experience
                set status = 'invalidated', valid_to = %s
                where experience_id = %s and status = 'active'
                """,
                (signal.change_at, experience_id),
            )

        inserted = conn.execute(
            """
            insert into change_signal (
                tenant_id, site_id, asset_model, fault_code, action_key,
                change_at, successes_before, failures_after, status, affected
            ) values (%s, %s, %s, %s, %s, %s, %s, %s, 'applied', %s)
            on conflict (tenant_id, site_id, asset_model, fault_code, action_key, change_at)
            do nothing
            returning signal_id
            """,
            (
                signal.tenant_id,
                signal.site_id,
                signal.asset_model,
                signal.fault_code,
                signal.action_key,
                signal.change_at,
                signal.successes_before,
                signal.failures_after,
                len(hit),
            ),
        ).fetchone()

        if inserted and hit:
            conn.execute(
                """
                insert into review_queue (tenant_id, kind, ref_type, ref_id, reason, payload)
                values (%s, 'change_review', 'change_signal', %s, %s, %s)
                """,
                (
                    signal.tenant_id,
                    str(inserted[0]),
                    "疑似工程变更导致经验失效，请复核是否恢复或改写条件",
                    json.dumps(
                        {
                            "change_at": signal.change_at.isoformat(),
                            "action": signal.action_name,
                            "affected": hit,
                            "successes_before": signal.successes_before,
                            "failures_after": signal.failures_after,
                        },
                        ensure_ascii=False,
                    ),
                ),
            )

        record_audit(
            conn,
            tenant_id=signal.tenant_id,
            actor=actor,
            action="experience.change_invalidate",
            target_type="change_signal",
            target_id=str(signal.change_at.isoformat()),
            rule_hit="change_triggered.invalidate",
            review_required=True,
            detail={
                "asset_model": signal.asset_model,
                "fault_code": signal.fault_code,
                "action_key": signal.action_key,
                "affected": len(hit),
            },
        )
        affected_total += len(hit)
    return affected_total
