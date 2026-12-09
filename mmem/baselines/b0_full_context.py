"""B0：裸模型 + 全上下文。

这是下限参照，作用是证明"加记忆层不是负收益"。它的上下文里什么都有，
所以它对"当前这台设备、这个批次该用哪个动作"没有区分能力。
"""

from __future__ import annotations

import time

import psycopg

from ..eval.datasets import TransferTask
from .base import Retrieval, Retrieved


class FullContextBaseline:
    key = "B0"
    label = "裸模型 + 全上下文"

    def __init__(self, conn: psycopg.Connection, tenant_id: str = "demo", max_chars: int = 20_000) -> None:
        self._conn = conn
        self._tenant = tenant_id
        self._max_chars = max_chars

    def retrieve(self, task: TransferTask) -> Retrieval:
        started = time.perf_counter()
        rows = self._conn.execute(
            """
            select c.chunk_id::text, c.text, c.event_id::text
            from doc_chunk c
            join event e on e.event_id = c.event_id
            where c.tenant_id = %s and e.site_id = %s
            order by c.created_at, c.chunk_id
            """,
            (self._tenant, task.site),
        ).fetchall()
        latency_ms = (time.perf_counter() - started) * 1000

        parts: list[str] = []
        used = 0
        truncated = False
        for _chunk_id, text, _event_id in rows:
            if used + len(text) > self._max_chars:
                truncated = True
                break
            parts.append(text)
            used += len(text)

        # 全上下文没有“某一条来源”，因此不提供证据链——这正是它的弱点。
        items = (Retrieved(text="\n".join(parts), source_event_id=None, score=1.0),)
        return Retrieval(
            items=items,
            latency_ms=latency_ms,
            context_text="\n".join(parts),
            truncated=truncated,
        )
