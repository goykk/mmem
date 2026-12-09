"""事件写入与删除链路。

写入是唯一入口，任何派生数据都必须能追溯到 event_id。幂等键防重复入库，
content_hash 用于识别"同一张工单被重复导入但内容变了"的情况。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import psycopg


@dataclass(frozen=True)
class EventInput:
    tenant_id: str
    site_id: str
    asset_id: str
    occurred_at: datetime
    raw_text: str
    structured: dict[str, Any] = field(default_factory=dict)
    outcome: dict[str, Any] = field(default_factory=dict)
    source: str = "import"
    idempotency_key: str | None = None

    def resolved_key(self) -> str:
        if self.idempotency_key:
            return self.idempotency_key
        return f"{self.asset_id}:{self.occurred_at.isoformat()}"

    def content_hash(self) -> str:
        payload = json.dumps(
            {
                "raw_text": self.raw_text,
                "structured": self.structured,
                "outcome": self.outcome,
                "asset_id": self.asset_id,
                "occurred_at": self.occurred_at.isoformat(),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def ensure_tenant(conn: psycopg.Connection, tenant_id: str, name: str | None = None) -> None:
    conn.execute(
        "insert into tenant (tenant_id, name) values (%s, %s) on conflict (tenant_id) do nothing",
        (tenant_id, name or tenant_id),
    )


def append_event(conn: psycopg.Connection, ev: EventInput, actor: str) -> uuid.UUID:
    """追加一条原始事件。重复的幂等键不会报错，直接返回已存在的 event_id。"""
    key = ev.resolved_key()
    row = conn.execute(
        """
        insert into event (
            event_id, tenant_id, site_id, asset_id, occurred_at, source,
            raw_text, structured, outcome, idempotency_key, content_hash
        ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        on conflict (tenant_id, idempotency_key) do nothing
        returning event_id
        """,
        (
            uuid.uuid4(),
            ev.tenant_id,
            ev.site_id,
            ev.asset_id,
            ev.occurred_at,
            ev.source,
            ev.raw_text,
            json.dumps(ev.structured, ensure_ascii=False),
            json.dumps(ev.outcome, ensure_ascii=False),
            key,
            ev.content_hash(),
        ),
    ).fetchone()

    if row is None:
        existing = conn.execute(
            "select event_id from event where tenant_id = %s and idempotency_key = %s",
            (ev.tenant_id, key),
        ).fetchone()
        if existing is None:
            raise RuntimeError(f"幂等冲突后未找到原事件: {key}")
        return existing[0]

    event_id: uuid.UUID = row[0]
    record_audit(
        conn,
        tenant_id=ev.tenant_id,
        actor=actor,
        action="event.append",
        target_type="event",
        target_id=str(event_id),
        detail={"idempotency_key": key, "source": ev.source},
    )
    return event_id


def record_audit(
    conn: psycopg.Connection,
    *,
    tenant_id: str,
    actor: str,
    action: str,
    target_type: str,
    target_id: str | None,
    rule_hit: str | None = None,
    review_required: bool = False,
    detail: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        """
        insert into audit_log (tenant_id, actor, action, target_type, target_id,
                               rule_hit, review_required, detail)
        values (%s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            tenant_id,
            actor,
            action,
            target_type,
            target_id,
            rule_hit,
            review_required,
            json.dumps(detail or {}, ensure_ascii=False),
        ),
    )
