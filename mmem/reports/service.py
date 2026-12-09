"""站点报表与导出。

给服务经理的只读视图：站点内的事件、经验、待复核与变更信号计数，以及经验明细。
三条约束：

1. 作用域只取自主体，接口不接受另传站点——经理只能看到自己站点；
2. 只输出库内实测计数，不推算、不补估算值，报表不构成效果结论；
3. 导出走独立权限位，且只导出经验层字段，不包含工单原文。
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import psycopg

from ..governance.authz import Principal, require
from ..ingest.events import record_audit
from ..retrieval.contract import CONFIDENCE_FLOOR

EXPERIENCE_STATUSES = ("active", "disputed", "superseded", "invalidated", "retracted")
OUTCOME_RESULTS = ("resolved", "unresolved", "rework")
SIGNAL_STATUSES = ("detected", "applied", "dismissed")

EXPORT_COLUMNS = (
    "site_id",
    "experience_id",
    "action_key",
    "action_name",
    "asset_model",
    "batch",
    "fault_code",
    "status",
    "confidence",
    "valid_from",
    "valid_to",
    "evidence_total",
    "evidence_resolved",
    "evidence_failed",
)


@dataclass(frozen=True)
class SiteSummary:
    tenant_id: str
    site_id: str
    events: int
    experiences: dict[str, int]
    outcomes: dict[str, int]
    review_open: dict[str, int]
    change_signals: dict[str, int]
    confident: int  # 置信度达到分档线的在效/争议经验
    needs_check: int  # 低于分档线的在效/争议经验

    @property
    def experience_total(self) -> int:
        return sum(self.experiences.values())

    @property
    def live(self) -> int:
        return self.experiences.get("active", 0) + self.experiences.get("disputed", 0)


@dataclass(frozen=True)
class ExperienceRow:
    site_id: str
    experience_id: str
    action_key: str
    action_name: str
    asset_model: str
    batch: str
    fault_code: str
    status: str
    confidence: float
    valid_from: datetime
    valid_to: datetime | None
    evidence_total: int
    evidence_resolved: int
    evidence_failed: int

    def as_dict(self) -> dict[str, object]:
        return {
            "site_id": self.site_id,
            "experience_id": self.experience_id,
            "action_key": self.action_key,
            "action_name": self.action_name,
            "asset_model": self.asset_model,
            "batch": self.batch,
            "fault_code": self.fault_code,
            "status": self.status,
            "confidence": self.confidence,
            "valid_from": self.valid_from.isoformat(),
            "valid_to": self.valid_to.isoformat() if self.valid_to else "",
            "evidence_total": self.evidence_total,
            "evidence_resolved": self.evidence_resolved,
            "evidence_failed": self.evidence_failed,
        }


@dataclass(frozen=True)
class ExportReport:
    path: Path
    rows: int
    format: str
    site_id: str
    status_filter: str | None


def _flatten_trigger(trigger: dict) -> dict[str, str]:
    """把 all 里的 eq 谓词摊平成报表列；any 或非 eq 的条件不猜，留空。"""
    fields = {"asset_model": "", "batch": "", "fault_code": ""}
    predicates = trigger.get("all") if isinstance(trigger, dict) else None
    for predicate in predicates or []:
        if not isinstance(predicate, dict) or predicate.get("op") != "eq":
            continue
        name = predicate.get("field")
        if name in fields:
            fields[name] = str(predicate.get("value", ""))
    return fields


def _check_status(status: str | None) -> None:
    if status and status not in EXPERIENCE_STATUSES:
        raise ValueError(
            f"未知经验状态: {status}，可选 {', '.join(EXPERIENCE_STATUSES)}"
        )


def _count_by(conn: psycopg.Connection, sql: str, params: tuple) -> dict[str, int]:
    return {key: int(value) for key, value in conn.execute(sql, params).fetchall()}


def site_summary(conn: psycopg.Connection, principal: Principal) -> SiteSummary:
    """站点概览。作用域全部来自 principal，调用方无法指定别的站点。"""
    require(conn, principal, "report", target_type="report", target_id=principal.site_id)
    tenant, site = principal.tenant_id, principal.site_id

    events = conn.execute(
        "select count(*) from event where tenant_id = %s and site_id = %s",
        (tenant, site),
    ).fetchone()[0]

    experiences = {status: 0 for status in EXPERIENCE_STATUSES}
    experiences.update(
        _count_by(
            conn,
            """
            select status, count(*) from experience
            where tenant_id = %s and site_id = %s
            group by status
            """,
            (tenant, site),
        )
    )

    outcomes = {result: 0 for result in OUTCOME_RESULTS}
    outcomes.update(
        _count_by(
            conn,
            """
            select o.result, count(*)
            from experience_outcome o
            join experience e on e.experience_id = o.experience_id
            where e.tenant_id = %s and e.site_id = %s
            group by o.result
            """,
            (tenant, site),
        )
    )

    # review_queue 没有 site_id，只能顺着 ref_id 回到经验、事件或变更信号判断归属；
    # 挂不到站点上的条目（如实体候选）不计入站点报表。
    review_open = _count_by(
        conn,
        """
        select q.kind, count(*)
        from review_queue q
        where q.tenant_id = %s and q.status = 'open'
          and (
              exists (
                  select 1 from experience e
                  where e.experience_id::text = q.ref_id
                    and e.tenant_id = %s and e.site_id = %s
              )
              or exists (
                  select 1 from event ev
                  where ev.event_id::text = q.ref_id
                    and ev.tenant_id = %s and ev.site_id = %s
              )
              or (
                  q.ref_type = 'change_signal'
                  and exists (
                      select 1 from change_signal cs
                      where cs.signal_id::text = q.ref_id
                        and cs.tenant_id = %s and cs.site_id = %s
                  )
              )
          )
        group by q.kind
        """,
        (tenant, tenant, site, tenant, site, tenant, site),
    )

    change_signals = {status: 0 for status in SIGNAL_STATUSES}
    change_signals.update(
        _count_by(
            conn,
            """
            select status, count(*) from change_signal
            where tenant_id = %s and site_id = %s
            group by status
            """,
            (tenant, site),
        )
    )

    confident, needs_check = conn.execute(
        """
        select
            count(*) filter (where confidence >= %s),
            count(*) filter (where confidence < %s)
        from experience
        where tenant_id = %s and site_id = %s and status in ('active', 'disputed')
        """,
        (CONFIDENCE_FLOOR, CONFIDENCE_FLOOR, tenant, site),
    ).fetchone()

    return SiteSummary(
        tenant_id=tenant,
        site_id=site,
        events=int(events),
        experiences=experiences,
        outcomes=outcomes,
        review_open=review_open,
        change_signals=change_signals,
        confident=int(confident),
        needs_check=int(needs_check),
    )


def _load_rows(
    conn: psycopg.Connection,
    tenant: str,
    site: str,
    status: str | None,
    limit: int | None,
) -> list[ExperienceRow]:
    filters = ["e.tenant_id = %s", "e.site_id = %s"]
    params: list[object] = [tenant, site]
    if status:
        filters.append("e.status = %s")
        params.append(status)
    limit_clause = ""
    if limit is not None:
        limit_clause = "limit %s"
        params.append(int(limit))

    rows = conn.execute(
        f"""
        select e.experience_id::text, e.trigger, e.action_key,
               coalesce(ent.canonical_name, e.action_key) as action_name,
               e.status, e.confidence,
               e.valid_from, e.valid_to, e.site_id,
               count(o.outcome_id) as total,
               count(o.outcome_id) filter (where o.result = 'resolved') as resolved,
               count(o.outcome_id) filter (where o.result in ('unresolved', 'rework')) as failed
        from experience e
        left join experience_outcome o on o.experience_id = e.experience_id
        left join entity ent on ent.tenant_id = e.tenant_id and ent.entity_id = e.action_key
        where {' and '.join(filters)}
        group by e.experience_id, ent.canonical_name
        order by e.valid_from desc, e.experience_id
        {limit_clause}
        """,
        params,
    ).fetchall()

    result: list[ExperienceRow] = []
    for (
        experience_id,
        trigger,
        action_key,
        action_name,
        exp_status,
        confidence,
        valid_from,
        valid_to,
        site_id,
        total,
        resolved,
        failed,
    ) in rows:
        fields = _flatten_trigger(trigger)
        result.append(
            ExperienceRow(
                site_id=site_id,
                experience_id=experience_id,
                action_key=action_key,
                action_name=action_name,
                asset_model=fields["asset_model"],
                batch=fields["batch"],
                fault_code=fields["fault_code"],
                status=exp_status,
                confidence=float(confidence),
                valid_from=valid_from,
                valid_to=valid_to,
                evidence_total=int(total),
                evidence_resolved=int(resolved),
                evidence_failed=int(failed),
            )
        )
    return result


def list_experiences(
    conn: psycopg.Connection,
    principal: Principal,
    *,
    status: str | None = None,
    limit: int = 200,
) -> list[ExperienceRow]:
    require(conn, principal, "report", target_type="report", target_id=principal.site_id)
    _check_status(status)
    return _load_rows(conn, principal.tenant_id, principal.site_id, status, limit)


def export_experiences(
    conn: psycopg.Connection,
    principal: Principal,
    path: Path,
    *,
    status: str | None = None,
    fmt: str = "csv",
) -> ExportReport:
    """导出经验明细。

    CSV 带 BOM，Excel 直接打开不乱码；JSONL 供下游程序读。
    导出的是经验层字段，不含 raw_text——原文只留在事件表里，要拿原文得走检索的证据链。
    """
    require(conn, principal, "export", target_type="report", target_id=principal.site_id)
    _check_status(status)
    if fmt not in ("csv", "jsonl"):
        raise ValueError(f"不支持的导出格式: {fmt}")

    rows = _load_rows(conn, principal.tenant_id, principal.site_id, status, None)
    records = [row.as_dict() for row in rows]

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "csv":
        with path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=EXPORT_COLUMNS)
            writer.writeheader()
            writer.writerows(records)
    else:
        with path.open("w", encoding="utf-8") as fh:
            for record in records:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    record_audit(
        conn,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action="report.export",
        target_type="report",
        target_id=principal.site_id,
        detail={"path": str(path), "rows": len(records), "format": fmt, "status": status},
    )
    return ExportReport(
        path=path,
        rows=len(records),
        format=fmt,
        site_id=principal.site_id,
        status_filter=status,
    )
