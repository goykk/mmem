"""检索服务：条件过滤 → 候选评分 → 分档输出。

顺序不能反。先按条件筛，再排序，最后把不确定性一起交付；
反过来（先按相似度捞一堆再筛）就会把不适用但"看起来像"的经验推到前面，
正是 B1 基线在跨批次任务上翻车的原因。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

import psycopg

from ..eval.embed import Embedder, default_embedder, to_pg_vector
from ..governance.authz import Principal, require
from ..memory import confidence, decay
from ..pipeline.align import normalize
from . import scoring
from .contract import (
    TIER_DIRECT,
    TIER_ORDER,
    assign_tier,
    humanize,
    requires_confirmation,
)

MAX_CHAIN = 5
RESULT_LABEL = {"resolved": "已解决", "unresolved": "未解决", "rework": "返修"}


@dataclass(frozen=True)
class Evidence:
    event_id: str
    occurred_at: datetime
    asset_id: str
    asset_model: str
    result: str
    text: str

    @property
    def result_label(self) -> str:
        return RESULT_LABEL.get(self.result, self.result)


@dataclass(frozen=True)
class Candidate:
    experience_id: str
    action_sequence: list[str]
    tier: str
    score: float
    match_ratio: float
    confidence: float
    recency: float
    evidence_strength: float
    semantic: float
    penalty: float
    status: str
    opposed: int
    same_batch: bool
    risk_high: bool
    needs_confirmation: bool
    human_confidence: str
    evidence_chain: tuple[Evidence, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class SearchResult:
    context: dict[str, Any]
    as_of: datetime
    groups: dict[str, list[Candidate]]
    folded: int
    notes: tuple[str, ...]

    @property
    def total_shown(self) -> int:
        return sum(len(items) for items in self.groups.values())


def _risk_map(conn: psycopg.Connection, tenant_id: str) -> dict[str, str]:
    """动作规范名与别名都建键：工单里写的是哪种，风险等级都得认得出来。"""
    rows = conn.execute(
        """
        select canonical_name, aliases, risk_level
        from entity
        where tenant_id = %s and entity_type = 'action'
        """,
        (tenant_id,),
    ).fetchall()
    risks: dict[str, str] = {}
    for canonical, aliases, level in rows:
        risks[canonical] = level
        for alias in aliases or []:
            risks[alias] = level
    return risks


def _evidence_chains(
    conn: psycopg.Connection, experience_ids: list[str], as_of: datetime
) -> dict[str, tuple[Evidence, ...]]:
    if not experience_ids:
        return {}
    rows = conn.execute(
        """
        select o.experience_id::text, o.event_id::text, o.occurred_at, o.result,
               e.asset_id, coalesce(e.structured->>'asset_model', ''), e.raw_text
        from experience_outcome o
        join event e on e.event_id = o.event_id
        where o.experience_id = any(%s::uuid[])
          and o.occurred_at <= %s
        order by o.occurred_at desc
        """,
        (experience_ids, as_of),
    ).fetchall()

    chains: dict[str, list[Evidence]] = {}
    for exp_id, event_id, occurred_at, result, asset_id, model, text in rows:
        bucket = chains.setdefault(exp_id, [])
        if len(bucket) < MAX_CHAIN:
            bucket.append(
                Evidence(
                    event_id=event_id,
                    occurred_at=occurred_at,
                    asset_id=asset_id,
                    asset_model=model,
                    result=result,
                    text=text,
                )
            )
    return {key: tuple(value) for key, value in chains.items()}


def search(
    conn: psycopg.Connection,
    *,
    principal: Principal,
    context: dict[str, Any],
    query_text: str = "",
    as_of: datetime | None = None,
    top_n: int = 3,
    embedder: Embedder | None = None,
    use_decay: bool = True,
    use_condition_filter: bool = True,
) -> SearchResult:
    """检索入口强制带作用域：租户与站点都由主体决定，调用方无权指定。"""
    require(conn, principal, "search")
    tenant_id, site_id = principal.tenant_id, principal.site_id
    as_of = as_of or datetime.now(timezone.utc)
    embedder = embedder or default_embedder()

    probe = " ".join(
        part
        for part in (
            str(context.get("asset_model", "")),
            str(context.get("batch", "")),
            str(context.get("fault_code", "")),
            query_text,
        )
        if part
    )
    vector = to_pg_vector(embedder.embed([probe])[0])

    rows = conn.execute(
        """
        select e.experience_id::text, e.trigger, e.action_sequence, e.status, e.confidence,
               e.valid_from, e.decay_class,
               coalesce(o.total, 0)::int, coalesce(o.success, 0)::int,
               coalesce(o.failure, 0)::int, o.last_at,
               coalesce(s.sim, 0)::float
        from experience e
        left join (
            select experience_id,
                   count(*) as total,
                   count(*) filter (where result = 'resolved') as success,
                   count(*) filter (where result in ('unresolved', 'rework')) as failure,
                   max(occurred_at) as last_at
            from experience_outcome
            where occurred_at <= %s
            group by experience_id
        ) o on o.experience_id = e.experience_id
        left join (
            select o2.experience_id, max(1 - (c.embedding <=> %s::vector)) as sim
            from experience_outcome o2
            join doc_chunk c on c.event_id = o2.event_id
            where o2.occurred_at <= %s
            group by o2.experience_id
        ) s on s.experience_id = e.experience_id
        where e.tenant_id = %s
          and e.site_id = %s
          and e.status <> 'retracted'
          and e.valid_from <= %s
          and (e.valid_to is null or e.valid_to > %s)
        """,
        (as_of, vector, as_of, tenant_id, site_id, as_of, as_of),
    ).fetchall()

    risks = _risk_map(conn, tenant_id)
    opposed_map = _opposing_counts(conn, [row[0] for row in rows])
    outcomes_by_experience = _outcome_map(conn, tenant_id, site_id, as_of)

    scored: list[Candidate] = []
    for (
        exp_id,
        trigger,
        action_sequence,
        status,
        stored_confidence,
        valid_from,
        decay_class,
        total,
        success,
        failure,
        last_at,
        semantic,
    ) in rows:
        match = scoring.match_ratio(trigger, context) if use_condition_filter else 1.0
        if match <= 0:
            continue
        if use_condition_filter and not scoring.identity_ok(trigger, context):
            continue

        same_batch = scoring.batch_matched(trigger, context) if use_condition_filter else True
        risk_level = (
            "high"
            if any(
                risks.get(normalize("action", action), "normal") == "high"
                for action in action_sequence
            )
            else "normal"
        )
        reference_at = last_at or valid_from

        # 置信度按 as_of 现算：它本来就是"这些证据在多大程度上支持这条经验"，
        # 换个时间点问，答案就该不同。库里那一列只作写入时的快照。
        items = [
            (result == "resolved", decay.weight((as_of - occurred_at).total_seconds() / 86400.0, decay_class) if use_decay else 1.0)
            for result, occurred_at in outcomes_by_experience.get(exp_id, [])
        ]
        live_confidence = (
            confidence.from_weighted_outcomes(items) if items else float(stored_confidence)
        )

        parts = scoring.compute(
            trigger=trigger,
            context=context,
            confidence=live_confidence,
            decay_class=decay_class,
            reference_at=reference_at,
            outcome_count=total,
            semantic=float(semantic),
            risk_level=risk_level,
            as_of=as_of,
            use_decay=use_decay,
        )
        tier = assign_tier(
            match_ratio=parts.match,
            same_batch=same_batch,
            confidence=parts.confidence,
            recency=parts.recency,
            status=status,
            opposed=opposed_map.get(exp_id, 0),
        )
        scored.append(
            Candidate(
                experience_id=exp_id,
                action_sequence=list(action_sequence or []),
                tier=tier,
                score=round(parts.total, 4),
                match_ratio=round(parts.match, 3),
                confidence=parts.confidence,
                recency=round(parts.recency, 3),
                evidence_strength=parts.evidence,
                semantic=round(parts.semantic, 3),
                penalty=parts.penalty,
                status=status,
                opposed=opposed_map.get(exp_id, 0),
                same_batch=same_batch,
                risk_high=risk_level == "high",
                needs_confirmation=requires_confirmation(
                    risk_high=risk_level == "high", tier=tier
                ),
                human_confidence=humanize(
                    success=success, failure=failure, last_at=last_at, as_of=as_of
                ),
            )
        )

    scored.sort(key=lambda c: (c.score, c.recency), reverse=True)
    shown = scored[:top_n]
    folded = max(0, len(scored) - len(shown))

    chains = _evidence_chains(conn, [c.experience_id for c in shown], as_of)
    shown = [replace(c, evidence_chain=chains.get(c.experience_id, ())) for c in shown]

    groups: dict[str, list[Candidate]] = {tier: [] for tier in TIER_ORDER}
    for candidate in shown:
        groups[candidate.tier].append(candidate)

    notes: list[str] = []
    disputed = [c for c in shown if c.opposed > 0 or c.status == "disputed"]
    if disputed:
        notes.append(f"存在争议：{len(disputed)} 条候选另有相反记录，系统不替你选边")
    cross_batch = [c for c in shown if not c.same_batch]
    if cross_batch:
        notes.append(f"{len(cross_batch)} 条候选来自其他批次，仅作提示，不建议直接套用")
    risky = [c for c in shown if c.risk_high]
    if risky:
        notes.append(f"{len(risky)} 条涉及高危动作，执行前必须人工确认")

    return SearchResult(
        context=dict(context),
        as_of=as_of,
        groups=groups,
        folded=folded,
        notes=tuple(notes),
    )


def _outcome_map(
    conn: psycopg.Connection, tenant_id: str, site_id: str, as_of: datetime
) -> dict[str, list[tuple[str, datetime]]]:
    rows = conn.execute(
        """
        select o.experience_id::text, o.result, o.occurred_at
        from experience_outcome o
        join experience e on e.experience_id = o.experience_id
        where e.tenant_id = %s and e.site_id = %s
          and o.occurred_at <= %s
        """,
        (tenant_id, site_id, as_of),
    ).fetchall()
    grouped: dict[str, list[tuple[str, datetime]]] = {}
    for experience_id, result, occurred_at in rows:
        grouped.setdefault(experience_id, []).append((result, occurred_at))
    return grouped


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


def direct_hit(result: SearchResult, expected_action: str) -> bool:
    """Top-3 里是否至少有一条"可直接参考"且动作匹配。"""
    return any(
        expected_action in candidate.action_sequence for candidate in result.groups[TIER_DIRECT]
    )


def has_any_direct(result: SearchResult) -> bool:
    return bool(result.groups[TIER_DIRECT])
