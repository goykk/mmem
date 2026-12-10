"""双时间查询：回答"当时该信什么"与"现在该信什么"。

同一个动作、同一个条件，在不同 as_of 下答案可以完全不同——这不是缺陷，
是这套系统要展示的核心能力。混淆 valid time 与 recorded time 会让这类查询直接失效。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

import psycopg

from ..governance.authz import Principal, require
from ..pipeline.conditions import ConditionError, evaluate


@dataclass(frozen=True)
class Hit:
    experience_id: str
    action_key: str
    action_sequence: list[str]
    status: str
    confidence: float
    valid_from: datetime
    valid_to: datetime | None
    opposed: int


def resolve_at(
    conn: psycopg.Connection,
    *,
    principal: Principal,
    context: dict[str, Any],
    as_of: datetime,
) -> list[Hit]:
    """取 as_of 时刻在效的经验。

    有效区间由 valid_from / valid_to 决定，**不看当前 status**：一条经验已经被
    取代，不代表它在被取代之前的那段时间里不成立。用 status 过滤会把"当时该信什么"
    答错——这正是双时间必须分开存的原因。
    过滤分两层：先由数据库按有效区间筛选，再在 Python 里求值适用条件。

    权限与作用域在这一层强制：调用方必须给出 Principal，站点取自主体的 site_id，
    不再提供"租户级"查询，避免新入口漏掉检查。
    """
    require(conn, principal, "search")
    rows = conn.execute(
        """
        select experience_id::text, trigger, action_key, action_sequence, status,
               confidence, valid_from, valid_to
        from experience
        where tenant_id = %s
          and site_id = %s
          and status <> 'retracted'
          and valid_from <= %s
          and (valid_to is null or valid_to > %s)
        order by confidence desc, valid_from desc
        """,
        (principal.tenant_id, principal.site_id, as_of, as_of),
    ).fetchall()

    hits: list[Hit] = []
    for exp_id, trigger, action_key, sequence, status, confidence, valid_from, valid_to in rows:
        try:
            applies = evaluate(trigger, context)
        except ConditionError:
            continue
        if not applies:
            continue
        hits.append(
            Hit(
                experience_id=exp_id,
                action_key=action_key,
                action_sequence=list(sequence or []),
                status=status,
                confidence=float(confidence),
                valid_from=valid_from,
                valid_to=valid_to,
                opposed=0,
            )
        )

    opposing = _opposing_counts(conn, [h.experience_id for h in hits])
    return [replace(hit, opposed=opposing.get(hit.experience_id, 0)) for hit in hits]


def _opposing_counts(conn: psycopg.Connection, ids: list[str]) -> dict[str, int]:
    if not ids:
        return {}
    rows = conn.execute(
        """
        select experience_id::text, count(*)
        from (
            select left_id as experience_id from conflict_pair
            where relation = 'dispute' and right_id = any(%s::uuid[])
            union all
            select right_id as experience_id from conflict_pair
            where relation = 'dispute' and left_id = any(%s::uuid[])
        ) t
        group by 1
        """,
        (ids, ids),
    ).fetchall()
    return {row[0]: int(row[1]) for row in rows}
