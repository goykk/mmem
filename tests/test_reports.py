"""报表与导出：作用域、权限位、导出内容与审计。"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

import pytest

from mmem.db import apply_schema, session, wait_for_db
from mmem.governance.authz import ADMIN, ENGINEER, MANAGER, PermissionDenied, Principal
from mmem.ingest.events import EventInput, append_event, ensure_tenant
from mmem.pipeline.runner import PipelineRunner
from mmem.reports.service import (
    EXPORT_COLUMNS,
    export_experiences,
    list_experiences,
    site_summary,
)


def _principal(role: str, tenant: str, site: str = "S1") -> Principal:
    return Principal(tenant_id=tenant, site_id=site, actor=f"{role}-1", role=role)


def _append(conn, tenant: str, site: str, model: str, fault: str, action: str, key: str) -> None:
    append_event(
        conn,
        EventInput(
            tenant_id=tenant,
            site_id=site,
            asset_id=f"{site}-01",
            occurred_at=datetime(2025, 5, 1, 8, 0, tzinfo=timezone.utc),
            raw_text=f"{model} {fault} 压力不足，更换密封组件后保压正常。",
            structured={
                "asset_model": model,
                "batch": "B2025Q1",
                "fault_code": fault,
                "actions": [action],
            },
            outcome={"resolved": True, "duration_min": 30, "parts": []},
            idempotency_key=key,
        ),
        actor="pytest",
    )


@pytest.fixture
def ctx():
    try:
        wait_for_db(timeout_s=5)
    except Exception:
        pytest.skip("数据库未就绪，跳过报表测试")
    apply_schema()
    tenant = f"test_rep_{uuid.uuid4().hex[:8]}"
    with session() as conn:
        ensure_tenant(conn, tenant)
        _append(conn, tenant, "S1", "X-200", "E1042", "replace-seal-kit", f"{tenant}-a")
        _append(conn, tenant, "S1", "X-200", "E3055", "clean-filter", f"{tenant}-b")
        _append(conn, tenant, "S2", "X-300", "E1042", "replace-seal-kit", f"{tenant}-c")
        PipelineRunner(conn, tenant).run_all()
        yield conn, tenant


def test_summary_is_scoped_to_own_site(ctx):
    conn, tenant = ctx

    s1 = site_summary(conn, _principal(MANAGER, tenant, "S1"))
    assert s1.events == 2
    assert s1.experience_total == 2
    assert s1.experiences["active"] == 2
    assert s1.outcomes["resolved"] == 2
    assert s1.live == 2

    s2 = site_summary(conn, _principal(MANAGER, tenant, "S2"))
    assert s2.events == 1
    assert s2.experience_total == 1


def test_engineer_cannot_read_report(ctx):
    conn, tenant = ctx
    with pytest.raises(PermissionDenied):
        site_summary(conn, _principal(ENGINEER, tenant))
    conn.rollback()

    row = conn.execute(
        "select count(*) from audit_log where tenant_id = %s and action = 'authz.denied'",
        (tenant,),
    ).fetchone()
    assert row[0] >= 1


def test_admin_export_writes_csv_without_raw_text(ctx, tmp_path):
    conn, tenant = ctx
    out = tmp_path / "experiences.csv"

    report = export_experiences(conn, _principal(ADMIN, tenant), out)

    assert report.rows == 2
    assert out.read_bytes().startswith(b"\xef\xbb\xbf"), "CSV 应带 BOM，Excel 打开不乱码"
    text = out.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    assert lines[0].startswith("site_id,experience_id,action_key")
    assert len(lines) == 3
    assert all(line.startswith("S1,") for line in lines[1:])
    assert "replace-seal-kit" in text
    assert "保压正常" not in text, "导出只给经验层字段，不包含工单原文"

    audit = conn.execute(
        "select count(*) from audit_log where tenant_id = %s and action = 'report.export'",
        (tenant,),
    ).fetchone()
    assert audit[0] == 1


def test_manager_cannot_export(ctx, tmp_path):
    conn, tenant = ctx
    with pytest.raises(PermissionDenied):
        export_experiences(conn, _principal(MANAGER, tenant), tmp_path / "x.csv")
    conn.rollback()
    assert not (tmp_path / "x.csv").exists()


def test_admin_export_jsonl_keeps_same_columns(ctx, tmp_path):
    conn, tenant = ctx
    out = tmp_path / "experiences.jsonl"

    report = export_experiences(conn, _principal(ADMIN, tenant), out, fmt="jsonl")

    assert report.rows == 2
    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert set(json.loads(lines[0])) == set(EXPORT_COLUMNS)


def test_summary_counts_change_review(ctx):
    """变更复核的引用是变更信号 ID，也必须计入站点待复核。"""
    conn, tenant = ctx
    signal_id = conn.execute(
        """
        insert into change_signal (
            tenant_id, site_id, asset_model, fault_code, action_key,
            change_at, successes_before, failures_after, status, affected
        ) values (%s, 'S1', 'X-200', 'E1042', 'action:test', %s, 2, 2, 'applied', 1)
        returning signal_id
        """,
        (tenant, datetime(2025, 6, 1, tzinfo=timezone.utc)),
    ).fetchone()[0]
    conn.execute(
        """
        insert into review_queue (tenant_id, kind, ref_type, ref_id, reason, payload)
        values (%s, 'change_review', 'change_signal', %s, '测试变更复核', '{}'::jsonb)
        """,
        (tenant, str(signal_id)),
    )

    summary = site_summary(conn, _principal(MANAGER, tenant, "S1"))
    assert summary.review_open.get("change_review") == 1

    other = site_summary(conn, _principal(MANAGER, tenant, "S2"))
    assert other.review_open.get("change_review", 0) == 0, "变更复核只归属信号所在站点"


def test_experience_filter_and_unknown_status(ctx):
    conn, tenant = ctx
    manager = _principal(MANAGER, tenant, "S1")

    assert len(list_experiences(conn, manager, status="active")) == 2
    assert list_experiences(conn, manager, status="superseded") == []

    with pytest.raises(ValueError):
        list_experiences(conn, manager, status="not-a-status")
