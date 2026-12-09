"""经验写入：把判定结果落成双时间记录。

经验行不可改内容，只允许改三个治理字段：status、valid_to、superseded_by。
这与事件表的"只追加"是同一套思路——历史结论不能被悄悄改写，只能被新结论取代或标争议。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import psycopg

from ..ingest.events import record_audit
from . import confidence, decay
from .conflict import ARBITRATE, DISPUTE, NEW, NOOP, SUPERSEDE, UPDATE, Draft, Existing, judge
from .overlap import trigger_key

_NS = uuid.UUID("4f7c1e25-8a93-4b62-9d18-3e5f7a2c6b91")


@dataclass
class WriteOutcome:
    decision: str
    experience_id: str | None
    superseded: list[str] = field(default_factory=list)
    disputed: list[str] = field(default_factory=list)
    arbitrations: list[str] = field(default_factory=list)


def _load_live(conn: psycopg.Connection, tenant_id: str, site_id: str) -> list[tuple]:
    # 数据量还小，直接取本站点在效经验逐条比对；条目上万后应改为按字段值预筛。
    # 站点必须进过滤条件：不同厂区的同型号设备不该互相取代或判争议。
    return conn.execute(
        """
        select experience_id::text, trigger, action_key, valid_from, status, confidence
        from experience
        where tenant_id = %s and site_id = %s
          and status in ('active', 'disputed') and valid_to is null
        """,
        (tenant_id, site_id),
    ).fetchall()


def write_experience(
    conn: psycopg.Connection,
    *,
    tenant_id: str,
    event_id: str,
    extraction_id: str,
    draft: Draft,
    action_sequence: list[str],
    expected_effect: str | None,
    actor: str = "pipeline",
) -> WriteOutcome:
    key = trigger_key(draft.trigger)

    # 重放守卫：一条事件只应产生一次记忆写入。缺了这个判断，重跑时旧事件会
    # 因为"原记录已被取代"而再次插一条，版本链会凭空长出分支。
    # 判据是"这条事件是否已经作为证据挂在某条经验上"——更新路径不建新版本行，
    # 所以不能只看 experience.source_event_id。
    already = conn.execute(
        """
        select o.experience_id::text
        from experience_outcome o
        join experience e on e.experience_id = o.experience_id
        where e.tenant_id = %s and o.event_id = %s::uuid
        limit 1
        """,
        (tenant_id, event_id),
    ).fetchone()
    if already is not None:
        return WriteOutcome(decision=NOOP, experience_id=already[0])

    site_row = conn.execute(
        "select site_id from event where event_id = %s::uuid", (event_id,)
    ).fetchone()
    if site_row is None:
        raise ValueError(f"事件不存在: {event_id}")
    site_id = site_row[0]

    live = _load_live(conn, tenant_id, site_id)

    updates: list[str] = []
    supersedes: list[str] = []
    disputes: list[str] = []
    arbitrations: list[str] = []
    rules: list[str] = []

    for experience_id, existing_trigger, existing_action, existing_from, _status, existing_conf in live:
        verdict = judge(
            draft,
            Existing(
                trigger=existing_trigger,
                action_key=existing_action,
                valid_from=existing_from,
                confidence=float(existing_conf),
            ),
        )
        rules.append(verdict.rule_hit)
        if verdict.decision == ARBITRATE:
            arbitrations.append(experience_id)
        elif verdict.decision == SUPERSEDE:
            supersedes.append(experience_id)
        elif verdict.decision == DISPUTE:
            disputes.append(experience_id)
        elif verdict.decision == UPDATE:
            updates.append(experience_id)

    for experience_id in arbitrations:
        _enqueue_arbitration(conn, tenant_id, experience_id, event_id, key)

    # 命中"更新"说明这条事件其实是某条已生效经验的又一次处置：证据挂到它身上，
    # 不再新建版本，否则同一条件会并存两条 active 记录，检索时会重复推荐。
    target = updates[0] if updates else None
    experience_id = str(uuid.uuid5(_NS, f"experience:{event_id}"))
    if target is None:
        conn.execute(
            """
            insert into experience (
                experience_id, tenant_id, site_id, source_event_id, source_extraction_id,
                trigger, trigger_key, action_key, action_sequence, expected_effect,
                valid_from, status
            ) values (%s, %s, %s, %s::uuid, %s::uuid, %s, %s, %s, %s, %s, %s, %s)
            on conflict (tenant_id, source_event_id) do nothing
            """,
            (
                experience_id,
                tenant_id,
                site_id,
                event_id,
                extraction_id,
                json.dumps(draft.trigger, ensure_ascii=False),
                key,
                draft.action_key,
                json.dumps(action_sequence, ensure_ascii=False),
                expected_effect,
                draft.valid_from,
                "disputed" if disputes else "active",
            ),
        )
    else:
        experience_id = target
    _append_evidence(conn, experience_id, event_id, draft, draft.valid_from)

    for victim in supersedes:
        # 只对真正还在效的记录写失效时间；已争议的记录同样可以被取代
        applied = conn.execute(
            """
            update experience
            set status = 'superseded', valid_to = %s, superseded_by = %s
            where experience_id = %s and status in ('active', 'disputed')
            """,
            (draft.valid_from, experience_id, victim),
        ).rowcount
        if not applied:
            continue
        _link(conn, tenant_id, victim, experience_id, SUPERSEDE, "identical.diff_action.resolved")
        record_audit(
            conn,
            tenant_id=tenant_id,
            actor=actor,
            action="experience.supersede",
            target_type="experience",
            target_id=victim,
            rule_hit="identical.diff_action.resolved.supersede",
            detail={"superseded_by": experience_id, "valid_to": draft.valid_from.isoformat()},
        )

    for victim in disputes:
        if victim == experience_id:
            continue
        applied = conn.execute(
            "update experience set status = 'disputed' where experience_id = %s and status = 'active'",
            (victim,),
        ).rowcount
        _link(conn, tenant_id, victim, experience_id, DISPUTE, "diff_action.opposite_conclusion")
        if not applied:
            continue
        record_audit(
            conn,
            tenant_id=tenant_id,
            actor=actor,
            action="experience.dispute",
            target_type="experience",
            target_id=victim,
            rule_hit="conflict.dispute",
            review_required=True,
            detail={"disputed_with": experience_id},
        )

    if supersedes:
        decision = SUPERSEDE
    elif disputes:
        decision = DISPUTE
    elif target is not None:
        decision = UPDATE
    else:
        decision = NEW
    record_audit(
        conn,
        tenant_id=tenant_id,
        actor=actor,
        action=f"experience.{decision}",
        target_type="experience",
        target_id=experience_id,
        rule_hit=rules[0] if rules else "no_history.new",
        detail={"trigger_key": key, "action_key": draft.action_key, "decision": decision},
    )
    return WriteOutcome(
        decision=decision,
        experience_id=experience_id,
        superseded=supersedes,
        disputed=disputes,
        arbitrations=arbitrations,
    )


def _append_evidence(
    conn: psycopg.Connection, experience_id: str, event_id: str, draft: Draft, occurred_at: datetime
) -> None:
    conn.execute(
        """
        insert into experience_outcome (experience_id, event_id, result, occurred_at)
        values (%s, %s::uuid, %s, %s)
        on conflict (experience_id, event_id) do nothing
        """,
        (experience_id, event_id, draft.outcome, occurred_at),
    )
    refresh_confidence(conn, experience_id)


def refresh_confidence(conn: psycopg.Connection, experience_id: str) -> None:
    """置信度由证据集推导，每次追加或删除证据后重算，不让人手改。

    证据按时间加权：同一条经验的旧成功会被新失败挤下去，这是"证伪"能真正生效的地方。
    证据被删空时回到先验 0.5——没有证据就不该留下旧的正面或负面判断。
    """
    row = conn.execute(
        "select decay_class from experience where experience_id = %s", (experience_id,)
    ).fetchone()
    if row is None:
        return
    decay_class = row[0]

    outcomes = conn.execute(
        "select result, occurred_at from experience_outcome where experience_id = %s",
        (experience_id,),
    ).fetchall()
    if not outcomes:
        conn.execute(
            "update experience set confidence = %s where experience_id = %s",
            (confidence.PRIOR_BASELINE, experience_id),
        )
        return

    # 基准时间取最新一条证据，而不是当前时钟：否则同一条历史工单在不同日子重放
    # 会算出不同的置信度，"可重放"这条承诺就落空了。
    reference_at = max(occurred_at for _result, occurred_at in outcomes)
    items = [
        (
            result == "resolved",
            decay.weight((reference_at - occurred_at).total_seconds() / 86400.0, decay_class),
        )
        for result, occurred_at in outcomes
    ]
    conn.execute(
        "update experience set confidence = %s where experience_id = %s",
        (round(confidence.from_weighted_outcomes(items), 3), experience_id),
    )


def _link(
    conn: psycopg.Connection, tenant_id: str, left: str, right: str, relation: str, rule_hit: str
) -> None:
    conn.execute(
        """
        insert into conflict_pair (tenant_id, left_id, right_id, relation, rule_hit)
        values (%s, %s, %s, %s, %s)
        on conflict (left_id, right_id) do nothing
        """,
        (tenant_id, left, right, relation, rule_hit),
    )


def _enqueue_arbitration(
    conn: psycopg.Connection, tenant_id: str, experience_id: str, event_id: str, key: str
) -> None:
    exists = conn.execute(
        """
        select 1 from review_queue
        where tenant_id = %s and kind = 'conflict_arbitration' and ref_id = %s and status = 'open'
        """,
        (tenant_id, experience_id),
    ).fetchone()
    if exists:
        return
    conn.execute(
        """
        insert into review_queue (tenant_id, kind, ref_type, ref_id, reason, payload)
        values (%s, 'conflict_arbitration', 'experience', %s, %s, %s)
        """,
        (
            tenant_id,
            experience_id,
            "条件无法静态求交，冲突判定待人工或模型仲裁",
            json.dumps({"incoming_event": event_id, "trigger_key": key}, ensure_ascii=False),
        ),
    )
