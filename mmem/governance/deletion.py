"""删除链路。

计划书 5.6：原文 → 抽取条目 → 向量 → 图边 → 缓存，逐级确认，端到端可验证。
这里的"级"对应：事件 → 抽取 → 候选匹配 → 经验 → 结果证据 → 冲突对 → 切片 → 队列。
每一级的实际行数都写回墓碑，事后能核对到底删干净没有。

原始事件不物理删除：保留最小字段供审计，内容做不可逆脱敏。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import psycopg

from ..ingest.events import record_audit
from ..memory.write import refresh_confidence
from .authz import Principal, guard_scope, require

REDACTED_TEXT = "[内容已按删除请求脱敏]"


@dataclass(frozen=True)
class PurgeReport:
    event_id: str
    levels: dict[str, int]

    @property
    def total(self) -> int:
        return sum(self.levels.values())

    @property
    def clean(self) -> bool:
        return all(v >= 0 for v in self.levels.values())


def purge_event(
    conn: psycopg.Connection,
    principal: Principal,
    *,
    event_id: str,
    reason: str | None = None,
) -> PurgeReport:
    require(conn, principal, "delete", target_type="event", target_id=event_id)

    row = conn.execute(
        "select tenant_id, site_id, redacted_at from event where event_id = %s::uuid",
        (event_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"事件不存在: {event_id}")

    tenant_id, site_id, already_redacted = row
    guard_scope(
        conn,
        principal,
        tenant_id=tenant_id,
        site_id=site_id,
        target_type="event",
        target_id=event_id,
    )

    levels: dict[str, int] = {}

    experience_ids = [
        r[0]
        for r in conn.execute(
            "select experience_id::text from experience where source_event_id = %s::uuid",
            (event_id,),
        ).fetchall()
    ]
    extraction_ids = [
        r[0]
        for r in conn.execute(
            "select extraction_id::text from extraction where event_id = %s::uuid", (event_id,)
        ).fetchall()
    ]
    # 这张工单作为证据挂在哪条经验上：更新路径不新建经验，证据挂在别的经验下，
    # 这些行不会随下面删除来源经验而级联消失。
    attached_ids = [
        r[0]
        for r in conn.execute(
            "select distinct experience_id::text from experience_outcome where event_id = %s::uuid",
            (event_id,),
        ).fetchall()
    ]

    if experience_ids:
        levels["conflict_pair"] = conn.execute(
            "delete from conflict_pair where left_id = any(%s::uuid[]) or right_id = any(%s::uuid[])",
            (experience_ids, experience_ids),
        ).rowcount
        levels["experience_outcome"] = conn.execute(
            "select count(*) from experience_outcome where experience_id = any(%s::uuid[])",
            (experience_ids,),
        ).fetchone()[0]
    else:
        levels["conflict_pair"] = 0
        levels["experience_outcome"] = 0

    # experience_outcome 随经验级联删除，删前先数清楚
    levels["experience"] = conn.execute(
        "delete from experience where source_event_id = %s::uuid", (event_id,)
    ).rowcount

    # 存活经验上仍挂着本事件的证据，必须显式删除并重算置信度；
    # 只靠经验级联会让已脱敏的工单继续参与推荐。
    levels["experience_outcome"] += conn.execute(
        "delete from experience_outcome where event_id = %s::uuid", (event_id,)
    ).rowcount
    for attached_id in attached_ids:
        refresh_confidence(conn, attached_id)

    levels["candidate_match"] = (
        conn.execute(
            "select count(*) from candidate_match where extraction_id = any(%s::uuid[])",
            (extraction_ids,),
        ).fetchone()[0]
        if extraction_ids
        else 0
    )
    # candidate_match 随抽取级联删除
    levels["extraction"] = conn.execute(
        "delete from extraction where event_id = %s::uuid", (event_id,)
    ).rowcount

    levels["doc_chunk"] = conn.execute(
        "delete from doc_chunk where event_id = %s::uuid", (event_id,)
    ).rowcount

    refs = experience_ids + extraction_ids + [event_id]
    levels["review_queue"] = conn.execute(
        "delete from review_queue where tenant_id = %s and ref_id = any(%s)", (tenant_id, refs)
    ).rowcount

    if not already_redacted:
        conn.execute(
            """
            update event
            set raw_text = %s, structured = '{}'::jsonb, outcome = '{}'::jsonb,
                redacted_at = now(), tombstoned_at = coalesce(tombstoned_at, now())
            where event_id = %s::uuid
            """,
            (REDACTED_TEXT, event_id),
        )
        levels["event_redacted"] = 1
    else:
        conn.execute(
            "update event set tombstoned_at = coalesce(tombstoned_at, now()) where event_id = %s::uuid",
            (event_id,),
        )
        levels["event_redacted"] = 0

    conn.execute(
        """
        insert into tombstone (tenant_id, target_type, target_id, requested_by, reason, cascade)
        values (%s, 'event', %s, %s, %s, %s)
        """,
        (
            tenant_id,
            event_id,
            principal.actor,
            reason,
            json.dumps(levels, ensure_ascii=False),
        ),
    )

    record_audit(
        conn,
        tenant_id=tenant_id,
        actor=principal.actor,
        action="event.purge",
        target_type="event",
        target_id=event_id,
        rule_hit="delete_chain.v1",
        review_required=True,
        detail={"cascade": levels, "reason": reason, "site_id": site_id},
    )
    return PurgeReport(event_id=event_id, levels=levels)


def purge_report_as_dict(report: PurgeReport) -> dict[str, Any]:
    return {"event_id": report.event_id, "levels": report.levels, "total": report.total}
