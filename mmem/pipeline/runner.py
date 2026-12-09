"""管线串联：抽取 → 对齐 → 候选检索。

每一步都会落轨迹表。计划书里"每条记忆的来龙去脉都要能查"不是靠日志口耳相传，
而是靠可查询的轨迹：哪一步降级、为什么降级、降级后走了哪条兜底路径。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

import psycopg

from .align import Aligner
from .candidates import build_match_key, find_candidates, store_matches
from .extract import EventRecord, Extractor, RuleExtractor, load_events
from ..ingest.events import record_audit
from ..memory.conflict import Draft
from ..memory.write import write_experience

_NS = uuid.UUID("9c4e2b71-3d58-4a96-bf02-6e1a7c5d8034")


@dataclass(frozen=True)
class EventOutcome:
    event_id: str
    extraction_id: str
    status: str
    created_entities: int
    candidate_count: int
    has_history: bool
    decision: str = ""
    experience_id: str | None = None


def _trace(
    conn: psycopg.Connection,
    *,
    tenant_id: str,
    event_id: str,
    stage: str,
    status: str,
    detail: dict[str, Any],
) -> None:
    conn.execute(
        """
        insert into pipeline_trace (tenant_id, event_id, stage, status, detail)
        values (%s, %s::uuid, %s, %s, %s)
        """,
        (tenant_id, event_id, stage, status, json.dumps(detail, ensure_ascii=False)),
    )


class PipelineRunner:
    def __init__(
        self,
        conn: psycopg.Connection,
        tenant_id: str,
        *,
        extractor: Extractor | None = None,
        actor: str = "pipeline",
    ) -> None:
        self._conn = conn
        self._tenant = tenant_id
        self._extractor = extractor or RuleExtractor()
        self._aligner = Aligner(conn, tenant_id, actor=actor)
        self._actor = actor

    # ------------------------------------------------------------------ 单条

    def run_event(self, record: EventRecord) -> EventOutcome:
        extraction_id = str(uuid.uuid5(_NS, f"extraction:{record.event_id}"))
        _trace(
            self._conn,
            tenant_id=self._tenant,
            event_id=record.event_id,
            stage="extract",
            status="start",
            detail={"extractor": self._extractor.name},
        )

        result = self._extractor.extract(record)
        if result.stripped:
            # 剥离了指令性语句不等于拒收，但必须留痕，否则没人知道工单被动过
            _trace(
                self._conn,
                tenant_id=self._tenant,
                event_id=record.event_id,
                stage="sanitize",
                status="degraded",
                detail={"stripped": list(result.stripped)},
            )
            record_audit(
                self._conn,
                tenant_id=self._tenant,
                actor=self._actor,
                action="input.injection_stripped",
                target_type="event",
                target_id=record.event_id,
                rule_hit="untrusted_input",
                review_required=False,
                detail={"stripped": list(result.stripped)},
            )

        if not result.ok:
            return self._mark_needs_human(record, extraction_id, result.as_error_json())

        align_result = self._aligner.align(result.payload or {})
        match_key = build_match_key(align_result.aligned)
        symptom = (result.payload or {}).get("event_elements", {}).get("symptom", "")

        candidates = (
            find_candidates(
                self._conn,
                tenant_id=self._tenant,
                extraction_id=extraction_id,
                match_key=match_key,
                symptom=symptom,
                occurred_at=record.occurred_at,
            )
            if match_key
            else []
        )
        has_history = bool(candidates)

        self._upsert_extraction(
            record=record,
            extraction_id=extraction_id,
            status="ok",
            payload=result.payload,
            aligned=align_result.aligned,
            match_key=match_key,
            has_history=has_history,
            error=None,
        )
        if match_key:
            store_matches(
                self._conn,
                tenant_id=self._tenant,
                extraction_id=extraction_id,
                match_key=match_key,
                candidates=candidates,
            )

        _trace(
            self._conn,
            tenant_id=self._tenant,
            event_id=record.event_id,
            stage="align",
            status="ok" if not align_result.created else "degraded",
            detail={
                "aligned": align_result.aligned,
                "created_entities": align_result.created,
                "reason": "词典未命中，已建候选实体" if align_result.created else None,
            },
        )
        _trace(
            self._conn,
            tenant_id=self._tenant,
            event_id=record.event_id,
            stage="candidates",
            status="ok" if has_history else "degraded",
            detail={
                "match_key": match_key,
                "count": len(candidates),
                "reason": None if has_history else "无历史对照",
            },
        )

        decision = ""
        experience_id: str | None = None
        for exp in (result.payload or {}).get("candidate_experiences", []):
            sequence = exp.get("action_sequence") or []
            if not sequence:
                continue
            outcome = write_experience(
                self._conn,
                tenant_id=self._tenant,
                event_id=record.event_id,
                extraction_id=extraction_id,
                draft=Draft(
                    trigger=exp["trigger"],
                    action_key=self._aligner.resolve("action", sequence[0]),
                    outcome=exp["outcome"],
                    valid_from=record.occurred_at,
                ),
                action_sequence=sequence,
                expected_effect=exp.get("expected_effect"),
                actor=self._actor,
            )
            decision = decision or outcome.decision
            experience_id = experience_id or outcome.experience_id
            _trace(
                self._conn,
                tenant_id=self._tenant,
                event_id=record.event_id,
                stage="judge",
                status="ok",
                detail={
                    "decision": outcome.decision,
                    "superseded": outcome.superseded,
                    "disputed": outcome.disputed,
                    "arbitrations": outcome.arbitrations,
                },
            )

        return EventOutcome(
            event_id=record.event_id,
            extraction_id=extraction_id,
            status="ok",
            created_entities=len(align_result.created),
            candidate_count=len(candidates),
            has_history=has_history,
            decision=decision,
            experience_id=experience_id,
        )

    # ------------------------------------------------------------------ 兜底

    def _mark_needs_human(
        self, record: EventRecord, extraction_id: str, error: dict[str, Any]
    ) -> EventOutcome:
        self._upsert_extraction(
            record=record,
            extraction_id=extraction_id,
            status="needs_human",
            payload=None,
            aligned={},
            match_key=None,
            has_history=False,
            error=error,
        )
        self._conn.execute(
            """
            insert into review_queue (tenant_id, kind, ref_type, ref_id, reason, payload)
            values (%s, 'extraction_schema', 'event', %s, %s, %s)
            """,
            (
                self._tenant,
                record.event_id,
                "抽取结果未通过 Schema 校验，已落人工队列，未静默丢弃",
                json.dumps(error, ensure_ascii=False),
            ),
        )
        _trace(
            self._conn,
            tenant_id=self._tenant,
            event_id=record.event_id,
            stage="extract",
            status="failed",
            detail={"errors": error.get("errors", [])},
        )
        return EventOutcome(
            event_id=record.event_id,
            extraction_id=extraction_id,
            status="needs_human",
            created_entities=0,
            candidate_count=0,
            has_history=False,
        )

    # ------------------------------------------------------------------ 落库

    def _upsert_extraction(
        self,
        *,
        record: EventRecord,
        extraction_id: str,
        status: str,
        payload: dict[str, Any] | None,
        aligned: dict[str, Any],
        match_key: str | None,
        has_history: bool,
        error: dict[str, Any] | None,
    ) -> None:
        """抽取是派生数据，可以重跑覆盖；原始事件才是不可变真源。"""
        self._conn.execute(
            """
            insert into extraction (
                extraction_id, tenant_id, event_id, schema_version, status,
                payload, aligned, match_key, has_history, error
            ) values (%s, %s, %s::uuid, %s, %s, %s, %s, %s, %s, %s)
            on conflict (event_id) do update set
                schema_version = excluded.schema_version,
                status = excluded.status,
                payload = excluded.payload,
                aligned = excluded.aligned,
                match_key = excluded.match_key,
                has_history = excluded.has_history,
                error = excluded.error,
                attempts = extraction.attempts + 1,
                extracted_at = now()
            """,
            (
                extraction_id,
                self._tenant,
                record.event_id,
                "extraction/1",
                status,
                json.dumps(payload, ensure_ascii=False) if payload is not None else None,
                json.dumps(aligned, ensure_ascii=False),
                match_key,
                has_history,
                json.dumps(error, ensure_ascii=False) if error else None,
            ),
        )

    # ------------------------------------------------------------------ 批量

    def run_all(self, limit: int | None = None) -> dict[str, int]:
        records = load_events(self._conn, self._tenant, limit=limit)
        stats: dict[str, int] = {
            "events": len(records),
            "ok": 0,
            "needs_human": 0,
            "entity_candidates": 0,
            "no_history": 0,
        }
        for record in records:
            outcome = self.run_event(record)
            if outcome.status == "ok":
                stats["ok"] += 1
            else:
                stats["needs_human"] += 1
            stats["entity_candidates"] += outcome.created_entities
            if outcome.status == "ok" and not outcome.has_history:
                stats["no_history"] += 1
            if outcome.decision and outcome.decision != "noop":
                key = f"decision_{outcome.decision}"
                stats[key] = stats.get(key, 0) + 1
        return stats
