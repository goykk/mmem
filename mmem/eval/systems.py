"""被测系统。

三个可运行的系统共用同一个任务集与同一套判分：
- B0 全上下文、B1 普通 RAG：用同一个回答器，差别只在检索；
- 本系统：走条件过滤 + 打分 + 分档，答案取高档候选。

B2（Mem0）与 B3（Graphiti）没有接入：它们需要独立运行时与外部依赖，
没跑就不报数——报告里会显式列为未运行，而不是填一个估算值。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import time

import psycopg

from ..baselines.b0_full_context import FullContextBaseline
from ..baselines.b1_rag import RagBaseline
from ..eval.datasets import TransferTask
from ..eval.embed import Embedder, default_embedder
from ..eval.readers import Reader
from ..governance.authz import Principal
from ..retrieval.contract import TIER_CHECK, TIER_DIRECT, TIER_ORDER
from ..retrieval.service import search

DIRECT = TIER_DIRECT
CHECK = TIER_CHECK


@dataclass(frozen=True)
class Prediction:
    action_key: str | None
    closure: bool
    context_chars: int
    latency_ms: float
    model_calls: int
    sources: tuple[str, ...]
    tier: str = ""


class ReaderSystem:
    """B0 / B1：检索交给基线，回答交给同一个 Reader。"""

    def __init__(self, baseline, reader: Reader) -> None:
        self.name = f"{baseline.key}·{baseline.label}"
        self.key = baseline.key
        self._baseline = baseline
        self._reader = reader

    def answer(self, task: TransferTask) -> Prediction:
        retrieval = self._baseline.retrieve(task)
        answer = self._reader.answer(task, retrieval.context_text)
        return Prediction(
            action_key=answer.action_key,
            closure=answer.closure,
            context_chars=retrieval.context_chars,
            latency_ms=retrieval.latency_ms,
            model_calls=answer.model_calls,
            sources=tuple(retrieval.source_event_ids),
        )


class MemorySystem:
    """本系统。答案取"可直接参考"档的第一条；没有则退到"需核对"。"""

    def __init__(
        self,
        conn: psycopg.Connection,
        principal: Principal,
        *,
        name: str = "本系统",
        use_decay: bool = True,
        use_condition_filter: bool = True,
        embedder: Embedder | None = None,
    ) -> None:
        self._conn = conn
        self._principal = principal
        self._embedder = embedder or default_embedder()
        self._use_decay = use_decay
        self._use_condition_filter = use_condition_filter
        self.name = name
        self.key = name

    def answer(self, task: TransferTask) -> Prediction:
        principal = Principal(
            tenant_id=self._principal.tenant_id,
            site_id=task.site,
            actor=self._principal.actor,
            role=self._principal.role,
        )
        started = time.perf_counter()
        result = search(
            self._conn,
            principal=principal,
            context={
                "asset_model": task.asset_model,
                "batch": task.batch,
                "fault_code": task.fault_code,
            },
            query_text=task.query,
            as_of=task.as_of,
            embedder=self._embedder,
            use_decay=self._use_decay,
            use_condition_filter=self._use_condition_filter,
        )
        latency_ms = (time.perf_counter() - started) * 1000
        chosen = None
        for tier in TIER_ORDER:
            if result.groups[tier]:
                chosen = result.groups[tier][0]
                break
        if chosen is None:
            return Prediction(None, False, 0, latency_ms, 0, ())

        sources = tuple(item.event_id for item in chosen.evidence_chain)
        return Prediction(
            action_key=chosen.action_sequence[0] if chosen.action_sequence else None,
            # 能否闭环看证据倾向，不看档位：标"需核对"只是要求人多看一眼，
            # 不代表这个做法修不好。用档位当闭环会把保守性误记成失败。
            closure=chosen.confidence >= 0.5,
            context_chars=sum(len(item.text) for item in chosen.evidence_chain),
            latency_ms=latency_ms,
            model_calls=0,
            sources=sources,
            tier=chosen.tier,
        )


def build_baselines(conn: psycopg.Connection, tenant: str, reader: Reader, top_k: int = 3):
    embedder = default_embedder()
    return [
        ReaderSystem(FullContextBaseline(conn, tenant_id=tenant), reader),
        ReaderSystem(RagBaseline(conn, embedder, tenant_id=tenant, top_k=top_k), reader),
    ]
