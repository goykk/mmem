"""争议裁决。

专家看到两条互斥经验时给出结论：留下哪一条、废弃哪一条。
裁决只改状态，不改内容——历史证据仍然可查，这也是为什么经验行不允许改正文。
"""

from __future__ import annotations

import psycopg

from ..ingest.events import record_audit
from .authz import Principal, guard_scope, require


def resolve_dispute(
    conn: psycopg.Connection,
    principal: Principal,
    *,
    experience_id: str,
    uphold: bool,
    note: str | None = None,
) -> str:
    require(conn, principal, "judge_dispute", target_type="experience", target_id=experience_id)

    row = conn.execute(
        "select tenant_id, site_id, status from experience where experience_id = %s::uuid",
        (experience_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"经验不存在: {experience_id}")

    tenant_id, site_id, status = row
    guard_scope(
        conn,
        principal,
        tenant_id=tenant_id,
        site_id=site_id,
        target_type="experience",
        target_id=experience_id,
    )

    if status not in ("disputed", "active"):
        raise ValueError(f"当前状态 {status} 不可裁决")

    new_status = "active" if uphold else "retracted"
    conn.execute(
        """
        update experience
        set status = %s,
            valid_to = case when %s = 'retracted' then now() else valid_to end
        where experience_id = %s
        """,
        (new_status, new_status, experience_id),
    )
    record_audit(
        conn,
        tenant_id=tenant_id,
        actor=principal.actor,
        action="experience.arbitrate",
        target_type="experience",
        target_id=experience_id,
        rule_hit="manual.arbitration",
        review_required=False,
        detail={"from": status, "to": new_status, "note": note, "site_id": site_id},
    )
    return new_status
