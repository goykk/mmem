"""对齐步骤。

词典命中就归一到实体 ID；没命中不报错，而是建"候选实体"并进人工合并队列——
因为真实工单里总会冒出新备件、新故障码，直接拒收等于把系统变成只能处理历史问题。
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

import psycopg

from ..ingest.events import record_audit

_NS = uuid.UUID("2a7c9d31-5b64-4c08-9e21-7f3d5a8b1c40")

ENTITY_TYPES = ("asset_model", "fault_code", "part", "action")

_NORMALIZERS = {
    "fault_code": lambda s: re.sub(r"\s+", "", s).upper(),
    "asset_model": lambda s: s.strip().upper(),
    "part": lambda s: s.strip().lower(),
    "action": lambda s: s.strip().lower(),
}


def normalize(entity_type: str, name: str) -> str:
    if entity_type not in _NORMALIZERS:
        raise ValueError(f"未知实体类型: {entity_type}")
    return _NORMALIZERS[entity_type](name)


def entity_id_for(tenant_id: str, entity_type: str, name: str) -> str:
    """实体 ID 由 (租户, 类型, 归一名称) 决定，保证种子词典与运行时对齐得到同一个 ID。"""
    key = normalize(entity_type, name)
    digest = uuid.uuid5(_NS, f"{tenant_id}:{entity_type}:{key}").hex[:16]
    return f"{entity_type}:{digest}"


@dataclass
class AlignResult:
    aligned: dict[str, Any] = field(default_factory=dict)
    created: list[dict[str, str]] = field(default_factory=list)


class Aligner:
    def __init__(self, conn: psycopg.Connection, tenant_id: str, actor: str = "pipeline") -> None:
        self._conn = conn
        self._tenant = tenant_id
        self._actor = actor
        self._cache: dict[tuple[str, str], str] = {}
        self._created: dict[str, dict[str, str]] = {}

    def resolve(self, entity_type: str, name: str) -> str:
        key = normalize(entity_type, name)
        cache_key = (entity_type, key)
        if cache_key in self._cache:
            return self._cache[cache_key]

        row = self._conn.execute(
            """
            select entity_id from entity
            where tenant_id = %s and entity_type = %s
              and (canonical_name = %s or %s = any(aliases))
            limit 1
            """,
            (self._tenant, entity_type, key, key),
        ).fetchone()

        if row is not None:
            self._cache[cache_key] = row[0]
            return row[0]

        entity_id = entity_id_for(self._tenant, entity_type, key)
        self._conn.execute(
            """
            insert into entity (entity_id, tenant_id, entity_type, canonical_name, status)
            values (%s, %s, %s, %s, 'candidate')
            on conflict (tenant_id, entity_type, canonical_name) do nothing
            """,
            (entity_id, self._tenant, entity_type, key),
        )
        self._enqueue_candidate(entity_type, key, entity_id)
        if entity_id not in self._created:
            self._created[entity_id] = {
                "entity_id": entity_id,
                "entity_type": entity_type,
                "canonical_name": key,
            }
        self._cache[cache_key] = entity_id
        return entity_id

    def _enqueue_candidate(self, entity_type: str, name: str, entity_id: str) -> None:
        exists = self._conn.execute(
            """
            select 1 from review_queue
            where tenant_id = %s and kind = 'entity_candidate' and ref_id = %s and status = 'open'
            """,
            (self._tenant, entity_id),
        ).fetchone()
        record_audit(
            self._conn,
            tenant_id=self._tenant,
            actor=self._actor,
            action="entity.candidate_create",
            target_type="entity",
            target_id=entity_id,
            review_required=True,
            detail={"entity_type": entity_type, "name": name},
        )
        if exists:
            return
        self._conn.execute(
            """
            insert into review_queue (tenant_id, kind, ref_type, ref_id, reason, payload)
            values (%s, 'entity_candidate', 'entity', %s, %s, %s)
            """,
            (
                self._tenant,
                entity_id,
                "词典未命中，已建候选实体，待人工确认或合并",
                json.dumps({"entity_type": entity_type, "canonical_name": name}, ensure_ascii=False),
            ),
        )

    def align(self, payload: dict[str, Any]) -> AlignResult:
        elements = payload.get("event_elements", {})
        signal = payload.get("result_signal", {})
        created_before = set(self._created)

        aligned: dict[str, Any] = {}
        if elements.get("asset_model"):
            aligned["asset_model"] = self.resolve("asset_model", elements["asset_model"])
        if elements.get("fault_code"):
            aligned["fault_code"] = self.resolve("fault_code", elements["fault_code"])

        parts = [self.resolve("part", p) for p in signal.get("parts") or []]
        if parts:
            aligned["parts"] = parts

        actions: list[str] = []
        for exp in payload.get("candidate_experiences", []):
            for action in exp.get("action_sequence", []):
                entity_id = self.resolve("action", action)
                if entity_id not in actions:
                    actions.append(entity_id)
        if actions:
            aligned["actions"] = actions

        created = [
            info for entity_id, info in self._created.items() if entity_id not in created_before
        ]
        return AlignResult(aligned=aligned, created=created)
