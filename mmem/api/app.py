"""最小 Web API：检索、双时间问答、站点报表。

三条约束：
1. 业务判断全部复用既有模块，接口层不重写打分、冲突或权限规则；
2. 每个请求都构造 Principal，越权与跨域仍由 authz 拒绝并审计；
3. 只读接口，不提供写入或删除入口。
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import psycopg
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..db import session
from ..governance.authz import (
    MANAGER,
    PermissionDenied,
    Principal,
    ScopeViolation,
    describe_matrix,
)
from ..memory.temporal import resolve_at
from ..reports.service import site_summary
from ..retrieval.contract import TIER_ORDER
from ..retrieval.service import Candidate, search

INDEX = Path(__file__).resolve().parent / "static" / "index.html"

app = FastAPI(title="设备维保经验记忆系统", version="0.1.0")


class SearchRequest(BaseModel):
    tenant: str = "demo"
    site: str = "S1"
    role: str = "engineer"
    asset_model: str = Field(min_length=1)
    batch: str = ""
    fault_code: str = Field(min_length=1)
    query: str = ""
    as_of: str | None = None
    top_n: int = Field(default=3, ge=1, le=10)


class AskRequest(BaseModel):
    tenant: str = "demo"
    site: str = "S1"
    role: str = "engineer"
    asset_model: str = Field(min_length=1)
    batch: str = ""
    fault_code: str = Field(min_length=1)
    as_of: str


@contextmanager
def _errors():
    """把服务层异常翻译成 HTTP 状态，不吞掉原因。"""
    try:
        yield
    except (PermissionDenied, ScopeViolation) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except psycopg.OperationalError as exc:
        raise HTTPException(status_code=503, detail=f"数据库不可用: {exc}") from exc


def _principal(tenant: str, site: str, role: str) -> Principal:
    try:
        return Principal(tenant_id=tenant, site_id=site, actor=f"web:{role}", role=role)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"未知角色: {role}") from exc


def _as_of(value: str | None, *, required: bool) -> datetime | None:
    if not value:
        if required:
            raise HTTPException(status_code=400, detail="必须提供时间点 as_of")
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"时间格式不是 ISO 8601: {value}") from exc
    if parsed.tzinfo is None:
        raise HTTPException(status_code=400, detail="时间点必须带时区，例如 2025-03-01T00:00:00+08:00")
    return parsed


def _candidate(candidate: Candidate) -> dict:
    return {
        "action": " → ".join(candidate.action_sequence),
        "tier": candidate.tier,
        "score": candidate.score,
        "match_ratio": candidate.match_ratio,
        "confidence": candidate.confidence,
        "recency": candidate.recency,
        "evidence_strength": candidate.evidence_strength,
        "status": candidate.status,
        "opposed": candidate.opposed,
        "risk_high": candidate.risk_high,
        "needs_confirmation": candidate.needs_confirmation,
        "human_confidence": candidate.human_confidence,
        "evidence": [
            {
                "event_id": item.event_id,
                "occurred_at": item.occurred_at.isoformat(),
                "asset_id": item.asset_id,
                "result": item.result_label,
                "text": item.text,
            }
            for item in candidate.evidence_chain
        ],
    }


@app.get("/api/health")
def health() -> dict:
    with _errors():
        with session() as conn:
            conn.execute("select 1")
    return {"status": "ok"}


@app.get("/api/permissions")
def permissions() -> dict:
    return describe_matrix()


@app.post("/api/search")
def api_search(req: SearchRequest) -> dict:
    principal = _principal(req.tenant, req.site, req.role)
    as_of = _as_of(req.as_of, required=False)
    with _errors():
        with session() as conn:
            result = search(
                conn,
                principal=principal,
                context={
                    "asset_model": req.asset_model,
                    "batch": req.batch,
                    "fault_code": req.fault_code,
                },
                query_text=req.query,
                as_of=as_of,
                top_n=req.top_n,
            )
    return {
        "tenant": principal.tenant_id,
        "site": principal.site_id,
        "as_of": result.as_of.isoformat(),
        "folded": result.folded,
        "notes": list(result.notes),
        "groups": [
            {
                "tier": tier,
                "candidates": [_candidate(item) for item in result.groups[tier]],
            }
            for tier in TIER_ORDER
        ],
    }


@app.post("/api/ask")
def api_ask(req: AskRequest) -> dict:
    principal = _principal(req.tenant, req.site, req.role)
    as_of = _as_of(req.as_of, required=True)
    with _errors():
        with session() as conn:
            hits = resolve_at(
                conn,
                principal=principal,
                context={
                    "asset_model": req.asset_model,
                    "batch": req.batch,
                    "fault_code": req.fault_code,
                },
                as_of=as_of,
            )
    return {
        "tenant": principal.tenant_id,
        "site": principal.site_id,
        "as_of": as_of.isoformat(),
        "hits": [
            {
                "action": " → ".join(hit.action_sequence),
                "valid_from": hit.valid_from.isoformat(),
                "valid_to": hit.valid_to.isoformat() if hit.valid_to else None,
                "status": hit.status,
                "confidence": hit.confidence,
                "opposed": hit.opposed,
            }
            for hit in hits
        ],
    }


@app.get("/api/report")
def api_report(
    tenant: str = "demo",
    site: str = "S1",
    role: str = MANAGER,
) -> dict:
    principal = _principal(tenant, site, role)
    with _errors():
        with session() as conn:
            summary = site_summary(conn, principal)
    return {
        "tenant": summary.tenant_id,
        "site": summary.site_id,
        "events": summary.events,
        "experiences": summary.experiences,
        "experience_total": summary.experience_total,
        "live": summary.live,
        "outcomes": summary.outcomes,
        "confident": summary.confident,
        "needs_check": summary.needs_check,
        "review_open": summary.review_open,
        "change_signals": summary.change_signals,
    }


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(INDEX, media_type="text/html")
