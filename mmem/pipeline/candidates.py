"""候选检索步骤。

只做一件事：把"可能与新条目冲突"的历史条目找出来，交给 W7 的冲突判定。
这里不判谁对谁错——判定需要规则优先、模型兜底，是下一步的事。
召回为空不视为失败，但要显式标记"无历史对照"，否则下游会把"没查到"当成"没有冲突"。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg


@dataclass(frozen=True)
class Candidate:
    extraction_id: str
    similarity: float


def build_match_key(aligned: dict[str, Any]) -> str | None:
    """同一主语加同一谓词才可能互相取代，键就定在这两项上。

    刻意不把批次放进键里：批次之间的结论翻转正是要被抓出来的冲突
    （同一型号换批次后旧做法失效），键里带上批次就永远比不到一起了。
    缺故障码时无法定性，返回 None —— 下游据此标记为无历史对照，而不是拉全库来比。
    """
    fault = aligned.get("fault_code")
    if not fault:
        return None
    return f"{aligned.get('asset_model') or '*'}|{fault}"


def find_candidates(
    conn: psycopg.Connection,
    *,
    tenant_id: str,
    extraction_id: str,
    match_key: str,
    symptom: str,
    occurred_at: datetime,
    limit: int = 20,
) -> list[Candidate]:
    """只允许更早发生的工单作为对照。

    这条限制不是优化，是正确性：2024 年的工单不可能参考 2025 年的记录，
    否则"当时该信什么"这个问题从根上就答错了，重放也无法复现同一结果。
    """
    rows = conn.execute(
        """
        select x.extraction_id::text,
               similarity(x.payload #>> '{event_elements,symptom}', %s) as sim
        from extraction x
        join event e on e.event_id = x.event_id
        where x.tenant_id = %s
          and x.match_key = %s
          and x.status = 'ok'
          and x.extraction_id <> %s::uuid
          and e.tombstoned_at is null
          and e.occurred_at <= %s
        order by sim desc, e.occurred_at, x.extraction_id
        limit %s
        """,
        (symptom, tenant_id, match_key, extraction_id, occurred_at, limit),
    ).fetchall()
    return [Candidate(extraction_id=row[0], similarity=float(row[1] or 0.0)) for row in rows]


def store_matches(
    conn: psycopg.Connection,
    *,
    tenant_id: str,
    extraction_id: str,
    match_key: str,
    candidates: list[Candidate],
) -> int:
    """重放安全：先清空该条目的旧匹配，再写新的。"""
    conn.execute(
        "delete from candidate_match where extraction_id = %s::uuid", (extraction_id,)
    )
    for candidate in candidates:
        conn.execute(
            """
            insert into candidate_match (
                match_id, tenant_id, extraction_id, matched_extraction_id, match_key, similarity, reason
            ) values (%s, %s, %s::uuid, %s::uuid, %s, %s, %s)
            on conflict (extraction_id, matched_extraction_id) do nothing
            """,
            (
                uuid.uuid4(),
                tenant_id,
                extraction_id,
                candidate.extraction_id,
                match_key,
                candidate.similarity,
                "同型号同故障码，症状相似度排序",
            ),
        )
    return len(candidates)
