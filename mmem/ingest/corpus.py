"""语料导入：JSONL 工单 → 不可变事件 + 检索切片。"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

import psycopg

from ..eval.embed import Embedder, to_pg_vector
from .events import EventInput, append_event, ensure_tenant

# 固定命名空间，保证同一份语料重复导入得到同一批 event_id。
_ID_NS = uuid.UUID("6f1b1c2a-8f0e-4b7a-9f4e-2c1d3e4f5a6b")


@dataclass(frozen=True)
class CorpusRow:
    id: str
    tenant_id: str
    site_id: str
    asset_id: str
    asset_model: str
    batch: str
    fault_code: str
    occurred_at: datetime
    raw_text: str
    actions: list[str]
    outcome: dict[str, Any]

    @property
    def resolved(self) -> bool:
        return bool(self.outcome.get("resolved"))

    @property
    def action_key(self) -> str:
        """一次工单视为一次处置动作，取首个动作作为可判分的答案键。"""
        return self.actions[0] if self.actions else "unknown"


def iter_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, start=1):
            line = line.strip()
            if not line or line.startswith("//"):
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path.name} 第 {lineno} 行不是合法 JSON: {exc}") from exc


def parse_row(raw: dict[str, Any], default_tenant: str = "demo") -> CorpusRow:
    return CorpusRow(
        id=str(raw["id"]),
        tenant_id=raw.get("tenant", default_tenant),
        site_id=raw.get("site", "S1"),
        asset_id=raw["asset_id"],
        asset_model=raw.get("asset_model", ""),
        batch=raw.get("batch", ""),
        fault_code=raw.get("fault_code", ""),
        occurred_at=datetime.fromisoformat(raw["occurred_at"]),
        raw_text=raw["raw_text"],
        actions=list(raw.get("actions", [])),
        outcome=dict(raw.get("outcome", {})),
    )


def chunk_text(row: CorpusRow) -> str:
    """切片文本必须自带硬过滤所需的字段，否则向量检索无法区分批次。"""
    parts = [
        f"设备 {row.asset_id}（型号 {row.asset_model}，批次 {row.batch}）",
        f"故障码 {row.fault_code}",
        f"现象：{row.raw_text}",
        f"处置动作：{'、'.join(row.actions) if row.actions else '未记录'}",
        f"结果：{'已解决' if row.resolved else '未解决'}",
    ]
    if row.outcome.get("duration_min") is not None:
        parts.append(f"耗时 {row.outcome['duration_min']} 分钟")
    if row.outcome.get("parts"):
        parts.append(f"更换备件：{'、'.join(row.outcome['parts'])}")
    return "；".join(parts)


def load_corpus(
    conn: psycopg.Connection,
    path: Path,
    embedder: Embedder,
    *,
    tenant_id: str = "demo",
    actor: str = "loader",
) -> dict[str, int]:
    ensure_tenant(conn, tenant_id)

    rows: list[CorpusRow] = []
    event_ids: list[uuid.UUID] = []
    for raw in iter_jsonl(path):
        row = parse_row(raw, default_tenant=tenant_id)
        ev = EventInput(
            tenant_id=row.tenant_id,
            site_id=row.site_id,
            asset_id=row.asset_id,
            occurred_at=row.occurred_at,
            raw_text=row.raw_text,
            structured={
                "asset_model": row.asset_model,
                "batch": row.batch,
                "fault_code": row.fault_code,
                "actions": row.actions,
            },
            outcome=row.outcome,
            source="import",
            idempotency_key=f"corpus:{row.id}",
        )
        rows.append(row)
        event_ids.append(append_event(conn, ev, actor=actor))

    vectors = embedder.embed([chunk_text(r) for r in rows]) if rows else []
    inserted = 0
    for row, event_id, vector in zip(rows, event_ids, vectors):
        text = chunk_text(row)
        chunk_id = uuid.uuid5(_ID_NS, f"chunk:{row.id}")
        result = conn.execute(
            """
            insert into doc_chunk (chunk_id, tenant_id, event_id, ordinal, text, embedding, char_count)
            values (%s, %s, %s, %s, %s, %s::vector, %s)
            on conflict (chunk_id) do nothing
            returning chunk_id
            """,
            (chunk_id, row.tenant_id, event_id, 0, text, to_pg_vector(vector), len(text)),
        ).fetchone()
        if result:
            inserted += 1

    return {"events": len(rows), "chunks_inserted": inserted}
