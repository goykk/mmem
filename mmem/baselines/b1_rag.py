"""B1：普通 RAG（切片 + 向量召回）。

市面最常见的做法，也是本项目的主要对手。它没有条件硬过滤、没有置信度、
没有时效，检索只看语义相似度——差距就出在这里。
"""

from __future__ import annotations

import time

import psycopg

from ..eval.datasets import TransferTask
from ..eval.embed import Embedder, to_pg_vector
from .base import Retrieval, Retrieved


class RagBaseline:
    key = "B1"
    label = "普通 RAG（切片 + 向量召回）"

    def __init__(
        self,
        conn: psycopg.Connection,
        embedder: Embedder,
        *,
        tenant_id: str = "demo",
        top_k: int = 3,
    ) -> None:
        self._conn = conn
        self._embedder = embedder
        self._tenant = tenant_id
        self._top_k = top_k

    def retrieve(self, task: TransferTask) -> Retrieval:
        query = task.query
        if task.asset_model:
            query = f"{query} 型号 {task.asset_model}"
        if task.batch:
            query = f"{query} 批次 {task.batch}"
        if task.fault_code:
            query = f"{query} 故障码 {task.fault_code}"

        started = time.perf_counter()
        vector = to_pg_vector(self._embedder.embed([query])[0])
        rows = self._conn.execute(
            """
            select c.chunk_id::text, c.text, c.event_id::text,
                   1 - (c.embedding <=> %s::vector) as score
            from doc_chunk c
            join event e on e.event_id = c.event_id
            where c.tenant_id = %s and e.site_id = %s
            order by c.embedding <=> %s::vector
            limit %s
            """,
            (vector, self._tenant, task.site, vector, self._top_k),
        ).fetchall()
        latency_ms = (time.perf_counter() - started) * 1000

        items = tuple(
            Retrieved(text=text, source_event_id=event_id, score=float(score))
            for _chunk_id, text, event_id, score in rows
        )
        return Retrieval(
            items=items,
            latency_ms=latency_ms,
            context_text="\n".join(item.text for item in items),
        )
